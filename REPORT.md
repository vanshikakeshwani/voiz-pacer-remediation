# INC-2411 — VOIZ pacer: RCA, fixes, results, infrastructure, way forward

Evidence lives in the repository: commits (`git log`), `bench/` (every benchmark run), `bench/checkpoints/cp*/`
(tests failing before each fix), `infra/README.md` (infrastructure detail), `PHASE1_INVESTIGATION.md` (full option
analysis) and `AI_LOG.md`. Simulator numbers come from one Windows host with a calibrated runner (1 ms timer + IST shim,
see README). Nothing was deployed to AWS.

## 1. Executive summary

One code defect stopped the pacer, and three others stayed hidden behind it until that was fixed:

1. **A hung call leaked its channel.** The vendor never answers about 2 % of calls. The pacer's 600-second timeout
   raised an error that was never caught, so the channel was not returned. After about 40 hangs, all 40 channels were
   gone and dialing stopped. A restart reset the counter, which is why it "recovered for about 2 hours".
2. **No borrower was ever reserved before calling.** Two schedulers and every tick re-queued the same borrowers, so
   stale copies redialed people, including straight after a promise to pay (PTP).
3. **The 19:00 rule was written as `hour <= 19`, and checked only when queuing,** so calls went out until 20:00.
4. **A vendor 429 (call not placed) still used up an attempt** and was re-queued immediately. Logs printed name, phone
   and amount.

The infrastructure amplified all of this:
- CPU autoscaling ran six pacers, each believing it owned the 40-channel trunk.
- A 60-second SQS visibility timeout let messages reappear during calls lasting up to 10 minutes.
- On scale-in, `python` as PID 1 ignored SIGTERM, so ECS killed tasks after 30 seconds and cut calls.
- The health check was `exit 0`. The database was public, in us-east-1, and its password was in code.

**Result, default day, seed 7 (mean of 2 runs, original → final):**
- dials 2,092 → 11,664 (**5.6×**); right-party contacts 578 → 4,154 (**7.2×**); PTP borrowers 223 → 1,344 (**6.0×**);
  borrowers never dialed 7,156 → 2;
- duplicates, calls after PTP, over-cap borrowers, after-hours calls, wasted attempts and PII log lines: **0 in all
  11 final runs**;
- vendor 429s 594 → 12.

## 2. Original design and failure mechanisms

```
schedulers ×N (no claim) ─► queue ─► 40 workers ─ local slot ─► dial (wait_for 600 s) ─► vendor (40 channels, 30 starts/min)
   └ window check only here, hour<=19        └ "in_progress?" check only; attempts+1 before dial; slot release not in finally
```
In production, every ECS task ran that whole picture. Each task had its own scheduler and its own 40 local slots.

## 3. Root causes

