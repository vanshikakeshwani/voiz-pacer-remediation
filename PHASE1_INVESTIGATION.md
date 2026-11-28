# VOIZ Pacer — Phase 1: Investigation & Solution Ideation

> Status: **investigation only**. No file under `pacer/`, `sim/`, `tests/`, `infra/`, `Dockerfile` or `.env` was modified.
> All simulator runs used the original code. Harness scripts live outside the repo (scratchpad) and are described in §8.0.
> Evidence labels used below: **[V]** verified by running code / a test / a log line here; **[C]** verified by reading code (deterministic, not executed);
> **[H]** hypothesis — plausible, not proven with the material we have.

---

## 1. Assessment requirements and evaluation priorities

### 1.1 Mandatory deliverables (brief p.3)
| # | Deliverable | Notes |
|---|---|---|
| D1 | `REPORT.md` ≤ 6 pages | RCA, options & decisions, before/after results, infra section (changes, alarms, cost estimate), way forward (≤1.5 pages for Part D) |
| D2 | Code + Terraform + Dockerfile changes + new tests | Commit history "welcome; we read it" → commit per checkpoint |
| D3 | `AI_LOG.md` | tools, 3–5 most important prompts, ≥1 place AI was wrong/incomplete and how it was caught |
| D4 | 15-min live walkthrough | They will change a requirement live → every decision needs a stated assumption and a "what if" |

### 1.2 Mandatory tasks
- **Part A (Diagnose):** reproduce with simulator + record baseline; for *every* INCIDENT.md symptom: root cause, evidence, file:line; say which claims are wrong/misleading and how we know; keep re-running (masked bugs); list unreported issues.
- **Part B (Fix code):** fix root causes in `pacer/`; ≥2 issues with 2–3 candidate fixes + trade-offs + choice, **assuming several pods**; regression tests that **fail on original, pass on fix**; before/after table with **≥2 seeds** and **≥1 non-default scenario**.
- **Part C (Cloud):** connect infra to each symptom (duplicates, scale-in cut-offs, green health checks, 429 storm — incl. "what happens to an SQS message during a 10-minute call"); fix Terraform + Dockerfile (network, secrets, residency, IAM, logging, resilience, deploys) with a prioritised "fixed / next / why"; **safe shutdown** for ≤10-minute calls; **autoscaling decision backed by `--concurrency` numbers**; **3–5 CloudWatch alarms** that page within 10 min; **monthly cost estimate** today and at 5 lakh dials/day (method > number).
- **Part D (Way forward):** what breaks at 50 lenders / 5 lakh dials/day; target pacer design; target AWS design; **binding constraint for 2× throughput using simulator numbers**; 2-week vs quarter; open questions for business/compliance.

### 1.3 Restrictions
- **Never modify** `pacer/telephony.py` or `sim/report.py` ("We check this").
- `sim/run_campaign.py`: only add flags / instrumentation.
- stdlib + pytest unless a dependency is justified. No AWS account, no deploy, no real credentials.
- Static tools / LocalStack allowed; findings are *input to judgement*.
- Treat synthetic data as real PII (affects our own logs, report and screenshots).
- Unstated assumptions cost marks; stated ones do not. Partial understood fix > full unexplained fix.

### 1.4 What is actually being evaluated (reading the brief + hints)
1. **Symptom vs cause separation** and **skepticism** (LLM latency claim, "raise concurrency", "nothing stuck in DB", "health checks green").
2. **Vendor truth vs pacer belief** (CDRs vs DB) — the report harness is built on exactly this.
3. **Distributed correctness** — "each ECS task reads its own MAX_CONCURRENCY; the trunk does not know how many tasks are running". Process-local fixes will be challenged.
4. **Masked bugs** — they expect the out-of-window and duplicate problems to *grow* after the slot leak is fixed.
5. **Judgement under ambiguity** — 18:58→19:04 call; data residency; what counts as an "attempt".
6. **Infra ↔ code interaction** — SQS visibility vs call length, stopTimeout vs 10-min calls, CPU autoscaling vs fixed trunk.

Optional/bonus: LocalStack, Terraform validate, multiple vendors in code, dashboards. A frontend is **not** justified.

---

## 2. Existing architecture

### 2.1 Component diagram (as deployed 24-Nov)

```mermaid
flowchart LR
  subgraph AWS_us_east_1["AWS us-east-1  (data residency issue)"]
    subgraph PublicSubnets["Public subnets, public IPs"]
      subgraph T1["ECS task 1 (0.25 vCPU)"]
        S1["Scheduler (RUN_SCHEDULER=true)"] -->|"enqueue, no claim"| Q1[("in-mem queue ≙ SQS")]
        Q1 --> W1["40 workers\nprocess-local SlotPool(40)"]
      end
      subgraph TN["ECS tasks 2..6 (autoscaled on CPU)"]
        SN["Scheduler"] --> QN[("queue")] --> WN["40 workers\nown SlotPool(40)"]
      end
    end
    RDS[("RDS Postgres\npublic, 0.0.0.0/0, unencrypted,\nsingle-AZ, no backups")]
    CW["CloudWatch Logs\nno retention, no KMS"]
    SQS[["SQS dial queue\nvisibility 60s, no DLQ"]]
  end
  S1 & SN -->|"SELECT due (no lock)"| RDS
  W1 & WN -->|"read-check-write (non-atomic)"| RDS
  W1 & WN -->|"dial: ≤30 starts/60s, 40 channels PER TRUNK"| V["Telephony vendor\n(single shared trunk)"]
  W1 -. "FileHandler logs/pacer.log (PII)" .-> F["container file"]
  HC["healthCheck: exit 0"] -.-> T1
```

### 2.2 Lifecycle of one borrower call (original code)

```mermaid
sequenceDiagram
  participant Sch as Scheduler (xN)
  participant Q as Queue
  participant W as Worker
  participant DB as Store
  participant V as Vendor
  Sch->>DB: fetch_due(status=pending, next<=now, attempts<3) LIMIT 200  [no claim]
  Sch->>Q: put(borrower_id) ×200   (every replica, every tick)
  W->>Q: get()
  W->>DB: get(b)  → return only if status=='in_progress'
  W->>W: slots.acquire()   (process-local)
  W->>DB: mark_in_progress; attempts += 1; insert_attempt   (3 separate round trips)
  W->>V: dial() wrapped in wait_for(600s)
  alt RateLimited (429, call NOT placed)
    W->>DB: finish_attempt(rate_limited); schedule_retry(now) ; queue.put(again)  — attempt already burned
  else TelephonyError (503)
    W->>DB: finish_attempt(failed); retry/close
  else asyncio TimeoutError (hung INVITE)
    Note over W: NOT caught → slot never released,<br/>attempt never finished, borrower stuck in_progress
  else normal outcome
    W->>W: slots.release()
    W->>DB: finish_attempt; retry (+30m×n) or close(done)
  end
```

### 2.3 Component responsibilities (with evidence)
| Component | Behaviour | Where |
|---|---|---|
| Scheduler | Every 60 sim-s: skip if outside window (hour-granular) or if *local* queue ≥ 300; select ≤200 due rows; enqueue them. **Never marks them claimed**, so every replica and every tick re-enqueues the same rows while they are still `pending`. | `pacer/scheduler.py:32-43` |
| Claiming | None. Dispatcher does check-then-act: reads row, returns only if `in_progress`; `done` or `pending`-with-future-retry rows are dialed again. | `pacer/dispatcher.py:27-33` |
| Queue | `asyncio.Queue` (stand-in for SQS). No message TTL, no dedup, no visibility, no validity re-check. | `sim/run_campaign.py:64`, `pacer/main.py:25` |
| Slots | Process-local `Condition`-based counter = "SIP channels". Release is not in `finally`; no guard against negative/double release; notify via un-referenced `create_task`. | `pacer/slots.py:15-27` |
| Workers | `workers` coroutines (default 40). Catch-all `except Exception` logs and continues → the worker survives but the resources it held do not get released. | `pacer/dispatcher.py:70-79` |
| Vendor | 30 **starts** per rolling 60 s per trunk (429 ⇒ not placed); some INVITEs never answer and the vendor **does not time them out**; 503 ⇒ placed but failed; CDR ledger is ground truth. Rate check happens *after* the 0.15 s API RTT, on vendor time. | `pacer/telephony.py:8-13,58-77` |
| Attempt accounting | `attempts` incremented **before** dial, for every path including 429; column is lifetime (no per-day reset) despite `max_attempts_per_day`. | `pacer/dispatcher.py:33`, `pacer/store.py:24,92-96` |
| Completion / failure | Retryable = `no_answer, busy, failed, callback` → linear backoff 30/60/90 min while `attempt_no < 3`; otherwise `done`. | `pacer/retry.py:6-12`, `pacer/dispatcher.py:63-68` |
| Compliance | `window_start.hour <= now.hour <= window_end.hour` → **19:00–19:59 allowed**, minutes ignored, no tz normalisation. Checked **only in the scheduler**, never at dial time. | `pacer/compliance.py:7-9`, `pacer/scheduler.py:34` |
| Logging | File handler `logs/pacer.log`, `mode="w"` (truncated on every restart), `propagate=False` (nothing on stdout ⇒ nothing in awslogs). Logs name, full phone, amount. | `pacer/logging_utils.py:10-13`, `pacer/dispatcher.py:37-38,55,61` |
| Container | `python:latest`, `COPY . .` (includes `.env`, tests, caches), root user, no HEALTHCHECK; `python` is PID 1 with no SIGTERM handler. | `Dockerfile:1-5`, `pacer/main.py:20-37` |
| Entrypoint | `MAX_CONCURRENCY` only sets slot capacity; `workers` stays 40 → raising the env var alone changes nothing per task. Scheduler runs in **every** task. No signal handling, no drain. | `pacer/main.py:21,30-33`, `pacer/config.py:14` |