| Symptom | Root cause (file:line, original `788968a`) | Evidence |
|---|---|---|
| Throughput cliff, recovered on restart | Hung INVITE → `asyncio.TimeoutError` is not a `TelephonyError` → escapes `handle()` before `slots.release()`. Each hang leaks one slot permanently and leaves the borrower `in_progress` (`dispatcher.py:40-58,76-79`). | Baseline: dials/h 918→474→313→212→108→25→0; 40 `unhandled error` lines = 40 stuck borrowers. Traceback ends at `telephony.py:76`, the same as INCIDENT.md. About 2 % of ~2,050 dials ≈ 41 hangs, which exhausts 40 slots in about 2 h. Repro S4 and 13 tests that fail on the original. |
| Called twice / redial after PTP | No claim: schedulers re-enqueue `pending` rows (`scheduler.py:38-40`); the worker only skips rows that are `in_progress` at that instant, so a stale item for a `done` (PTP) or retry-scheduled row is dialed (`dispatcher.py:27-33`). | Repro: two copies of a borrower → 2 vendor calls; PTP then a stale item → a second call. `--replicas 1` still duplicates (85). With the leak removed (`--hang-rate 0`): 3,979 duplicates and 1,334 calls after PTP. |
| Calls at 19:20 / 19:41 | `cfg.window_start.hour <= now.hour <= cfg.window_end.hour` treats 19:00–19:59 as inside the window, and the window is checked only at enqueue (`compliance.py:9`, `scheduler.py:34`). | `within_calling_window(19:41)` returns True. An item queued at 18:59 was dialed at 21:01. **Masked**: 0 out-of-window calls in the baseline because the pacer was already dead, but 1,123 with `--hang-rate 0`. |
| 3/3 attempts, 0–1 rings | `attempts+1` before dialing; a 429 (vendor: *not placed*) keeps it and re-queues immediately (`dispatcher.py:33,44-49`). | Repro: 3 × 429 → 0 vendor calls, attempts = 3. Baseline: 179–231 burned attempts per day; 2,525 at concurrency 120. |
| 429 storm | No call-start limiter. 40 workers start at once against 30 starts/min. Hot re-queue loop. More tasks multiply it. | 551–630 429s per day at 40 channels; 15,578 at 120. |
| PII in logs | `log.info("dialing … name=%s phone=%s due=INR %s")` and two more lines (`dispatcher.py:37,55,61`). | ≈ 4,600–4,900 log lines with phone numbers per day. |
| Calls cut at 18:00 scale-in | PID 1 had no SIGTERM handler; `stopTimeout = 30` (`main.tf:116`); calls last ≤ 600 s; Fargate's maximum stop timeout is 120 s. | Code and config reading; no drain existed. |
| Health green all day | `healthCheck.command = ["CMD-SHELL","exit 0"]` (`main.tf:125`). Logs went to a container file, so nothing reached CloudWatch (`logging_utils.py:10-13`). | Config. |
| RDS reachable, data in US, logs cost | `publicly_accessible = true`, SG `0.0.0.0/0`, password in TF/.env, `region = "us-east-1"`, log group with no retention (`main.tf:15,30-70`). | Config. Checkov: 31 failures. |

## 4. Claims in the thread that were wrong or misleading

- **"The LLM is slowing calls" (GLM p95 at 10:30):** the pacer contains no LLM call, and the collapse reproduces
  without one. A slower agent would lengthen calls proportionally. It would not cause a decay to zero, or recovery on
  restart.
- **"Bump max_concurrency 40 → 120":**
  - The trunk is licensed for 40 channels.
  - The vendor allows 30 starts per minute, so the ceiling is 1,800 dials/h.
  - Measured on the original code at 120: 15,578 429s and 2,525 burned attempts.
  - In production the setting changed slots but not workers (`main.py:21,30`).
- **"Nothing is stuck in the DB":** 40 rows were `in_progress`, one per leaked slot.
- **"Health checks were green":** true, but the check was `exit 0`.
- **CPU-based autoscaling:** CPU is not the capacity signal. Each extra pod was another uncoordinated dialer on the same
  trunk.

## 5. Unreported issues found

- No compliance check at dial time, so a backlog would be dialed overnight (4-day SQS retention).
- Attempt cap not enforced at dial time.
- `attempts` is a lifetime counter, not per day.
- `MAX_CONCURRENCY` didn't change the worker count.
- A scheduler ran in every task.
- `fetch_due` ignores `lender_id`, which breaks multi-tenancy.
- The log file was truncated on every restart, destroying evidence.
- `.env` was copied into the image.
- `ZoneInfo("Asia/Kolkata")` fails without tz data.
- The supplied zip included stale bytecode of other sources and a hidden test module. I disclosed this and did not read
  it (AI_LOG).

## 6. Fixes (commit per checkpoint; tests committed first and failing)

| Checkpoint | Change | Key files |
|---|---|---|
| CP1 `2a97a51` | Slot held in a context manager, released exactly once; every dial outcome classified, so only cancellation escapes. | `dispatcher.py`, `slots.py` |
| CP2 `2ec0a32` | **Atomic claim**: one `UPDATE … WHERE status='pending' AND due AND attempts<cap RETURNING *` claims, reserves the attempt, bumps a fencing token and sets a lease. Later writes are fenced by that token. Expired or unknown outcomes are **quarantined**, never auto-redialed. Scheduler enqueue lease. Strict IST `[08:00,19:00)` with a 60 s API-latency guard, checked at enqueue, after each wait, and immediately before the vendor. A blocked call uses no attempt. | `store.py`, `compliance.py`, `scheduler.py` |
| CP3 `1796ddd` | **Shared trunk budget in the DB** (channel leases and a start log in short transactions; ≤30 starts per inclusive 65 s window; FIFO single wake-up). A 429 is refunded in the same transaction as the history row, with jittered 60–900 s backoff and no re-queue. PII-free `event=` logs, with redaction at source and stdout output. | `budget.py`, `logging_utils.py` |
| CP4 `464769c` | RUNNING → DRAINING → STOPPED on SIGTERM. ECS task protection (reference-counted, set before dialing). A meaningful `python -m pacer.health`. Uncertain calls at the drain deadline are quarantined and their channels held. | `lifecycle.py`, `health.py`, `main.py` |
| CP5 `a650a81`, `23fb3bf` | Infrastructure (§9), Dockerfile, alarms. | `infra/`, `Dockerfile` |

## 7. Options considered (full comparison: PHASE1_INVESTIGATION.md §5)

- **Duplicate prevention.**
  - *Process lock:* rejected; it only works inside one process.
  - *Leader-elected scheduler:* rejected alone; it doesn't stop stale or redelivered messages.
  - *SQS FIFO deduplication:* rejected; its window is only 5 minutes.
  - **Chosen: a conditional claim at dispatch.** The queue becomes a hint, and the database row decides. Correct for
    any number of schedulers or redeliveries, because Postgres re-checks the `WHERE` on the locked row.
- **Trunk limits.**
  - *Per-process limiter:* wrong as soon as there is more than one pod.
  - *Static split per pod:* breaks during autoscaling and deploy overlap.
  - *Redis:* adds a new critical dependency.
  - *Single elected dialer:* simplest, but failover must rebuild the in-flight count.
  - **Chosen: leases and a start log in the shared DB.** No new infrastructure, and 30 starts/min is trivial load.
    Implemented and tested on SQLite with two instances on one file; the Postgres design is specified but not run.
- **Uncertain outcomes.**
  - *Retry after backoff* (CP1): unsafe, because a delay doesn't prove the first call ended.
  - **Chosen: quarantine plus reconciliation** against vendor call records.
- **Shutdown.**
  - *SIGTERM drain alone:* covers only calls that finish within 120 s.
  - *Plus task protection and no autoscaling:* covers routine deploys and scale-in.
  - *Webhook-owned call state:* the long-term option.

## 8. Verification

**Tests:** 6 original → **93** (87 added). Before each fix, the new tests failed on the previous code:
13/17 (CP1), 24/29 (CP2), 13/14 (CP3), 22/22 (CP4). The cases that already passed are guards on behaviour that was
already correct. Records are in `bench/checkpoints/cp*/tests_before_fix.txt`.

**Simulator:** original vs final. Same harness, 8,000 borrowers. Repeats are means; ranges are in `bench/final/SUMMARY.md`.