### 2.4 Simulator vs production
| Aspect | Simulator | Production (24-Nov) | Consequence |
|---|---|---|---|
| Process count | 1 process; `--replicas` = N scheduler coroutines sharing **one** queue and **one** SlotPool | N ECS tasks, each with its own scheduler, workers and SlotPool(40) | Sim under-states oversubscription: 6 tasks = 240 "slots" on a 40-channel trunk. Sim cannot show cross-pod slot/rate races. |
| Queue | `asyncio.Queue`, exactly-once delivery, no visibility timeout | SQS standard, at-least-once, visibility 60 s | Sim cannot show redelivery duplicates during 2–10 min calls. |
| DB | SQLite in one thread; statements are atomic, interleaving only at `await` | Postgres, true concurrency across tasks | A single conditional `UPDATE … WHERE status='pending'` is atomic in both; read-then-write is racy in both. |
| Channels | Mock vendor does **not** enforce 40 channels | Trunk licenced for 40 | `--concurrency 120` looks better in the sim than reality allows. |
| Shutdown | Sim cancels all tasks at 20:00 | SIGTERM ignored by PID 1 → SIGKILL after `stopTimeout=30` | Sim never exercises drain; in-flight rows left `in_progress` at 20:00 count as "stuck". |
| Clock | Real-time ×1200; tiny sleeps quantised by host timer | Wall clock | See §8.0 — host timer resolution materially changes sim numbers. |

---

## 3. Incident investigation matrix

Baseline numbers: calibrated harness (Python 3.14, 1 ms timer), original code. Full table in §8.2.

**Baseline at a glance (default scenario, seeds 7 / 7-repeat / 11):** dials placed 2,050 / 2,134 / 2,094 of 8,000 borrowers; never dialed 7,200 / 7,111 / 7,141; stuck `in_progress` 39 / 40 / 40 (= the 40 slots); dials/hour 918 → 474 → 313 → 212 → 108 → 25 → **0 from ~14:00**; duplicates within 10 min 65 / 131 / 70; dials after PTP 210 / 217 / 216; over attempt cap 204 / 56 / 8; attempts burned without a dial 179 / 231 / 184; vendor 429s 559 / 630 / 551; log lines with phone numbers ≈ 4,600–4,900; out-of-window dials **0** (masked — the pacer is dead before 19:00).
**With `--hang-rate 0` (leak removed, everything else original):** dials ≈ 13,550, flat ≈ 1,100–1,250/h, but out-of-window dials **1,123 / 1,139** (latest 20:00–20:02), duplicates 3,979 / 3,734, dials after PTP 1,334 / 1,272, over cap 1,133 / 902 — the masked bugs.

### 3.1 Symptom-by-symptom

**S1 — Duplicate calls ("called twice within minutes"; "called again right after promising to pay")**
1. *Observed:* `dup_dials_within_10min` and `dials_after_ptp` > 0 in every baseline run.
2. *Root cause:* no atomic claim + no eligibility re-check at dial time. (a) every scheduler replica and every tick enqueues the same still-`pending` rows; (b) the worker only rejects rows that are *currently* `in_progress`, so a stale duplicate item for a row that is `done` (PTP) or `pending` with a future `next_attempt_at` (just retried) is dialed immediately; (c) read→acquire→write is non-atomic, so two concurrent copies can both pass the check.
3. *Where:* `pacer/scheduler.py:38-40`; `pacer/dispatcher.py:27-33`; `pacer/store.py:77-96`.
4. *Evidence:* [V] repro (`repro.py` S1): one borrower, two queue items processed sequentially → **2 vendor CDRs**, attempts=2. S2: two items processed concurrently → **2 CDRs**. S3: two scheduler ticks over 50 due rows → **100 queue items, 50 unique**. S7: first call outcome `ptp`, stale item → second CDR (`['ptp','no_answer']`). Incident log excerpt itself: `sched-0 … (queue=200)` then `sched-1 … (queue=360)`.
5. *Reproduce:* `python -m sim.run_campaign --replicas 3` vs `--replicas 1`; repro S1/S2/S3/S7.
6. *Interactions:* masked/limited by the slot leak (fewer dials → fewer duplicates); **grows sharply once the leak is fixed** ([V] `--hang-rate 0` baseline). In prod amplified by: 2→6 tasks each running a scheduler; SQS visibility 60 s < call duration (redelivery mid-call, §7.2); rate-limit re-enqueue path re-puts the same borrower *and* sets it `pending`.
7. *Severity:* SEV-1 (customer harm, regulatory: harassment-like repeated calls; PTP redial).
8. *Confidence:* High.
9. *Verify after fix:* `dup_dials_within_10min == 0`, `dials_after_ptp == 0`, `borrowers_over_attempt_cap == 0` across all seeds/scenarios; unit tests S1/S2/S3/S7 inverted.

**S2 — Calls at 19:20 and 19:41**
1. *Observed:* CDRs after 19:00.
2. *Root cause:* (a) window predicate compares hours inclusively → 19:00–19:59 is "inside"; (b) window checked only at enqueue time, never at dial time — a backlog item enqueued at 18:59 can be dialed any time later (in prod with a persistent queue: even overnight); (c) no guard for vendor-side timestamp (dial is stamped after API RTT).
3. *Where:* `pacer/compliance.py:9`; `pacer/scheduler.py:34`; absence in `pacer/dispatcher.py:26-43`.
4. *Evidence:* [V] `within_calling_window` returns True for 19:00, 19:20, 19:41, 19:59; False for 20:00. [V] repro S6: item enqueued 18:59, handled at 21:00 → CDR at 21:01. [V] baseline: `out_of_window_dials` = 0 when the pacer has stalled by evening (default seed 7) but large with `--hang-rate 0` — the leak *masks* the compliance bug. The incident timeline fits: restart at 17:30 restored capacity → the queue backlog drained after 19:00.
5. *Reproduce:* `--hang-rate 0`; unit boundary test at 18:59/19:00/19:20/19:41.
6. *Interactions:* masked by S3; amplified by queue backlog (duplicates inflate backlog) and by 429 re-enqueue loop.
7. *Severity:* SEV-1 (regulatory breach).
8. *Confidence:* High for (a),(b); (c) is a correctness margin, High by code reading.
9. *Verify:* `out_of_window_dials == 0`, `latest_dial < 19:00` in all runs including `--hang-rate 0`; boundary tests incl. UTC-aware input.

**S3 — Throughput collapse ("~850 first hour … barely dialing by 11; recovered ~2 h after restart")**
1. *Observed:* dials/hour decay to ~0; queue full.
2. *Root cause:* hung INVITEs (vendor never answers, `telephony.py:74-77`) hit `asyncio.wait_for` timeout → `TimeoutError` is **not** a `TelephonyError` → escapes `handle()` → slot never released, attempt row never finished, borrower stuck `in_progress`. Each hang permanently leaks one of 40 slots.
3. *Where:* `pacer/dispatcher.py:40-58` (release not in `finally`; no `except TimeoutError`), `pacer/dispatcher.py:76-79` (swallowed), `pacer/slots.py:21`.
4. *Evidence:* [V] repro S4: hang → `TimeoutError`, `slots.free` 1/2, borrower `in_progress`, attempt `ended_at=None`, vendor CDR `hung`. [V] baseline log: `ERROR pacer.dispatcher worker N: unhandled error for borrower M` + traceback through `telephony.py:76 await self.clock.sleep(3600)` (same line as INCIDENT.md excerpt). [V] `stuck_in_progress = 40` = capacity in default baseline. **Quantitative fit:** in the sim the pacer dies after ≈ 2,050–2,130 dials — 2 % of that is ≈ 41–43 hangs ≈ the 40 slots. In production terms: ~850–1,000 dials/h × 2 % ≈ 17–20 leaks/h → capacity mostly gone in ~2 h, matching "recovered for about 2 hours, then died again". [V] `--hang-rate 0.05` collapses in ~2 h of sim time; `--hang-rate 0` never collapses. Restart resets the in-memory SlotPool — which is exactly why restarts "fixed" it.
5. *Reproduce:* default run; `--hang-rate 0.05` (collapses faster) vs `--hang-rate 0` (no collapse).
6. *Interactions:* masks S2 and part of S1; with real Postgres, stuck `in_progress` rows survive restarts ⇒ those borrowers are **stranded** forever (fetch_due requires `pending`).
7. *Severity:* SEV-1 (business: recovery money).
8. *Confidence:* High.
9. *Verify:* flat dials/hour 08–18; `stuck_in_progress` ≈ 0 at 20:00; hang-rate sweep 0 / 0.02 / 0.05 shows proportional (≈10 % at 2 %), not catastrophic, loss.