| Metric | default s7 (2+2 runs) | default s11 (1/2) | replicas 3 | hang 0.05 | hang 0 | concurrency 120 |
|---|---|---|---|---|---|---|
| Dials placed | 2,092 → 11,664 | 2,094 → 11,631 | 1,972 → 11,599 | 717 → 10,374 | 13,553 → 12,497 | 5,570 → 11,849 |
| Dials in the 13:00 / 18:00 hour | 31 / 0 → 1,048 / 1,017 | 37 / 0 → 1,057 / 1,008 | 81 / 24 → 1,076 / 1,007 | 0 / 0 → 881 / 876 | 1,124 / 1,061 → 1,114 / 1,009 | 129 / 33 → 1,070 / 1,027 |
| Right-party contacts | 578 → 4,154 | 566 → 4,225 | 532 → 4,134 | 222 → 3,734 | 3,773 → 4,529 | 1,807 → 4,199 |
| PTP borrowers | 223 → 1,344 | 224 → 1,392 | 219 → 1,347 | 80 → 1,201 | 1,467 → 1,489 | 584 → 1,346 |
| Never dialed | 7,156 → 2 | 7,141 → 2 | 7,200 → 4 | 7,600 → 1 | 2,618 → 4 | 4,440 → 0 |
| Duplicates / after PTP / over cap | 98 / 214 / 130 → 0 / 0 / 0 | 70 / 216 / 8 → 0 | 272 / 203 / 98 → 0 | 22 / 43 / 0 → 0 | 3,979 / 1,334 / 1,133 → 0 | 424 / 293 / 386 → 0 |
| Out-of-window (latest dial) | 0 (13:54) → 0 (18:59) | 0 (14:14) → 0 (18:58) | 7 (19:12) → 0 (18:58) | 0 (10:55) → 0 (18:58) | 1,123 (20:00) → 0 (18:58) | 34 (19:58) → 0 (18:58) |
| Stuck / wasted attempts | 40 / 205 → 0 / 0 | 40 / 184 → 0 / 0 | 40 / 193 → 0 / 0 | 40 / 185 → 0 / 0 | 39 / 1,540 → 0 / 0 | 117 / 2,525 → 0 / 0 |
| Vendor 429s | 594 → 12 | 551 → 12 | 600 → 14 | 419 → 9 | 2,367 → 14 | 15,578 → 3 |
| PII log lines | 4,738 → 0 | 4,699 → 0 | 4,504 → 0 | 1,813 → 0 | 29,441 → 0 | 26,598 → 0 |
| Peak channels / starts per 65 s | n/a → 40 / 30 | n/a → 40 / 30 | n/a → 40 / 30 | n/a → 40 / 30 | n/a → 40 / 30 | n/a → 40 / 30 |

Notes on the table:
- **Hang 0:** the original placed *more* raw dials because roughly 6,400 of them were violations (duplicates, calls
  after PTP, after-hours calls; the categories overlap). Final right-party contacts are +20 %.
- **Hang 0.05:** throughput is about 10 % lower than default because each hang holds a channel for 600 s.
- **Remaining 429s:** 3–14 a day. They are an artefact of time compression in the simulator (event-loop lag of a
  few milliseconds equals simulated seconds), and every one is refunded and backed off.
- **Contributions:** improvements combine CP1 (throughput), CP2 (correctness) and CP3 (429s, attempts, PII); the
  intermediate tables in `bench/checkpoints/` show each step.

## 9. Infrastructure (detail: infra/README.md)

| Change | Problem it addresses |
|---|---|
| ap-south-1 (validated variable); one CMK with rotation for RDS, SQS, logs, secrets and SNS | Data residency, encryption |
| RDS private, Multi-AZ, TLS forced, 14-day backups, deletion protection; SG-to-SG access only | VAPT reached RDS |
| RDS-managed master secret and Secrets Manager for the vendor key; `.env` removed; `.env.example` added | Secrets in code and state. **Rotation of the leaked values is still required.** |
| Separate execution and task roles, scoped to resources (queue, own-cluster task protection, one DB user) | `Action:* Resource:*` |
| Private subnets, no public IPs; egress only 443 and 5432 to the DB | Exposure |
| SQS visibility 960 s, retention 1 h, long polling, KMS, DLQ after 5 receives | Mid-call redelivery |
| `python -m pacer.health`, `stopTimeout` 120 with a 100 s drain, task protection, image pinned by digest, circuit breaker | Green health checks, cut calls |
| CPU autoscaling removed; `desired_count = 1`; deploys with no overlap (min 0 / max 100) | Six uncoordinated dialers |
| 30-day log retention, KMS, PII-free logs | Logs cost, DPDP |

`terraform validate` passes, Checkov is down from 31 to 5 failures (documented exceptions), the Dockerfile passes
47/0, and there was no `plan` or `apply`.

**Deploys.** After 19:15 IST the task is idle and unprotected. An in-window deploy waits until the task goes idle.
An independent review found my first procedure relied on ECS Exec, which is incompatible with a read-only root
filesystem; it was fixed (AI_LOG).

## 10. Alarms (all would page within about 10 minutes; Terraform in `infra/main.tf`)

| Alarm | Source and threshold | 24-Nov detection | Response |
|---|---|---|---|
| vendor-429-storm | `event=vendor_rejected` ≥ 10 in 5 min | 08:00 burst of 40 starts against 30/min → about 08:05 | Check task count and trunk configuration; pause if attempts are being burned |
| uncertain-outcomes | worker error, unknown outcome, quarantine, held channel, protection failure, `unhandled error`; ≥ 1 in 5 min | First leaked slot within minutes of 08:00 | Reconcile against vendor records before any redial |
| dispatch-stall | `event=dispatch_stall` (in window, work waiting, free channels, no call for 300 s); ≥ 1 in 5 min | Dialing stops → 5–10 min | Vendor status, database, errors |
| not-running | Container Insights RunningTaskCount < 1 for 3 min (missing data = breaching) | Crash loops, failed deploys | Stopped-task reason; roll back |
| dial-dlq | DLQ depth ≥ 1 | Poison or repeatedly failing messages | Inspect and redrive |

Not built: compliance metrics driven by vendor call records (calls outside the window, redials within 10 min, calls
after PTP, attempts with no call).

## 11. Scaling, backed by numbers

Final code, `--hang-rate 0`, over the 11-hour window:
- 20 channels → 6,138 dials/day (≈ 560/h).
- 40 channels → 12,497 (≈ 1,140/h).
- 120 workers → 12,584, the same as 40, because the trunk stays at 40.

By Little's law, 40 channels ÷ 1,140/h means each call holds a channel about 127 s, and 20 ÷ 560 gives the same
≈ 129 s. Throughput is therefore linear in channels and **channel-bound**. The start limit (30 per 65 s ≈ 1,660/h) would
bind only above about 58 channels. The original code at 120 reached about 1,750/h only by breaking every rule (48k 429s
with hang 0).

**Decision:** no autoscaling. One dialer saturates the trunk; capacity comes from buying channels and start rate, not
from pods.

**Ops' 2× request:** about 2,280/h needs at least 80 channels *and* a start rate of at least 38/min, which is more than
one trunk's 30/min. So 2× requires a second trunk or vendor, not concurrency. Another +10 % is available by cutting
hung-call hold time (with a vendor setup timeout or hang-up API).

## 12. AWS monthly cost (ap-south-1, USD, on-demand, 730 h/month)

**Verified unit prices** come from the official AWS Price List files
`https://pricing.us-east-1.amazonaws.com/offers/v1.0/aws/<service>/current/ap-south-1/index.json`, published
2026-11-25 and read 2026-11-28:

| Service | Price |
|---|---|
| Fargate | $0.04256 per vCPU-h; $0.004655 per GB-h |
| Interface VPC endpoint | $0.013 per hour per AZ; $0.01 per GB |
| CloudWatch Logs | $0.67 per GB ingested; $0.03 per GB-month stored |
| CloudWatch alarms | $0.10 per alarm-month |
| CloudWatch custom metrics | $0.30 per metric-month |
| SQS | $0.40 per million requests (first 1M free) |
| Secrets Manager | $0.40 per secret-month; $0.05 per 10k calls |
| KMS | $1 per key-month; $0.03 per 10k requests (first 20k free) |

**Not verified** (the RDS price file is over 10 MB and the NAT Gateway price sits in the EC2 file): RDS and NAT are
shown as **illustrative ranges**, to be confirmed in the AWS Pricing Calculator.