**S4 — "Langfuse: GLM p95 up at 10:30 — is the LLM slowing calls?"**
- *Verdict:* **Not supported** by the implementation. [C] The pacer contains no LLM call; call duration is decided entirely by the vendor (`telephony.py:78-96`). [V] The collapse reproduces in the simulator with **no LLM at all**. A slower agent would lengthen connected calls (≈40 % of dials) and reduce throughput *proportionally*; it would not produce a monotonic decay to ~0, nor recover on pacer restart. 10:30 is also when the cumulative slot leak becomes visible (≈20–25 slots gone).
- *Residual:* cannot exclude a *minor* contribution in prod; verify with CDR connected-call durations by hour before/after 10:30. Confidence: High that it is not the root cause.

**S5 — "Bump max_concurrency 40 → 120"**
- *Verdict:* **Wrong.** (1) The trunk is licenced for **40 channels** — 120 is not physically available; the mock does not enforce channels, so the sim flatters it. (2) Above ≈57–62 concurrent calls the **30 starts/min** limit binds (Little's law, §9.3), so the ceiling is 1,800 dials/h regardless. (3) [V] `--concurrency 120` baseline: 429s explode and attempts are burned per 429 (S6). (4) It doesn't fix the leak — it only delays exhaustion. (5) [C] In prod `MAX_CONCURRENCY` changes slot capacity but `workers` stays 40 (`main.py:21,30`), so per task it would have done nothing — while 6 tasks were already offering 240 "channels" to a 40-channel trunk.

**S6 — "3/3 attempts used but recordings show 0–1 rings"**
1. *Root cause:* attempts incremented before the dial outcome is known (`dispatcher.py:33`); the 429 path (call **not** placed per vendor docs) keeps the increment and immediately re-queues (`dispatcher.py:44-49`) → a borrower can burn all 3 attempts in seconds with zero CDRs. Stale duplicate items each increment too. Hung calls increment and never finish.
2. *Evidence:* [V] `attempts_burned_without_dial` > 0 in every baseline; scales with 429 count (`--concurrency 120`, `--replicas 3`). Repro S5 (see §8.3).
3. *Interactions:* 429 storm (S7) is the multiplier; also the lifetime `attempts` column means lock-outs persist past "today" [C].
4. *Severity:* High (lost recovery + lender trust). Confidence: High.
5. *Verify:* `attempts_burned_without_dial == 0`; unit test: three 429s ⇒ attempts == 0, borrower pending with backoff.

**S7 — Vendor 429 storm**
1. *Root cause:* no call-start rate limiter at all; 40 workers start together; on 429 the item is re-queued *immediately* (hot loop bounded only by API RTT). In prod, N tasks each hammer the same trunk.
2. *Where:* `pacer/dispatcher.py:31-49`; `infra/main.tf:154-176` (more tasks on CPU).
3. *Evidence:* [V] `vendor_429s` > 0 even at 40 concurrency (start-of-day burst: 40 starts > 30/60 s), and grows by orders of magnitude at `--concurrency 120`.
4. *Infra interaction [H]:* the hot retry loop is a plausible cause of the "CPU was high" that triggered 2→6 scale-out, which then multiplied 429s and duplicates — a positive-feedback loop. Unverified (no prod CPU profile).
5. *Severity:* High. Confidence: High (code), Medium (CPU link).
6. *Verify:* `vendor_429s ≈ 0` with a limiter set slightly under 30/60 s; property test: starts in any 60 s window ≤ limit.

**S8 — Borrower PII in logs**
- *Root cause:* `log.info("dialing … name=%s phone=%s due=INR %s")`, `warning(… phone=%s …)`, `info("call ended … phone=%s")`. `pacer/dispatcher.py:37-38,55,61`.
- *Evidence:* [V] `log_lines_with_phone_numbers` in the thousands every run. Severity: High (DPDP Act 2023). Confidence: High.
- *Also:* logs never reach stdout (`logging_utils.py:13`), and are truncated on restart (`mode="w"`, `:10`) — the 13:10 and 17:30 restarts **destroyed** forensic evidence [C].
- *Verify:* metric == 0; unit test asserting no name/phone/amount in any record.

**S9 — ECS scaled 2→6 on CPU, back to 2 at 18:00; 30+ calls cut off**
- *Root cause (scaling):* CPU is the wrong signal: the service is I/O-bound and capacity is fixed by the trunk; each new task adds its own scheduler + 40 local slots ⇒ more duplicates and 429s, **zero** extra legitimate capacity. `infra/main.tf:162-176`, `pacer/main.py:21,31`.
- *Root cause (cut-offs):* scale-in sends SIGTERM; `python` is PID 1 with no handler so SIGTERM is ignored [C]; after `stopTimeout = 30` (`main.tf:116`) ECS SIGKILLs. Calls last ≤10 min; Fargate's max stopTimeout is 120 s, so even a perfect handler cannot finish a 10-minute call inside the stop window. Rows left `in_progress` (stranded) [C].
- Severity: SEV-1. Confidence: High (code/config); event timeline from SRE is taken as given.

**S10 — Health checks green all day**
- `healthCheck.command = ["CMD-SHELL","exit 0"]` (`main.tf:124-128`) measures nothing. No Dockerfile HEALTHCHECK. Also the ERROR lines went to a container file, so CloudWatch had nothing to alarm on [C/H — assumes `LOG_PATH` wasn't overridden in prod].
- Caveat for the fix: with no load balancer, an *unhealthy* container is replaced by ECS — which kills calls. Liveness must be conservative (event loop alive); "stuck capacity" belongs in **alarms**, not in the kill switch.

**S11 — RDS reachable from the internet**
- `publicly_accessible = true`, SG ingress `0.0.0.0/0:5432`, hard-coded password (also in `.env` and the task env, and therefore in Terraform state and image), `storage_encrypted = false`, no backups, single-AZ, no deletion protection. `infra/main.tf:30-65`; `.env:2`. Severity: Critical. Treat the password and vendor key as **compromised → rotate**.

**S12 — "Which region is borrower data in?"**
- `region = "us-east-1"` (`main.tf:15`), awslogs region us-east-1 (`:133`), ECR us-east-1 (`:114`). Borrower PII (DB + logs with PII) is in the US. Whether that is *illegal* depends on lender contract / RBI expectations for regulated entities and DPDP cross-border rules — **assumption: India-only storage is required; confirm with lender compliance/DPO.** Target: `ap-south-1` (Mumbai), DR `ap-south-2` (Hyderabad).

**S13 — CloudWatch Logs cost growing**
- Log group has no `retention_in_days` ⇒ never expires (`main.tf:68-70`); per-call INFO lines with PII. Fix: retention (e.g. 30 d hot) + S3 archive for audit if compliance needs longer; no PII; structured, lower-cardinality logging.
- Caveat [H]: with the code as committed, pacer logs go to a file, not stdout, so the cost growth may come from other services sharing the account or a different prod `LOG_PATH`. Ask Finance for the log-group breakdown.

### 3.2 Claims in the incident thread that are wrong or misleading
| Claim | Verdict | Evidence |
|---|---|---|
| "Nothing is stuck in the DB" (Ops) | **Wrong** | `stuck_in_progress` = 40 (= slot capacity); rows are `in_progress`, not locked — Ops likely looked for locks/pending rows. |
| "Is the LLM slowing the calls down?" | **Misleading** | No LLM in pacer path; collapse reproduces without one; restart-recovery pattern implicates in-process state. |
| "Bump max_concurrency 40→120" | **Wrong** | 40 licensed channels; 30 starts/min cap ⇒ ≤1,800/h; 429s and burned attempts explode; per-task env var didn't even change workers. |
| "Health checks were green" | **True but meaningless** | `exit 0`. |
| "Autoscaling … CPU was high" | **Misleading as a capacity signal** | Scaling pods adds no trunk capacity; it multiplied schedulers/slots. |
| "Two scheduler replicas for HA" (config comment) | **Unsafe design** | HA without mutual exclusion/claim = duplicates. |
| "Calls allowed only between 08:00 and 19:00" | Correct requirement, **incorrectly implemented** | hour-inclusive predicate. |
| Restart "fixed" it | Symptomatic relief only | In-memory slot counter reset; stuck rows remain in a persistent DB. |

---

## 4. Unreported issues

| # | Issue | Where | Evidence | Sev |
|---|---|---|---|---|
| U1 | **No dial-time compliance gate**: any queued item is dialed whenever a worker gets to it (overnight with persistent SQS, 4-day retention). | `dispatcher.py:26-43`, `main.tf:26` | [V] repro S6 (21:01 CDR) | SEV-1 |
| U2 | **Attempt cap not enforced at dial time** → `borrowers_over_attempt_cap` > 0. | `dispatcher.py:33` | [V] baseline | High |
| U3 | `attempts` is lifetime, not per-day (no date column / reset), while config says `max_attempts_per_day`. Multi-day campaigns lock borrowers out permanently. | `store.py:24`, `config.py:28` | [C] | High (design) |
| U4 | Window predicate ignores minutes and timezone (a UTC-aware `now` is compared by UTC hour). | `compliance.py:9` | [V] UTC 13:50 (=19:20 IST) → treated as in-window | Med |
| U5 | `MAX_CONCURRENCY` env changes slots but not workers. | `main.py:21,30` | [C] | Med |
| U6 | Scheduler runs in every task (`RUN_SCHEDULER=true` in TF). | `main.tf:119`, `main.py:31` | [C] | High |
| U7 | `fetch_due` has no `lender_id` filter — multi-tenant DB would dial other lenders' borrowers under Lender A's config. | `store.py:77-84` | [C] | High (future) |
| U8 | Logs to container file, `propagate=False`, `mode="w"` → nothing in CloudWatch; evidence wiped on each restart. | `logging_utils.py:10-13` | [C] | High |
| U9 | No SIGTERM handling / drain; `asyncio.gather` forever. | `main.py:20-37` | [C] | High |
| U10 | Timestamps are ISO strings compared lexicographically; correct only while every writer uses the same offset & format. | `store.py:80-82` | [C] | Low now / Med in prod |
| U11 | `SlotPool.release` can go negative / double-release; notify task not referenced. | `slots.py:21-23` | [C] | Low |
| U12 | Same IAM role for task and execution; `Action:* Resource:*`. | `main.tf:85-110` | [V] checkov CKV_AWS_249/62/63/286-290/355 | Critical |
| U13 | `.env` with prod-looking DB password and `vbz_live_` key committed **and copied into the image** (`COPY . .`, no `.dockerignore`). | `.env:2-3`, `Dockerfile:3` | [C] | Critical |
| U14 | Image `:latest` from ECR, base `python:latest` → non-reproducible deploys / silent Python upgrades. | `main.tf:114`, `Dockerfile:1` | [V] checkov CKV_DOCKER_7 | Med |
| U15 | `ZoneInfo("Asia/Kolkata")` requires a tz database; fails on hosts without it (this Windows host; likely also minimal images). | `clock.py:12` | [V] `ZoneInfoNotFoundError` here | Med |
| U16 | No DLQ, SQS unencrypted, RDS unencrypted/no backups/single-AZ, no deletion protection, no Container Insights, no deployment circuit breaker, provider unpinned, no remote state. | `main.tf` | [V] checkov list (§7.1) | High |
| U17 | Hung-call handling depends on client-side cancel; in reality cancelling the HTTP wait does not hang up the carrier leg — needs a vendor hang-up/teardown API. | `dispatcher.py:40-43` | [H] | Med |
| U18 | **Repo hygiene / integrity:** shipped `__pycache__` contains bytecode for `pacer/dispatcher.py`, `main.py`, `scheduler.py`, `store.py` whose recorded source sizes **do not match** the shipped sources, plus bytecode for a `tests/test_dispatcher.py` that is not in the repo; `.pytest_cache/v/cache/nodeids` lists its test names. We did **not** decompile or read these. Python will recompile (size mismatch), so no runtime effect. Recommend excluding all caches from the submission and mentioning it transparently. | `*/__pycache__`, `.pytest_cache` | [V] pyc header check | Process |

---

## 5. Alternative solutions and trade-offs

### 5.1 Atomic borrower claiming & duplicate prevention
| Option | Correct across pods? | Complexity | Failure recovery | Notes |
|---|---|---|---|---|
| A. Process-local `set`/lock of in-flight IDs | **No** | Trivial | Lost on restart | Only fixes the sim. Rejected as a solution; at most a cheap pre-filter. |
| B. Leader-elected single scheduler (advisory lock) | Partially | Low | Lease failover | Removes scheduler double-enqueue but **not** SQS redelivery, stale items, PTP redial. Insufficient alone. |
| C. **Conditional claim at dial time** — one statement: `UPDATE borrowers SET status='in_progress', attempts=attempts+1, claim_owner=?, claim_until=? WHERE id=? AND status='pending' AND next_attempt_at<=? AND attempts<? [AND lender_id=?]` ⇒ `rowcount==1` wins (Postgres: `RETURNING`) | **Yes** (row-level atomicity) | Low | Lease (`claim_until`) expiry → reconcile → back to pending | Makes every queue message an idempotent *hint*. Kills stale duplicates, PTP redial, over-cap, SQS redelivery. |
| D. Scheduler-side claim-on-enqueue: `UPDATE … SET enqueued_until=now+lease WHERE id IN (SELECT … FOR UPDATE SKIP LOCKED LIMIT n) RETURNING id` | Yes | Low–Med | Self-healing lease (lost message ⇒ re-enqueued after lease) | Stops N schedulers flooding the queue. Efficiency, not the correctness guarantee. |
| E. SQS FIFO + `MessageDeduplicationId` | No (5-min dedup window; redelivery after visibility still possible) | Low | — | Rejected as primary. |
| F. Drop SQS; workers claim directly from Postgres with `SKIP LOCKED` | Yes | Medium (infra + code) | Lease | Simplest end-state at this scale; too big a change mid-incident. Future option. |

**Recommendation:** **C (correctness) + D (efficiency)**. C is the invariant that holds regardless of how many schedulers, tasks or redeliveries exist. In the sim (single-threaded asyncio + SQLite) a single `UPDATE … WHERE` with `rowcount` check is atomic because there is no `await` inside the statement; in Postgres the same statement is atomic under READ COMMITTED (the `WHERE` is re-evaluated on the locked row). No new status values needed for C; D needs one nullable column.

### 5.2 Global concurrency (channels) and call-start rate limiting
| Option | Multi-pod correct? | Complexity | Notes |
|---|---|---|---|
| A. Process-local semaphore + sliding-window limiter | Only if exactly 1 dialing process, or budgets statically split (40/N, 30/N) — breaks on autoscale/deploy overlap | Low | Fine for the sim and as a *second* line of defence. |
| B. **Postgres-backed leases**: `trunk_channel(trunk_id, slot_no, owner, lease_until)` (40 rows) claimed with `SKIP LOCKED`; `call_starts(trunk_id, started_at)` checked/inserted under `pg_advisory_xact_lock(trunk_id)` | Yes | Medium | No new infra; 30 starts/min is negligible load; leases self-heal after pod death. |
| C. Redis/ElastiCache token bucket (Lua) + counting semaphore | Yes | Medium + new infra | Better at hundreds of CPS / many trunks; another PII-free but critical dependency. |
| D. Single active "dialer" per trunk (leader lease) with hot standby; other pods only schedule | Yes | Medium | Matches physics (one trunk = one owner); failover must rebuild in-flight count from DB leases. |

**Recommendation:** implement **A behind a `TrunkBudget` interface** now (sim-verifiable, with a safety margin, e.g. 28 starts/60 s, because the vendor stamps starts *after* the API RTT), and specify **B** as the production implementation of the same interface (2-week item). Until B ships: **pin ECS desired count = 1 dialing task (+1 standby with `RUN_DIALER=false`) or split budgets statically and disable autoscaling** — stated explicitly as a mitigation, not a distributed solution. Keep 429 handling as defence in depth (no attempt burn, jittered backoff, no immediate re-queue).

### 5.3 Worker lifecycle & exception recovery
| Option | Notes |
|---|---|
| A. **Structured `try/except/finally` in `handle()`**: catch `TimeoutError` explicitly (outcome `timeout`, call *was* placed — vendor CDR exists — counts as attempt, retryable); generic `Exception` ⇒ release claim back to `pending` with backoff; `finally` releases the slot exactly once. | Minimal, local, testable. **Recommended.** |
| B. Supervisor that restarts dead worker coroutines | Workers don't actually die here; doesn't release leaked resources. Useful later as defence. |
| C. Per-call task + watchdog/reaper scanning for stale `in_progress` | Needed anyway for *crash* recovery (pod killed). Production: lease expiry reaper. |

**Recommendation:** A now; C as the lease reaper (2-week). Use `asyncio.Semaphore`/`BoundedSemaphore` (or guard) in `SlotPool` to make double-release an error.

### 5.4 Attempt accounting
| Option | Crash behaviour | Notes |
|---|---|---|
| A. Increment after outcome | Crash mid-call ⇒ **under-count** ⇒ possible 4th call (compliance-unsafe) | Rejected. |
| B. **Increment in the atomic claim; compensate (−1) on 429** | Crash ⇒ over-count (safe direction: fewer calls) | **Recommended** — "fail toward fewer calls". |
| C. Derive attempts from `call_attempts` rows with vendor-confirmed status; reconcile with CDR | Most accurate; needs vendor call-id/webhook | Target design. |

Policy questions to confirm with lender: does a 503 "placed but failed" count? (currently yes); does a hung/unanswered INVITE count? (we assume yes — the vendor has a CDR).

### 5.5 Compliance window enforcement
| Option | Notes |
|---|---|
| A. Fix predicate only (`start <= t.time() < end`, tz-normalised to IST) | Necessary, insufficient (stale queue items). |
| B. **A + dial-time gate** immediately before `tel.dial`, with a guard margin (`now + guard < end`, guard ≥ vendor API RTT; configurable "last dial cutoff") | **Recommended.** Out-of-window items released back to `pending`, **no attempt burned**, `next_attempt_at` = next window start. |
| C. B + end-of-call cutoff (do not start calls that could run past 19:00, e.g. cutoff 18:50) | Policy choice. Hint's 18:58→19:04 case. **Our assumption:** the rule governs *initiation* (CDR start, which is what `report.py:38-41` measures); calls in progress at 19:00 are allowed to finish. Make `last_dial_cutoff` configurable and ask lender compliance whether they want 18:50 or a hard 19:00 hang-up. |

### 5.6 Safe shutdown & long-running call ownership
Facts: Fargate `stopTimeout` max = 120 s; calls ≤ 600 s; deploys and scale-in both SIGTERM tasks.

| Option | Solves or mitigates? | Notes |
|---|---|---|
| A. SIGTERM handler + drain (stop intake, finish in-flight, exit) + `stopTimeout=120`, `init: true`/exec-form | **Mitigates**: covers calls with ≤120 s left | Necessary in any design. |
| B. **ECS task scale-in protection** (`PUT $ECS_AGENT_URI/task-protection/v1/state`, `ProtectionEnabled`, `ExpiresInMinutes`) set while any call is in flight, cleared when idle | **Solves** for scale-in and service deployments (protected tasks are not stopped until protection is cleared/expires) [needs verification in AWS docs/LocalStack] | Requires `ecs:UpdateTaskProtection`; a constantly-busy task never drains ⇒ combine with an intake stop signal (e.g. task sees it's on an old task-definition revision, or a DB "drain generation" flag). Does **not** cover Spot interruption, AZ loss, OOM. |
| C. Remove CPU autoscaling (fixed desired count) | **Removes** the scale-in trigger | Justified by trunk being the capacity limit (§7.5). |
| D. Decouple call ownership from the pacer process: vendor returns `call_id` at start, outcome via webhook/CDR into the DB; pacer death never cuts a call | **Solves** structurally | Depends on the vendor API (assumption: media/session isn't hosted in the pacer task). Quarterly. |
| E. Lease + reconcile for anything that still dies | Recovery | Stranded `in_progress` with expired lease ⇒ check vendor CDR ⇒ record outcome or schedule retry after backoff; never immediate redial. |

**Recommendation:** A + B + C now (code for A; TF for B's IAM + C), E as the 2-week reaper, D as the target.

---

## 6. Recommended technical architecture (Day-1 fix)

```mermaid
flowchart LR
  Sch["Scheduler (any # of replicas)\nclaim-on-enqueue lease (D)"] -->|"ids only"| Q[["Queue / SQS (hint)"]]
  Q --> W["Worker.handle()"]
  W --> G1{"dial-time compliance gate\nIST, [08:00, cutoff), guard"}
  G1 -- no --> R1["release → pending @ next window\n(no attempt burned)"]
  G1 -- yes --> SL["TrunkBudget.acquire_channel()"]
  SL --> CL{"atomic claim UPDATE…WHERE\npending ∧ due ∧ attempts<cap\n(attempts+1, lease)"}
  CL -- rowcount 0 --> DROP["drop stale item (log claim_rejected)"]
  CL -- won --> RT["TrunkBudget.acquire_start() ≤28/60s\nre-check gate"]
  RT --> D["tel.dial (wait_for 600s)"]
  D -->|outcome| FIN["finish attempt, retry/close, clear lease"]
  D -->|429| C429["attempts−1, backoff+jitter, release claim"]
  D -->|TimeoutError| TO["outcome=timeout (counts), retry"]
  D -->|other exc| EX["release claim, backoff"]
  FIN & C429 & TO & EX --> REL["finally: release channel once"]
```

**A. Implementable and verifiable in the local simulator**
- Atomic claim (C) + claim-on-enqueue lease (D) in `store.py`/`scheduler.py`/`dispatcher.py`.
- Strict tz-aware window + dial-time gate + guard; out-of-window release without attempt burn.
- `try/except/finally` lifecycle; `TimeoutError` handled; slot released exactly once.
- Process-local `TrunkBudget` (channels + sliding-window starts with margin); 429 compensation + backoff.
- PII-free structured logs to stdout (and file for the harness), append mode.
- SIGTERM/stop-event drain in `main.py`; heartbeat file for liveness.

**B. Must change for multiple independent ECS tasks**
- `TrunkBudget` backed by Postgres leases/advisory lock (or Redis) — not process-local.
- Lease reaper + vendor-CDR reconciliation for stranded claims.
- SQS: visibility ≥ max call + margin *or* delete-after-claim (DB is source of truth) + DLQ.
- Task scale-in protection + intake-stop signal; no CPU autoscaling.
- Scheduler can stay multi-replica (claims make it safe) — no leader election needed.

---

## 7. Infrastructure remediation strategy

### 7.1 Static scan input (checkov, offline)
31 Terraform failures + 3 Dockerfile failures (CKV_AWS_17 public RDS, 16 unencrypted, 133 no backups, 157 single-AZ, 293 no deletion protection, 62/63/286-290/355 IAM `*`, 249 same exec/task role, 333 public IP, 27 SQS unencrypted, 66/158 log retention/KMS, 65 no Container Insights, CKV_DOCKER_2/3/7 …).
**What checkov did not catch** (judgement items): SQS visibility 60 s vs 10-min calls; `exit 0` health check; us-east-1 residency; CPU autoscaling on a trunk-bound service; `stopTimeout=30`; secrets as plain env vars; scheduler in every task; `.env` baked into the image.

### 7.2 Infra ↔ incident interactions
- **SQS message during a 10-minute call:** worker receives the message (visibility 60 s). If it deletes only after the call, the message becomes visible again at t+60 s; another task receives it and — with the original non-atomic check — dials the borrower again (and again at t+120 s…). If it deletes on receive, a crash loses it (stranded). Fix: DB claim is the source of truth; delete message **after a successful claim** (or on claim rejection); visibility timeout ≥ processing-to-claim time (e.g. 120 s) — or, if keeping messages until completion, visibility ≥ 660 s with a `ChangeMessageVisibility` heartbeat; redrive to DLQ after 5 receives; retention ≤ 1 day (no next-morning surprises); SSE-SQS/KMS.
- **Scale-in cut-offs:** CPU scale-in → SIGTERM ignored by PID 1 → SIGKILL at 30 s → calls dropped, rows stranded.
- **Green health checks:** `exit 0`; logs not in CloudWatch → no alarm surface.
- **429 storm:** N tasks × own limiter (none) × own scheduler against one trunk; scaling out on CPU made it worse.

### 7.3 Prioritised changes (fix now → next)
| P | Change | Solves / mitigates |
|---|---|---|
| P0 | RDS private (`publicly_accessible=false`), SG ingress only from task SG; rotate DB password & vendor key; `manage_master_user_password` (Secrets Manager) + `secrets` in task def; delete secrets from `.env`, TF and image; `.dockerignore` | Solves exposure (rotation needed because already leaked) |
| P0 | Region → `ap-south-1` (provider, awslogs, ECR); KMS CMK in-region for RDS, SQS, Logs | Solves residency (for new deploys; migration of existing US data + deletion is an ops task) |
| P0 | Separate execution role (ECR pull, logs, read specific secrets) and task role (SQS on one queue ARN, `ecs:UpdateTaskProtection`, KMS decrypt scoped) | Solves over-privilege |
| P0 | Disable CPU autoscaling; fixed desired count (dialer budget global or count=1 dialer) | Solves amplification |
| P1 | ECS: private subnets, `assign_public_ip=false`, NAT (vendor API on internet) + VPC endpoints (SQS, ECR, Logs, Secrets); `stopTimeout=120`; `initProcess`/signal-safe entrypoint; real health command; `deployment_circuit_breaker {rollback=true}`; `minimum_healthy_percent=100`, `maximum_percent=200`; image by immutable tag/digest; Container Insights | Mitigates cut-offs; solves blind health |
| P1 | SQS: visibility per §7.2, DLQ + redrive, encryption, retention 1 d | Solves redelivery class |
| P1 | RDS: encrypted, Multi-AZ, backups 7–35 d, deletion protection, final snapshot, IAM auth, Performance Insights, `rds.force_ssl` | Resilience |
| P1 | Log group: retention (30 d proposal), KMS; app logs to stdout JSON without PII | Solves cost growth & PII retention |
| P2 | Remote state (S3+DynamoDB lock, encrypted), provider/version pins, tags, AWS Config/Security Hub guardrails, WAF n/a | Hygiene |
| P2 | Dockerfile: `python:3.12-slim` pinned by digest, non-root user, `tzdata` available, read-only root FS, `HEALTHCHECK` | Reproducibility/security |

### 7.4 Draining calls longer than the stop window — feasibility
- SIGTERM → stop intake immediately (scheduler + queue polling), keep in-flight calls, exit when zero or at ~110 s.
- Calls with > 110 s remaining **cannot** be finished inside a stop window. Only three honest options: (1) prevent the stop (task protection while busy; no autoscale), (2) make the call independent of the task (vendor/webhook ownership), (3) accept the drop and reconcile (lease + CDR) without redialing blindly. We recommend (1) now, (2) as target, (3) always as the backstop.
- Deploy flow with protection: new revision starts → old tasks detect they are not the current revision (or a drain flag) → stop intake → clear protection when idle → ECS stops them. Worst-case deploy duration ≈ longest call (10 min). Verify with LocalStack/AWS docs that service deployments honour protection [**needs verification**].

### 7.5 Autoscaling decision
Capacity is bounded by the trunk (40 channels, 30 starts/min), not CPU. Throughput ≈ min(channels / mean hold time, 30/min). With mean hold ≈ 113 s (no hangs) – 123 s (2 % hangs, 600 s timeout) [C, from `telephony.py` distributions], 40 channels give ≈ 1,170–1,270 dials/h; the start limit (1,800/h) binds only above ≈ 57–62 channels. **Do not autoscale on CPU or queue depth.** Run a fixed count for availability (2 tasks across 2 AZs) with a *global* budget; scale only when trunk capacity is added (config change, not an autoscaling signal). Simulator backing: §8.2 concurrency sweep.

### 7.6 Alarms (page within 10 min)
| Alarm | Metric (EMF from pacer) | Threshold | Why it would have fired on 24-Nov |
|---|---|---|---|
| Stuck calls | `InFlightOlderThan(dial_timeout+120s)` | > 0 for 1×5 min | First hang leaked ≈ 08:10–08:20 |
| Dial stall | `DialsStarted` per 5 min while in window ∧ backlog > 0 | < 50 % of expected (≈ 45/5 min) for 2 periods | Decay visible by ~10:00 |
| Vendor 429 | `Vendor429` | > 5 per 5 min | Start-of-day burst + storm |
| Compliance | `DialStartedOutsideWindow` ∨ `RedialWithin10Min` ∨ `DialAfterTerminalOutcome` | > 0 (1 datapoint) | Duplicates from ~08:05 |
| Attempt integrity / errors | `AttemptsWithoutCDR` ∨ `UnhandledWorkerError` (log metric filter) | > 0 | Every 429 / every hang |
Plus infra: ECS RunningTaskCount ≠ desired, RDS CPU/connections, SQS `ApproximateAgeOfOldestMessage`, DLQ depth > 0.

### 7.7 Cost — method (numbers to be priced in REPORT with the AWS calculator for ap-south-1)
Per month = Fargate (tasks × vCPU × 730 h × vCPU-h price + GB × 730 × GB-h price) + RDS (instance-h × Multi-AZ factor + storage + backup) + NAT (hours + GB processed) + VPC endpoints (hours × AZ) + CloudWatch (ingest GB + stored GB + metrics/alarms) + SQS (requests/1M) + Secrets/KMS.
Volume drivers: today ≈ 10–13k dials/day/lender; target 5 lakh/day ⇒ ≈ 760 starts/min in an 11-h window. Logs: ~2 lines × ~200 B per dial ⇒ ~0.1 GB/month today, ~6 GB/month at target — small; NAT, RDS Multi-AZ and Fargate dominate AWS cost, and **telephony + LLM costs dwarf AWS** (state as assumption).

---

## 8. Regression testing and benchmarking plan

### 8.0 Harness & host calibration (important)
- This host is Windows; Python 3.14 has no `tzdata` → `ZoneInfo("Asia/Kolkata")` fails. Harness shim (outside repo) maps `Asia/Kolkata` to a fixed UTC+05:30 tz (IST has no DST — behaviourally equivalent).
- **Timer resolution distorts the simulator.** [V] Measured: at default Windows timer resolution, `asyncio.sleep(16.7 µs)` (a 0.02 sim-s DB round-trip) takes ≈ 10–15.5 ms real ⇒ **≈ 12–19 sim-seconds per DB round trip** (≈ 900× intended). With `timeBeginPeriod(1)` it's ≈ 1.1–1.6 sim-s, comparable to Linux epoll's 1 ms granularity. All numbers in this document use the calibrated harness unless marked "low-res". Before/after must use the **same** harness. A low-res batch (Python 3.12) is retained for comparison and showed the same qualitative failures.
- Commands (from repo root):
  `python <scratch>/shim/run_hires.py sim.run_campaign --seed 7 --log <scratch>/runs_hires_py314/default_s7.log --json <scratch>/runs_hires_py314/default_s7.json` (and the scenario flags listed in §8.2). Tests: `python <scratch>/shim/run.py pytest -q -p no:cacheprovider` (Python 3.12, which has pytest).

### 8.1 Why the existing tests pass despite the incident
- They test only pure helpers at safe points (10:30, 22:00, 07:00) — never 19:00–19:59 or minutes/timezones.
- No test touches `Dispatcher`, `Scheduler`, `Store`, exceptions, timeouts, 429, concurrency, duplicate items, logs, or vendor-vs-DB reconciliation.
- `test_slots` checks the happy path only (no exception between acquire and release).
- `test_attempt_cap` tests a helper that the dispatcher never calls.

### 8.2 Baseline results (original code)
Calibrated harness, original code, 8,000 borrowers, one run per cell unless noted (wall ≈ 37 s each). `c` = `--concurrency`, `h` = `--hang-rate`, `r` = `--replicas`.

| metric | default s7 | default s7 (repeat) | default s11 | r1 s7 | r3 s7 | h0.05 s11 | h0 s7 | h0 s11 | c20 h0 s7 | c120 h0 s7 | c120 s7 |
|---|---|---|---|---|---|---|---|---|---|---|---|
| dials_placed | 2050 | 2134 | 2094 | 2056 | 1972 | 717 | 13553 | 13563 | 6638 | 11257 | 5570 |
| vendor_429s | 559 | 630 | 551 | 561 | 600 | 419 | 2367 | 3123 | 59 | 48281 | 15578 |
| reached_rpc | 544 | 613 | 566 | 580 | 532 | 222 | 3773 | 3966 | 1555 | 4218 | 1807 |
| ptp_borrowers | 216 | 230 | 224 | 215 | 219 | 80 | 1467 | 1526 | 674 | 1384 | 584 |
| never_dialed | 7200 | 7111 | 7141 | 6999 | 7200 | 7600 | 2618 | 2254 | 6025 | 0 | 4440 |
| stuck_in_progress | 39 | 40 | 40 | 40 | 40 | 40 | 39 | 40 | 20 | 0 | 117 |
| dup_dials_within_10min | 65 | 131 | 70 | 85 | 272 | 22 | 3979 | 3734 | 565 | 811 | 424 |
| dials_after_ptp | 210 | 217 | 216 | 165 | 203 | 43 | 1334 | 1272 | 957 | 11 | 293 |
| borrowers_over_attempt_cap | 204 | 56 | 8 | 0 | 98 | 0 | 1133 | 902 | 1336 | 18 | 386 |
| out_of_window_dials | 0 | 0 | 0 | 0 | 7 | 0 | 1123 | 1139 | 538 | 0 | 34 |
| latest_dial | 13:40 | 13:54 | 14:14 | 16:12 | 19:12 | 10:55 | 20:00 | 20:02 | 20:01 | 15:14 | 19:58 |
| attempts_burned_without_dial | 179 | 231 | 184 | 340 | 193 | 185 | 1540 | 2034 | 59 | 7544 | 2525 |
| log_lines_with_phone_numbers | 4619 | 4858 | 4699 | 4633 | 4504 | 1813 | 29441 | 30209 | 13315 | 70795 | 26598 |

Dials per hour (08 → 19):
- default s7: 918 / 474 / 313 / 212 / 108 / 25 / 0 / 0 / 0 / 0 / 0 / 0
- h0.05 s11: 587 / 99 / 31 / 0 …  (collapse in ~2 h)
- h0 s7: 1252 / 1098 / 1133 / 1189 / 1139 / 1124 / 1094 / 1110 / 1153 / 1077 / 1061 / **1117 at 19:xx**
- c20 h0: ≈ 540–610/h flat · c40 h0: ≈ 1,060–1,250/h · c120 h0: ≈ 1,690–1,760/h (≈ the 1,800/h start cap; finished the whole book by 15:14 with 48k 429s and 7.5k burned attempts)

Readings:
- **Channel-bound at 40:** throughput roughly doubles 20→40 channels (≈ 560 → ≈ 1,130/h) and plateaus near the 30-starts/min cap at 120 (≈ 1,740/h, +54 % not +200 %), with 429s ×20. Matches the Little's-law model (§9.4). Points above 40 are not purchasable on this trunk.
- **`--replicas 1` still duplicates** (85 within 10 min, 165 after PTP): the root cause is the missing claim, not just two schedulers. `--replicas 3` worsens duplicates (272).
- **Hang rate drives collapse speed:** 5 % hangs kill the pacer by ~10:00.
- **Variance:** `borrowers_over_attempt_cap` ranges 8–204 across default runs → it is timing-dependent; any after-fix claim must hold across seeds and repeats.
- Low-res batch (Python 3.12, default Windows timer) showed the same failure modes with lower absolute throughput (e.g. default s7: 1,578 dials, 40 stuck, 0 out-of-window; h0 s7: 892 out-of-window) — retained for transparency, not used for comparisons.

Targeted reproductions (`repro.py`, original code, deterministic):

| # | Scenario | Vendor truth | Pacer belief |
|---|---|---|---|
| S1 | same borrower, two queue items, sequential | 2 CDRs | attempts = 2 |
| S2 | same borrower, two items, concurrent | 2 CDRs | — |
| S3 | two scheduler ticks, 50 due | — | 100 queue items, 50 unique |
| S4 | hung INVITE | CDR `hung` | `TimeoutError` escaped, slot leaked (1/2 free), row `in_progress`, attempt never finished |
| S5 | trunk saturated, three dispatches | **0 CDRs**, 3 × 429 | attempts = 3 → locked out; 3 items re-queued |
| S6 | item enqueued 18:59, handled at 21:00 | CDR at 21:01 | — |
| S7 | first call PTP, stale item | `['ptp', 'no_answer']` | — |

### 8.3 Regression tests to add (each must FAIL on original, PASS after fix)
Deterministic: use `MockTelephony(hang_rate=1.0)` for hangs, pre-filled `_starts` / or a test-only fake vendor implementing the same `dial()` contract (no change to `telephony.py`), high `SimClock` speed, no real sleeps beyond ms.
1. `test_hung_call_releases_slot_and_schedules_retry` (S4).
2. `test_stale_duplicate_item_not_redialed` (S1) and `test_concurrent_duplicate_items_dial_once` (S2).
3. `test_two_scheduler_replicas_enqueue_each_borrower_once` (S3).
4. `test_ptp_borrower_never_redialed` (S7).
5. `test_rate_limited_does_not_burn_attempt_and_backs_off` (S5).
6. `test_window_end_exclusive_and_minute_aware` (18:59 ✓, 19:00/19:20/19:41 ✗; start 08:30 respects minutes).
7. `test_window_check_normalises_utc_to_ist`.
8. `test_out_of_window_item_not_dialed_and_released_without_attempt` (S6).
9. `test_attempt_cap_enforced_at_dial_time`.
10. `test_logs_contain_no_pii` (capture records; regex for 10-digit phone, names, amounts).
11. `test_limiter_never_exceeds_starts_per_window` (property-style over randomised arrivals).
12. `test_shutdown_drains_in_flight_and_starts_nothing_new`.
13. `test_unexpected_exception_releases_claim_and_slot` (inject failing store method).
14. `test_slot_release_is_idempotent_or_raises`.

### 8.4 Before/after experiment design
- Seeds: 7, 11, 23. Scenarios: default; `--replicas 1/3`; `--hang-rate 0 / 0.05`; `--concurrency 20 / 60 / 120` (with hang 0 and default); ideally `--borrowers 4000` (non-capacity-bound) to check invariants when the book is exhausted.
- Repeat key cells ×2 (±10 % timing variance); report median and range.
- **Hard invariants (must be exactly 0 in every run):** `dup_dials_within_10min`, `dials_after_ptp`, `borrowers_over_attempt_cap`, `out_of_window_dials`, `attempts_burned_without_dial`, `log_lines_with_phone_numbers`; `latest_dial < 19:00`; `stuck_in_progress == 0` (given calls end ≤ cutoff + 10 min < 20:00).
- **Throughput (relative):** `dials_placed`, `reached_rpc`, `ptp_borrowers`, `never_dialed`, dials/hour flatness (hour 17 / hour 9 ≥ 0.8).
- **Resilience:** `vendor_429s` ≈ 0 at default; hang sweep shows proportional loss.
- Anti-overfitting: choose limiter margin/guard from first principles (vendor RTT, window length), not by tuning to seed 7; test on seeds not used during development (23, 42).

---

## 9. Future architecture (50 lenders, ~5 lakh dials/day)

### 9.1 What breaks, in priority order
1. **Telephony capacity is the binding constraint**: 5 lakh dials over 11 h ≈ 760 starts/min ⇒ ≥ 26 trunks at 30 starts/min, and by Little's law ≈ 760/min × ~1.9–2.1 min hold ≈ **1,450–1,600 concurrent channels** (≈ 37–40 trunks of 40). No pod count changes this.
2. Per-process slots/limits (wrong the moment there is >1 pod) → need shared, leased capacity per trunk.
3. No tenant model (`fetch_due` ignores `lender_id`, one global config) → isolation and fairness.
4. Queue-as-truth + at-least-once delivery → needs DB-as-truth state machine.
5. Compliance logic hard-coded (single window, no holidays/DND/consent, lifetime attempts).
6. Voice-agent (LLM) concurrency: ~1,500 simultaneous conversations — *here* the GLM latency question becomes real (AI capacity, not pacer).
7. Observability/audit: no metrics, no immutable audit trail, logs with PII.

### 9.2 Target pacer design
- **State:** Aurora PostgreSQL; `call_attempt` state machine `scheduled → claimed(lease) → dialing → in_call → completed|failed|expired`, idempotency key = attempt_id passed to vendor; vendor CDR/webhook ingestion + continuous reconciliation.
- **Claiming:** `SELECT … FOR UPDATE SKIP LOCKED` / conditional `UPDATE` with lease; reaper with CDR reconciliation.
- **Capacity & rate:** a *Capacity Manager* per vendor trunk (channels + CPS) — Postgres leases at first, Redis/ElastiCache token buckets when CPS × trunks grows; trunk registry (vendor, channels, CPS, region, cost); router chooses trunk.
- **Fairness:** weighted deficit-round-robin across lenders on each trunk according to contracted share; per-lender quotas and burst caps; per-lender kill switch.
- **Compliance service (policy-as-data):** per lender/regulation windows, holidays, DND/consent, attempts per day/week, cool-off after PTP/refusal; evaluated at claim **and** at dial; every decision written to an append-only audit log (S3 Object Lock).
- **Multi-tenancy:** `lender_id` in every key and query; Postgres Row-Level Security; per-lender KMS key for exports/archives; silo option (separate DB/account) for lenders that require it.

### 9.3 Target AWS
ECS Fargate (dialer, scheduler, webhook ingest as separate services) in private subnets across 3 AZs of **ap-south-1**; Aurora PostgreSQL Multi-AZ; optional ElastiCache Redis Multi-AZ; SQS only for webhook/event fan-in with DLQs; Secrets Manager + KMS CMKs; CloudWatch EMF metrics + alarms; S3 (Object Lock) for audit/CDRs; **DR in ap-south-2 (Hyderabad)**: Aurora Global Database secondary, pilot-light ECS, Route 53/config switch; RPO ≈ seconds, RTO ≈ < 1 h (to agree with business).

### 9.4 "2× throughput" — binding constraint and how to verify
- Model [C]: mean channel hold ≈ 113 s (no hang) / 123 s (2 % hang). 40 channels ⇒ ≈ 1,170–1,270 dials/h. Start cap ⇒ 1,800 dials/h, binding above ≈ 57–62 channels.
- Experiment: `--hang-rate 0 --concurrency {20,40,60,80,120}` × seeds {7,11}; plot dials/h vs concurrency: expect linear growth until ≈ 60, then a plateau at ≈ 1,800/h with 429s rising. (Sim channel cap is not enforced, so points > 40 are "what if we bought channels".)
- What actually raises throughput: (1) fix the leak & duplicates (largest gain); (2) more licensed channels **and** a second trunk/vendor (both limits must move for 2×); (3) shorten unproductive hold time (hung-INVITE detection via vendor setup timeout/hang-up API; ring timeout); (4) prioritise right-party-contact likelihood (best-time-to-call) so the same dials yield more RPCs.

### 9.5 Roadmap
- **Immediate (this assessment):** §10 checkpoints.
- **2 weeks:** Postgres-backed TrunkBudget + lease reaper + CDR reconciliation; task scale-in protection + intake-stop on deploy; EMF metrics + 5 alarms; per-day attempt accounting; ap-south-1 migration runbook & US data deletion; secrets rotation.
- **Quarter:** multi-trunk/multi-vendor capacity manager; tenant model with RLS & fairness; compliance policy service + audit log; webhook-owned call state (pacer restarts never touch calls); DR in ap-south-2 with game-days; load test at 760 starts/min against a vendor stub.

---

## 10. Prioritised implementation checkpoints

Assumes ~4.5 h remain; adjust if less. Commit after each checkpoint (`git init` first; commit pristine tree as baseline).

| CP | Objective | Files | Deps | Est. | Acceptance | Tests | Risks |
|---|---|---|---|---|---|---|---|
| 0 | Baseline capture: `git init`, `.gitignore` caches, commit original; save baseline JSONs to `bench/before/`; record commands | `.gitignore`, `bench/` | — | 10 m | Baseline table reproducible | — | Forgetting host calibration note |
| 1 | Worker lifecycle: `try/except/finally`, TimeoutError, generic error releases claim; SlotPool hardening | `dispatcher.py`, `slots.py` | 0 | 30 m | No `unhandled error` lines; `stuck_in_progress≈0`; flat dials/h | 1, 13, 14 | Masked bugs surface (expected) |
| 2 | Atomic claim + eligibility re-check; scheduler claim-on-enqueue lease | `store.py`, `dispatcher.py`, `scheduler.py` | 1 | 45 m | dup/after_ptp/over_cap = 0 for replicas 1/2/3 | 2, 3, 4, 9 | Lease length vs backlog; SQLite `rowcount` semantics |
| 3 | Compliance: strict tz-aware predicate, dial-time gate + guard, release without attempt | `compliance.py`, `dispatcher.py`, `config.py` | 2 | 25 m | out_of_window = 0 incl. hang 0; latest < 19:00 | 6, 7, 8 | Guard too small for host RTT |
| 4 | TrunkBudget (channels + sliding-window starts, margin); 429 compensation + backoff | new `budget.py`, `dispatcher.py`, `config.py` | 2 | 35 m | 429 ≈ 0 default; burned = 0 at conc 120 | 5, 11 | Under-utilisation if margin too big |
| 5 | PII-free structured logging to stdout + file (append) | `logging_utils.py`, `dispatcher.py`, `scheduler.py` | 1 | 15 m | `log_lines_with_phone_numbers = 0` | 10 | Harness reads file path → keep file handler |
| 6 | Graceful shutdown + heartbeat; optional task-protection client (stdlib `urllib`, env-gated) | `main.py` | 1–4 | 25 m | drain test passes | 12 | Over-scoping |
| 7 | Infra: Terraform (§7.3 P0/P1), Dockerfile, `.dockerignore`, `.env.example`; `terraform fmt`, checkov re-run | `infra/main.tf`, `Dockerfile`, `.env` | — | 45 m | checkov failures reduced, judgement items fixed | static scans | Can't `terraform validate` without provider download (needs approval) |
| 8 | After-benchmarks (same harness, §8.4 matrix) | `bench/after/` | 1–6 | 30 m (bg) | All invariants 0; throughput ↑ | — | Timing variance |
| 9 | REPORT.md, AI_LOG.md, README; walkthrough prep (live "what-ifs") | docs | all | 60 m | ≤ 6 pages; every claim cites evidence | — | Time squeeze → keep CP7 to P0/P1 |

If time is short: CP 0-1-2-3-5 are the must-haves; CP4 can fall back to "429 does not burn attempts + backoff"; CP6 can be documented with code sketch.

---

## 11. Critical self-review

- **Weak assumption — media ownership.** We assume killing the pacer task cuts the call (consistent with "30+ calls cut off at 18:00"). If calls are actually hosted by the vendor/voice agent, a pacer kill strands *results*, not calls — then the priority flips from task protection to reconciliation. Ask the voice-platform team.
- **Weak assumption — "attempt" definition.** We count 503-failed and hung INVITEs as attempts (CDR exists), not 429s. The lender may define an attempt as "phone rang". This changes cap behaviour → confirm.
- **19:00 rule interpretation.** We gate *initiation*. A stricter reading (no conversation after 19:00) needs a last-dial cutoff ≈ 18:50 and/or forced hang-up at 19:00. Report metric measures starts only; don't let the harness define compliance.
- **Process-local TrunkBudget is not a distributed solution** and the sim cannot falsify that. Until the Postgres-backed budget ships, production safety relies on running one dialing task — an operational constraint that must be written down and enforced in TF (desired_count / RUN_DIALER).
- **Race still open:** atomic claim + lease does not stop a *second* dial if the lease expires while a long/hung call is still active (lease < call length). Lease must be ≥ dial_timeout + margin and renewed; reaper must reconcile with CDRs before retrying.
- **Rate limiter margin vs vendor clock.** Vendor stamps the start after the API RTT; our limiter timestamps before. Bursty RTT variance can still produce occasional 429s — acceptable *only* because 429 no longer burns attempts.
- **Task protection** semantics during deployments and its interaction with circuit breaker/rollback need verification (AWS docs / LocalStack). A permanently busy task blocks deploys unless intake stops — easy to get wrong.
- **Scheduler lease (D)** could hide borrowers for the lease duration if a message is lost; acceptable (self-healing) but it adds latency — keep lease short (e.g. 5–10 min) and measure `never_dialed`.
- **Simulator fidelity.** Host timer resolution changes absolute numbers (§8.0); the mock doesn't enforce 40 channels; `--replicas` ≠ multi-pod. Claims about multi-pod behaviour are therefore argued, not measured — say so in the walkthrough.
- **CPU-high ⇐ 429 hot loop** is a hypothesis; we should not present it as fact.
- **Possible over-engineering:** a Postgres lease table for channels may be overkill if the business accepts "one dialer per trunk"; a leader-elected single dialer is simpler to explain and enough at 30 starts/min. Revisit for the walkthrough: for *one* trunk, D (single dialer) may be the better 2-week choice; B wins once there are many trunks shared across pods.
- **Dropping SQS** (DB-as-queue) may be the cleaner end-state; we defer it only for change-risk reasons.
- **Residency** — DPDP permits most cross-border transfers; the binding requirement is probably the lender's contract/RBI outsourcing expectations. Don't overstate the law; ask the DPO.
- **Hidden caches in the zip** — we used only the plaintext test *names* we happened to see in `.pytest_cache`; we did not read the bytecode. Disclose it.

---

## 12. AI_LOG.md entry (Phase 1)
See `AI_LOG.md` in the repo root.

---

## 13. Executive summary (plain language)
- **What broke:** (1) When a phone line hung, the pacer gave up waiting but forgot to hand the line back. After ~40 hangs (about 2 hours) it had no lines left — that is the "throughput cliff", and why restarts helped briefly. The LLM is not involved. (2) Nothing "reserved" a borrower before calling, so copies of the same borrower in the queue (two schedulers, re-queues, later SQS redelivery) caused repeat calls — even right after a promise to pay. (3) The 7 pm rule was written as "hour ≤ 19", which allows 19:00–19:59, and it was only checked when queuing, not when dialing. Fixing (1) makes (2) and (3) *worse* in the numbers, because the pacer stays alive into the evening. (4) Rejected calls (vendor 429 "too many starts") still used up a borrower's daily attempts. (5) Logs printed names, phone numbers and amounts.
- **Infrastructure made it worse:** CPU autoscaling added pacer copies that each believed they owned the whole 40-line trunk; scaling in killed tasks after 30 s while calls last up to 10 min; the health check always said "OK"; the database was on the public internet with a password in the code; data sat in the US; logs were kept forever.
- **Key decisions:** the database becomes the single source of truth with an *atomic claim* per call (works with any number of pods); compliance is checked at the moment of dialing; attempts count only real calls; one shared budget for lines and call starts; no CPU autoscaling; graceful drain plus ECS task protection for long calls; everything moves to Mumbai, private, encrypted, with real secrets handling and alarms.
- **"Double throughput"** will not come from more concurrency on the same trunk: the trunk (40 lines, 30 starts/min) is the limit. It needs fixing the leak (biggest win), plus buying more lines *and* call-start capacity (second trunk/vendor).