| Component | A. One lender (≈ 12k dials/day, 1 task) | B. 50 lenders, 5 lakh dials/day |
|---|---|---|
| Fargate | 1 task × 0.5 vCPU × 1 GB: 730 × (0.5 × 0.04256 + 1 × 0.004655) = **$18.9** | 12 tasks × 1 vCPU × 2 GB (≈ 8 dialers for ≈ 40 trunks + standby + scheduler/reconciler; assumption): 12 × 730 × 0.05187 = **$454** |
| PostgreSQL | db.t4g.medium Multi-AZ + 50 GB gp3, **illustrative $105–125** | db.r6g.large Multi-AZ or Aurora + 500 GB, **illustrative $480–600** (sized by load test, not linear in dials) |
| NAT gateway | 1–2 NATs, **illustrative $35–90**; data < 5 GB | 3 NATs (one per AZ), **illustrative $100–140**; data ≈ tens of GB |
| CloudWatch | Logs measured at ≈ 3.9 MB/day → 0.12 GB/mo × $0.67 = $0.08; 5 alarms $0.50; 3 metrics $0.90; Container Insights and RDS monitoring a few $ → **≈ $5–8** | Logs ≈ 165 MB/day → 5 GB × $0.67 = $3.3; ~155 alarms $15.5; ~150 metrics $45; Insights → **≈ $90–110** |
| SQS | ≈ 1.6M requests/mo → (1.6 − 1) × $0.40 = **$0.24** | ≈ 77M → **≈ $30** |
| Secrets Manager + KMS | 2 secrets $0.80 + 1 key $1 → **≈ $2** | ~10 secrets $4 + 50 per-lender keys $50 + requests → **≈ $60** |
| VPC endpoints | not used (NAT cheaper at this volume; $9.49 per endpoint per AZ-month) | optional, for a private path: 9 endpoints × 3 AZ × $9.49 = $256 |
| **Total** | **≈ $165–245 / month** | **≈ $1,200–1,400 / month** (+ DR replica in ap-south-2, illustrative +$400–600) |

**Telephony and LLM are not included and will dominate.** At target load: 5 lakh dials/day × about 2.1 min of channel
time ≈ 1M channel-minutes/day (≈ 30M/month) of trunk and voice-agent usage, plus ≈ 1,500 concurrent AI conversations.
These are priced per vendor contract.

**Method:** quantity × verified unit price; unverified items shown as ranges; costs that don't scale with dials (NAT,
DB base) are not scaled linearly.

## 13. Way forward

**What breaks at 50 lenders, in priority order:**
1. **Telephony capacity.** About 760 starts/min needs at least 26 trunks at 30/min, and about 1,500–1,600 concurrent
   channels.
2. **Per-process state.** Claims and budgets on SQLite in one process; no Postgres or SQS adapters.
3. **No tenant model or fairness.** `fetch_due` ignores the lender.
4. **Hard-coded compliance** with lifetime attempt counts.
5. **No reconciliation** of quarantined borrowers or unknown channel leases.
6. **Voice-agent concurrency** of about 1,500 sessions. This is where LLM latency genuinely matters.

```mermaid
flowchart LR
  subgraph IN["ap-south-1 (3 AZ)"]
    SCH["Schedulers (any N)\nper-lender fair queues"] -->|ids| SQS[[SQS + DLQ]]
    SQS --> DIAL["Dialer tasks\nclaim → budget → gates → dial"]
    DIAL --> PG[("Aurora PostgreSQL Multi-AZ\nborrowers · call_attempts (daily)\nclaims+fencing · trunk leases · start log\ncompliance policies · RLS per lender")]
    SCH --> PG
    DIAL --> V1["Vendor A trunks"] & V2["Vendor B trunks"]
    V1 & V2 -->|CDR webhooks| ING["CDR ingest + reconciler"] --> PG
    ING --> S3[("S3 Object Lock audit")]
    CTRL["Control: drain flags, kill switch per lender"] --> PG
  end
  PG -. "Aurora Global DB" .-> DR[("ap-south-2 Hyderabad\nwarm standby")]
```

**Target design:**
- **Claims and budgets in Postgres.** The same conditional claim; trunk leases under
  `pg_advisory_xact_lock(trunk)` with the database clock; heartbeats for each task.
- **SQS adapter.** Receive → claim → delete, with visibility extension and a DLQ.
- **Multiple vendors.** A trunk registry (channels, starts/min, cost, region) and a router that picks a trunk with free
  capacity.
- **Fairness between lenders.** Weighted round-robin across lenders per trunk, by contracted share, with per-lender
  quotas and a kill switch.
- **Tenant isolation.** `lender_id` in every key, Row-Level Security, per-lender KMS keys for exports, and a separate
  database for lenders that require it.
- **Daily attempts.** Count attempts per IST date from the attempt history; keep all history.
- **Reconciliation.** Ingest vendor call records continuously, resolve quarantined borrowers and `unknown` leases
  automatically, and page on any mismatch.
- **Compliance as data.** Policies per lender and regulator: windows, holidays, DND and consent, attempt caps, cool-off
  periods. Evaluated at claim and at dial, and every decision is audited.
- **Deploy drain.** A drain flag in Postgres, which tasks poll.
- **Resilience.** Multi-AZ throughout; DR in Hyderabad (Aurora Global Database, pilot-light ECS). RPO and RTO to be
  agreed with the business.

**PTP lifecycle (human-suggested business improvement; not implemented).** Today a PTP closes the borrower. That
matches the assessment's harness, which counts any call after a PTP as a violation, so this behaviour was kept. In a
real collections system a promise should become a tracked state:
- record the agreed payment date and amount;
- suspend calling until that date (plus grace);
- verify payment against the lender's ledger;
- close fully paid accounts, and update the balance for partial payments;
- re-enter overdue unpaid promises into policy-compliant follow-up;
- report PTP fulfilment rate per lender, agent version and segment.

**Next 2 weeks:**
- Postgres store, claim and budget adapters, plus a multi-process test on Postgres.
- SQS adapter.
- Daily attempts.
- Call-record ingest and reconciler.
- Postgres drain flag.
- Compliance metrics driven by call records.
- Credential rotation and migration plus deletion of the US data.
- Image build and scan in CI.

**Next quarter:**
- Multi-vendor router and trunk registry.
- Lender fairness and tenant model with RLS.
- Compliance policy service.
- PTP lifecycle.
- Webhook-owned call state (pacer restarts never touch live calls).
- Hyderabad DR with game days.
- Load test at 760 starts/min against a vendor stub.

## 14. Assumptions and open questions

**Assumptions (to confirm):**
- **19:00 rule:** it governs call *initiation* in `[08:00, 19:00)` IST. Calls may end after 19:00; the 60 s guard
  stops new calls at 18:59. Lender compliance to confirm.
- **What counts as an attempt:** a hung or failed (503) call counts; a 429 does not.
- **Residency:** India-only storage is required (lender contract / RBI expectations; DPO to confirm).
- **Vendor hang-ups:** a timed-out INVITE never connected, so retrying after backoff is safe. Production must also send
  a vendor hang-up.
- **Sizing and prices:** instance sizes and the RDS and NAT prices are assumptions.

**Not implemented or not verified:**
- Postgres and SQS production adapters, an automated production drain control, and vendor call-record reconciliation
  are **not implemented**.
- Multi-pod correctness is argued from SQL semantics, not executed. Production therefore runs one dialer.
- Not verified against AWS: task protection during deploys, StopTask versus protection, Fargate `/tmp` volume
  permissions, and IAM and KMS policies.
- The Docker image was not built.
- The simulator compresses time; absolute numbers are host-dependent (calibrated runner), and the mock vendor doesn't
  enforce channels.

**Open questions for the business:**
- Is the attempt cap per day, per week or per campaign?
- Holiday and DND rules per lender?
- Retention period for call audit data?
- RPO and RTO targets?
- What happens to calls in progress at 19:00?
- Contracted trunk capacity per lender?
