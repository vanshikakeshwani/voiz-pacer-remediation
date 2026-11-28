# AI_LOG

## Summary

### How the work was done
This was a **human-coordinated multi-model workflow**, not an automated agent integration. The participant drove every
step:
- **ChatGPT Plus** was used outside this repository for ideation, checkpoint planning, prompt generation, independent
  criticism and technical review.
- **Claude Code** was then prompted, one checkpoint at a time, to analyse the repository, implement, test, benchmark
  and remediate infrastructure.
- Results went back to the participant for review and approval before the next checkpoint. Neither model called the
  other.

### Tools
| Tool | Model / version | Used for |
|---|---|---|
| Claude Code (desktop app, Code tab) | Claude Opus 5.5 (`claude-opus-5-5`) | Repository analysis, implementation, regression tests, simulator experiments, infrastructure remediation, documentation |
| ChatGPT Plus | as provided by the participant's subscription (version not recorded in this log) | Ideation, checkpoint planning, writing the checkpoint prompts, independent criticism and review (e.g. the ECS Exec finding, Entry 7) |
| Claude Code subagents (web-fetch) | same session | Reading the AWS ECS Exec documentation and AWS Price List files |
| Checkov 3.4.11, Terraform 1.17.2 (local) | — | Static scanning, `fmt`, `init -backend=false`, `validate` (inputs to judgement) |
| Python 3.12.10 + pytest 9.2.0, Python 3.14.6 | — | Tests (3.12), simulator (3.14 with the calibrated runner) |

### Human contributions (to be confirmed by the participant)
This log records only what is visible in the Claude Code session. Two human contributions are visible here:
- the approval gates between checkpoints;
- the **PTP lifecycle business improvement** (REPORT.md §13), which came from human review. It is a design proposal,
  not something an AI got wrong, and it is not implemented.

Placeholders for the participant to complete (not filled in by the AI):
- *External mentoring:* `<who, when, and what guidance was given — to be completed by the participant>`
- *Own contributions and understanding:* `<decisions the participant made or changed, and parts re-derived or
  reviewed by hand — to be completed by the participant>`

### The most important prompts (abridged; full summaries in each entry)
1. **Phase 1:** *"Act as a senior platform engineer… investigation and solution ideation ONLY… treat incident
   statements as hypotheses… do not present process-local synchronization as a complete distributed solution… do not
   invent evidence."* (Entry 1)
2. **CP2:** *"Make borrower eligibility and compliance enforceable correctness invariants, regardless of stale queue
   entries or multiple scheduler replicas… Revisit CP1's unexpected-exception retry behaviour. Delaying a retry does
   not itself establish that an uncertain previous call has ended."* (Entry 3)
3. **CP3:** *"Respect the telephony vendor's shared 40-channel capacity and 30-starts-per-rolling-minute limit…
   Prevent rejected calls from consuming borrower attempts… Do not claim SQLite or coroutine tests alone prove AWS
   multi-pod correctness."* (Entry 4)
4. **CP4:** *"RUNNING → DRAINING → STOPPED… Fargate stopTimeout is capped at 120 seconds, while calls can last 600
   seconds… Avoid restarting healthy workers merely because the calling window is closed."* (Entry 5)
5. **CP5 closure:** *"An independent ChatGPT review identified a potential inconsistency: … ECS Exec … read-only root
   filesystem. Verify this finding… Prefer preserving read-only filesystem hardening."* (Entry 7)

### Where the AI was wrong or incomplete, and how it was caught
| # | Mistake | How it was caught | Fix |
|---|---|---|---|
| 1 | **Misleading 429 reproduction.** The first repro reported "3 CDRs, 0 × 429" for a saturated trunk, which suggested the 429 path was fine. | The output contradicted the scenario's own setup. | The injected starts had aged out of the vendor window, because of host timer granularity. Corrected repro: 0 CDRs, 3 × 429, attempts = 3 (Entry 1). |
| 2 | **Unexamined host timing.** The first baseline ran on the default Windows timer, which distorts the simulator about 900× per DB round-trip. | Measured directly after mistake 1. | Added the calibrated runner. Both batches are kept and labelled. |
| 3 | **Misread "stuck" borrowers at simulation end.** Phase 1 predicted `stuck_in_progress ≈ 0` after the slot-leak fix, but it stayed at 40. | The after-fix run, compared with the existing `--hang-rate 0` baseline (also 39–40). | They were calls in flight when the simulator stops at 20:00, not a leak. The metric only became meaningful after the 19:00 gate (CP2: 0). |
| 4 | **Unsafe retry of uncertain outcomes.** CP1 retried "unknown outcome" calls after the normal backoff. | The reviewer's CP2 prompt: a delay does not prove the first call ended. | Changed to quarantine; never auto-redial (Entry 3). |
| 5 | **Thundering herd** in the first trunk budget: every channel release woke all waiters. | The concurrency-120 stress run dialed less than the default run. | FIFO single wake-up. Repeated runs then showed that one apparent throughput drop was noise (Entry 4). |
| 6 | **Transaction bug**: rollback on "no row matched" on a shared connection, and `BEGIN` inside an open transaction. | Caught by existing CP2 tests. | Commit on no-match; SAVEPOINT nesting (Entry 4). |
| 7 | **ECS Exec vs read-only root filesystem.** My CP5 deploy procedure relied on ECS Exec, which AWS documents as unsupported with `readonlyRootFilesystem`. I had partly added it to satisfy a Checkov rule. | **Found by the independent ChatGPT review.** I verified it against the AWS ECS Exec documentation. | Removed ECS Exec, kept the read-only filesystem, and rewrote the deploy procedure (Entry 7). |
| 8 | Smaller slips: an over-specified test, test-fixture timing, shell quoting, and a Dockerfile `--require-hashes` fallback that silently disabled hash checking. | Listed in their entries. | Fixed in place. |

---

## Entry 1 — Phase 1: investigation and solution ideation (no code changes)

**Date:** 2026-11-28
**Prompt (summary of the actual prompt):** "Act as a senior platform engineer / distributed-systems architect / incident investigator. Phase 1 = deep investigation and ideation only, no fixes. Read the brief, INCIDENT.md, README.md; explain the system; investigate every symptom independently (cause, file:line, evidence, repro, interactions, severity, confidence, verification); treat incident statements as hypotheses (incl. LLM latency and 'raise concurrency'); find unreported/masked issues; compare 2–3 solutions for claiming, rate limiting, worker lifecycle, attempt accounting, compliance, shutdown; separate sim-verifiable from multi-pod requirements; infra remediation; test & benchmark plan; future architecture; checkpoint plan; self-critique; AI_LOG entry; executive summary. Never modify telephony.py / report.py; don't invent evidence; preserve the baseline."

**What the AI actually did**
1. Read the brief PDF, INCIDENT.md, README.md and every file in `pacer/`, `sim/`, `tests/`, `infra/`, `Dockerfile`, `.env`, `conftest.py`, `.pytest_cache`.
2. Ran the existing tests (6 pass) and the simulator on the **unmodified** code, writing logs/JSON to a scratch directory outside the repo.
3. Wrote throw-away reproduction scripts (outside the repo) that drive the original `Dispatcher`/`Scheduler`/`Store` with the original `MockTelephony` and compare vendor CDRs with DB state.
4. Ran checkov offline on Terraform and the Dockerfile.
5. Produced `PHASE1_INVESTIGATION.md` (this repo) with findings, options, plan and self-critique.

**Environment issues found by the AI (and how they were handled)**
- Host Python lacks `tzdata`, so `ZoneInfo("Asia/Kolkata")` raises. Handled with an out-of-repo shim mapping Asia/Kolkata → fixed UTC+05:30 (IST has no DST). Not a repo change.
- Windows timer granularity (~15.6 ms) makes each 0.02 sim-second DB round trip cost ~12–19 sim-seconds at speed 1200. Measured, then used `timeBeginPeriod(1)` in the harness to get ~1–1.6 sim-s (Linux-like). The first (low-res) baseline batch was kept and labelled; the calibrated batch is used for numbers. Before/after must use the same harness.
- pytest is not installed for Python 3.14; tests were run with the host's Python 3.12 (which has pytest). No packages were installed.

**Key recommendations (need human review before implementation)**
- Atomic conditional claim at dial time + scheduler claim-on-enqueue lease (DB as source of truth).
- Dial-time compliance gate (IST, `[08:00, cutoff)`, guard margin); out-of-window items released without burning an attempt.
- `try/except/finally` worker lifecycle; handle `TimeoutError`; release slot exactly once.
- Attempts incremented in the claim, compensated on 429; 429s never re-queued immediately.
- Process-local `TrunkBudget` for the simulator **only**; Postgres-backed leases for production; until then run one dialing task and disable CPU autoscaling.
- SIGTERM drain + ECS task scale-in protection + no CPU autoscaling; lease reaper with CDR reconciliation.
- Infra: private RDS, rotate leaked secrets, Secrets Manager, ap-south-1 + ap-south-2 DR, least-privilege split roles, SQS visibility/DLQ, log retention, real health check, alarms.

**Flagged for human verification / independent second opinion**
- ECS task scale-in protection behaviour during *service deployments* and its IAM permission (`ecs:UpdateTaskProtection`) — verify in AWS docs or LocalStack.
- Fargate `stopTimeout` maximum (120 s) — verify.
- Legal reading of data residency (DPDP Act 2023 vs lender contract / RBI expectations) — DPO / lender compliance.
- Whether the 19:00 rule governs call initiation or conversation end — lender compliance.
- Whether 503-failed and hung INVITEs count as "attempts" — lender.
- Hypothesis that the 429 hot loop caused the high CPU that triggered scale-out — no production profile available.
- Hypothesis that production pacer logs never reached CloudWatch (code logs to a file) — confirm deployed `LOG_PATH` and log-group contents.
- Mean call hold-time model (113–123 s) is derived from `telephony.py` distributions, not measured from production CDRs.

**Limitations of this phase**
- No multi-process / multi-pod experiment: `--replicas` only adds scheduler coroutines in one process; cross-pod claims of correctness are argued from SQL semantics, not measured.
- The mock vendor does not enforce the 40-channel licence, so `--concurrency > 40` results overstate what is achievable.
- No `terraform validate` (needs provider download — not approved).

**Transparency note:** the supplied zip contains `__pycache__` bytecode for `pacer/dispatcher.py`, `main.py`, `scheduler.py`, `store.py` whose recorded source sizes do not match the shipped sources, plus bytecode for a `tests/test_dispatcher.py` that is not in the repo; `.pytest_cache/v/cache/nodeids` lists that file's test names in plain text. The AI noticed this while listing files and checked only the bytecode *headers* (source size field). It did not decompile or read the bytecode contents. The investigation's findings were derived from the shipped source and simulator runs.

**Where the AI was wrong or incomplete (genuine, from this phase)**
1. *Wrong reproduction result.* The AI's first 429 reproduction (S5) pre-filled the vendor's rolling window with 30 starts stamped "now", then reported "3 CDRs, 0 × 429" — i.e. it appeared to show the 429 path was fine. Caught because the output contradicted the scenario's own setup (a saturated trunk cannot place calls). Cause: the sim clock advanced >60 sim-seconds before the dial (host timer granularity), so the injected starts aged out of the window. Fixed by stamping the injected starts in the future; the corrected run shows 0 CDRs, 3 × 429, attempts = 3.
2. *Unexamined measurement environment.* The AI ran the first baseline batch before checking simulator timing on this host; the low-res numbers were materially different (e.g. default seed 7: 1,578 vs ≈ 2,050 dials; out-of-window with hang 0: 892 vs 1,123). Caught when the S5 anomaly prompted a direct measurement of `asyncio.sleep` granularity. Both batches are kept and labelled; only the calibrated one is used.
3. *Tooling slip.* The first calibrated batch used `/usr/bin/time`, which doesn't exist in Git Bash; every run failed immediately. Caught by reading the run output before using it; re-run without it.

---

## Entry 2 — Checkpoint 1: baseline preservation and worker lifecycle reliability

**Date:** 2026-11-28 · **Model:** Claude Opus 5.5 (`claude-opus-5-5`) in Claude Code (desktop)
**Prompt (summary):** "Begin Checkpoint 1 (35 min). Preserve baseline evidence (git baseline commit, .gitignore, bench/before, harness, environment, protected-file hashes). Write deterministic regression tests for the worker lifecycle (hang → TimeoutError, slot recovery, borrower/attempt state, unexpected exceptions, cancellation, repeated timeouts, double release), run them on the original first, then fix `dispatcher.py`/`slots.py` with guaranteed cleanup, explicit TimeoutError handling, distinction between confirmed rejection and uncertain outcome; re-run tests and a focused sim comparison (default s7, s11, hang 0.05); update AI_LOG; commit. Do not start claiming/compliance/rate-limit/infra checkpoints."

**Commits:** `788968a` original baseline · `47a4cd7` Phase 1 evidence + harness · `8a52ad5` failing regression tests · (this checkpoint's fix commit — see `git log`)

**Files changed**
- `pacer/slots.py` — `asyncio.Semaphore`-backed pool (cancellation-safe acquire), `release()` raises on over-release, `held()` async context manager releases exactly once.
- `pacer/dispatcher.py` — `handle()` split into begin-attempt / dial / record; slot held via `SlotPool.held()`; `_dial()` classifies every outcome (`rate_limited`, `failed`, `timeout`, `error`, vendor outcome) and lets only cancellation escape; pre-dial failure puts the borrower back to `pending` (vendor never contacted).
- `pacer/retry.py` — `timeout` and `error` added to `RETRYABLE` (normal 30/60 min backoff).
- `tests/test_worker_lifecycle.py` — 13 test functions / 17 cases.
- `.gitignore`, `.gitattributes`, `bench/` (baseline results, harness, README with environment & hashes).

**Decisions and trade-offs**
- *Context manager over hand-placed `release()` calls:* one release site, covers return/exception/cancel; double release now raises instead of silently inflating capacity.
- *Hung call = attempt (`timeout`):* the vendor CDR exists ("hung"), so counting it is the compliance-safe reading. **Assumption, confirm with lender.**
- *Unexpected exception during dial = `error`, counted, normal backoff, not re-queued:* the request may have reached the vendor; an immediate redial risks a duplicate call. Production needs CDR reconciliation to resolve it.
- *Exception before dial:* vendor not contacted → borrower back to `pending` (+30 min). `attempts` may already be incremented → over-count (safe direction); exact accounting deferred to the attempt-accounting checkpoint.
- *Cancellation:* slot released; the attempt row is left open and the borrower `in_progress` because the call outcome is unknown and DB writes during cancellation are unreliable. Recovery belongs to the lease/reaper (claiming checkpoint) and drain (shutdown checkpoint).
- *Slot released before bookkeeping* (as in the original) so the channel is not held across DB round-trips.
- *Kept unchanged on purpose:* 429 path (still burns an attempt and re-queues), PII log lines, scheduler, compliance — separate checkpoints.

**Simulated vs real telephony:** `asyncio.wait_for` cancels the vendor coroutine. In `MockTelephony` that cancels `clock.sleep(3600)`, so the simulated "call" ends and its CDR stays `hung`. A real carrier leg is **not** torn down by cancelling an HTTP wait; production needs the vendor's hang-up API and CDR reconciliation (unresolved, documented).

**Commands**
```
git init -b main; git add <original files> .gitignore; git commit            # 788968a
python bench/tools/run.py pytest -q -p no:cacheprovider -rA --tb=line         # before fix (Py 3.12.10, pytest 9.2.0)
python bench/tools/run.py pytest -q -p no:cacheprovider                       # after fix, ×5
PY=<py3.14> bash bench/run_matrix.sh bench/checkpoints/cp1 cp1                 # calibrated harness
sha256sum pacer/telephony.py sim/report.py; git diff --quiet 788968a -- pacer/telephony.py sim/report.py
```

**Regression tests — before fix (original code + new tests):** 23 collected → **13 failed, 10 passed.**
The 6 original tests passed; 4 new cases passed on the original because they guard paths that were already correct
(`every_outcome_path_returns_the_slot[no_answer|503|429]`, `cancelled_acquire_does_not_consume_a_slot`) — they are
regression guards for the new implementation, not demonstrations of the bug. Failing (all 13 expected):
hung call escapes `handle`; slot not recovered after timeout; borrower left `in_progress`; attempt `outcome=None`;
unmodified vendor with `hang_rate=1` (CDR `hung`, DB unfinished); 5 successive timeouts → "only 2/6 dials, free slots 0/2";
outcome paths `hang` and `boom` leak the slot; unexpected exception not classified; pre-dial failure strands borrower;
single worker stalls after an exception ("1/2 dials"); cancelled worker keeps its slot; double release over-frees.
Full list: `bench/checkpoints/cp1/tests_before_fix.txt`.

**Regression tests — after fix:** **23 passed** (6 original + 17 new), 5 consecutive runs, ~0.9 s each.

**Simulator (calibrated harness, same as Phase 1)** — `bench/checkpoints/cp1/COMPARISON.md`:

| | default s7 | default s11 | hang 0.05 s11 |
|---|---|---|---|
| dials placed | 2,050 → 12,680 | 2,094 → 12,844 | 717 → 11,505 |
| dials/h at 13:00 | 25 → 1,039 | 37 → 1,078 | 0 → 949 |
| PTP borrowers | 216 → 1,286 | 224 → 1,290 | 80 → 1,142 |
| worker unhandled errors | 40 → 0 | 40 → 0 | 40 → 0 |
| timeouts recovered | — → 257 | — → 265 | — → 547 |
| stuck_in_progress | 39 → 40 | 40 → 40 | 40 → 39 |
| dup within 10 min | 65 → 3,338 | 70 → 3,515 | 22 → 2,420 |
| dials after PTP | 210 → 1,437 | 216 → 1,503 | 43 → 1,538 |
| out-of-window dials | 0 → 1,030 | 0 → 1,122 | 0 → 1,005 |
| attempts burned w/o dial | 179 → 881 | 184 → 662 | 185 → 434 |

`stuck_in_progress` ≈ 40 after the fix are calls in flight when the simulator cancels everything at 20:00 (the original
with `--hang-rate 0` shows the same 39–40); it is not slot leakage. Violation counts rose because the pacer now runs all
day — the masked bugs predicted in Phase 1.

**AI mistakes / incomplete recommendations found in this checkpoint (genuine)**
1. Phase 1 (§3.1 S3, "Verify") said that after the leak fix `stuck_in_progress ≈ 0 at 20:00`. That was incomplete: it
   ignored calls in flight at the simulator's 20:00 cancellation, which the Phase 1 `--hang-rate 0` baseline already
   showed (39–40). Caught when the after-fix run still showed 40; resolved by comparing against that baseline rather than
   assuming a leak. The metric becomes a meaningful check only after the compliance and shutdown checkpoints.
2. Shell slips: a `sed` path-stripping expression broke on Windows backslashes (twice); the command was simplified. No
   effect on results.

**Remaining limitations**
- Process-local fix: `SlotPool` is still per process. It does **not** make channel capacity correct across ECS tasks.
- Cancelling `wait_for` ends the *simulated* call only; a real carrier leg needs a vendor hang-up + CDR reconciliation.
- A cancelled or crashed worker leaves the attempt open and the borrower `in_progress` (outcome unknown); recovery needs
  the claim lease/reaper and shutdown drain.
- DB failure *after* the dial (in `_record`) still leaves the borrower `in_progress` (same recovery path).
- Pre-dial failures may over-count `attempts` (safe direction).
- Unchanged by design (later checkpoints): duplicates/no atomic claim, compliance window, 429 burning attempts and hot
  re-queue, PII in logs, shutdown, infrastructure.

---

## Entry 3 — Checkpoint 2: atomic claiming, duplicate prevention and compliance

**Date:** 2026-11-28 · **Model:** Claude Opus 5.5 (`claude-opus-5-5`) in Claude Code (desktop)
**Prompt (summary):** "Checkpoint 2 (consolidated numbering): make eligibility and compliance enforceable invariants
regardless of stale queue entries or multiple schedulers. Tests first (concurrent/sequential duplicates, stale after PTP or
ineligibility, retry time, cap, scheduler replicas, IST boundaries 07:59/08:00/18:59/19:00/19:01, tz-aware inputs, queued
before but dispatched after 19:00, waiting for capacity across the cutoff, cancellation after claim), run on CP1 first.
Implement a DB conditional atomic claim with attempt reservation, ownership/fencing, lease expiry without blind redial,
revisit CP1's unknown-outcome retry; strict IST [08:00, 19:00) with scheduler + final dispatch gates, revalidation after
waiting, API-latency margin, deferral without attempt use. Verify on 5 scenarios; no trunk budget (CP3), no infra."

**Files changed**
- `pacer/store.py` — new columns `claim_owner`, `claim_token` (fencing), `claim_until` (lease), `enqueued_until`; methods
  `claim` (one conditional `UPDATE … WHERE status='pending' AND next_attempt_at<=now AND attempts<cap RETURNING *`, which
  also does `attempts+1`, `claim_token+1`, sets the lease), `complete_claim` / `release_claim` (refunds the attempt) /
  `quarantine` (all conditioned on `id AND claim_token AND status='in_progress'`), `quarantine_expired_claims`,
  `reserve_due` (scheduler enqueue lease); timestamps normalised to IST (`_ts`). Legacy unfenced writes kept, unused.
- `pacer/dispatcher.py` — pre-check → slot → re-check → claim → audit row → final gate → dial → record under the token.
- `pacer/compliance.py` — `within_calling_window` = `[start, end)` in IST with minutes, rejects naive datetimes;
  `can_start_call` (window minus `dial_guard_s`); `next_window_start`.
- `pacer/scheduler.py` — reaps expired claims into quarantine, `can_start_call` gate, `reserve_due` instead of `fetch_due`.
- `pacer/config.py` — `enqueue_lease_s=1200`, `claim_lease_margin_s=300`, `dial_guard_s=60`.
- `pacer/retry.py` — `error` removed from `RETRYABLE` (now quarantined).
- Tests: `tests/test_claiming_compliance.py` (20 functions / 29 cases), `tests/pacer_testkit.py` (shared doubles).
  `tests/test_worker_lifecycle.py`: one CP1 assertion changed on purpose (see below).

**Decisions and alternatives**
- *Claim at dispatch (chosen) vs process lock (rejected: one process only) vs leader-elected scheduler (rejected alone:
  doesn't stop stale/redelivered items) vs SQS FIFO dedup (5-min window only).* The DB row decides; queue items are hints.
- *Attempt reserved in the same statement as the claim* — no window where a claimed borrower has an unreserved attempt.
  The `call_attempts` audit row is written right after; if that fails the claim is released and the attempt refunded.
- *Fencing token* rather than owner string alone: a worker whose claim was reaped and later re-issued cannot write.
- *Lease expiry → quarantine, not retry*: an expired claim means the worker died mid-call; the vendor may have connected.
- *Unknown outcome (`error`) → quarantine.* **Changed CP1 behaviour**: CP1 retried after the normal backoff. A delay does
  not prove the earlier call ended or never connected, so CP2 parks it for reconciliation. The CP1 test assertion was
  updated from `status == 'pending'` to `status == 'quarantined'` (stricter, not weaker); this is the only change to an
  existing test.
- *`timeout` still retries after backoff*: vendor docs say these INVITEs never received a final carrier response
  (never connected). Assumption; production must also send a vendor hang-up/CANCEL.
- *Enqueue lease (scheduler dedup)*: efficiency only; lost messages recover after `enqueue_lease_s`.
- *Compliance assumption*: the rule governs call **initiation** in `[08:00, 19:00)` IST; calls started before 19:00 may
  end after it. **Lender compliance to confirm.** `dial_guard_s = 60`: the vendor stamps the start after its API
  round-trip (0.15 s nominal; up to ~19 sim-s measured on this host's default timer) plus clock skew; 60 s costs 1 minute
  of a 660-minute day (0.15 %). Deferral: a call blocked by compliance consumes no attempt; the borrower stays/returns to
  `pending` and nothing (scheduler or dispatcher) will start it before 08:00.
- *Test change during implementation*: my new test `test_worker_waiting_for_capacity_across_cutoff_does_not_dial`
  first asserted that `next_attempt_at` is rewritten to the next morning. The implementation instead leaves the borrower
  pending (safe, because every dial path is gated). I replaced that storage-level assertion with a stronger behavioural
  one (no dial at 07:59 next day, dial allowed at 08:00). Recorded here because it changed a test I wrote.

**Regression tests — before fix (CP1 code + new tests):** 52 collected → **24 failed, 28 passed.** The 23 prior tests
passed; 5 new cases passed because those window instants were already correct (07:59, 08:00, 18:59 IST and UTC 02:29 /
13:29). The 24 failures included: two vendor calls for concurrent/sequential duplicates; redial after PTP and after
ineligibility; dial before retry time and at the cap; `[1,1,1,2,2,2,…]` from 3 scheduler replicas; `AttributeError` for the
missing claim/quarantine APIs; 19:00/19:01/19:20/19:41 treated as in-window; UTC 02:30Z/13:30Z misjudged; naive datetime
accepted; dial after 19:00 for an item queued at 18:59 and for a worker that waited for capacity; no API-latency guard.
Full list: `bench/checkpoints/cp2/tests_before_fix.txt`.

**Regression tests — after fix:** **52 passed** (6 original + 17 CP1 + 29 CP2), 4 consecutive runs.

**Simulator (calibrated harness)** — `bench/checkpoints/cp2/COMPARISON.md`. cp1 → cp2:

| | default s7 | default s11 | replicas 3 s7* | hang 0.05 s11 | hang 0 s7* |
|---|---|---|---|---|---|
| dials placed | 12,680 → 12,399 | 12,844 → 12,299 | 1,972 → 12,274 | 11,505 → 10,993 | 13,553 → 13,472 |
| dup within 10 min | 3,338 → **0** | 3,515 → **0** | 272 → **0** | 2,420 → **0** | 3,979 → **0** |
| dials after PTP | 1,437 → **0** | 1,503 → **0** | 203 → **0** | 1,538 → **0** | 1,334 → **0** |
| over attempt cap | 1,530 → **0** | 1,591 → **0** | 98 → **0** | 2,006 → **0** | 1,133 → **0** |
| out-of-window | 1,030 → **0** | 1,122 → **0** | 7 → **0** | 1,005 → **0** | 1,123 → **0** |
| latest dial | 20:00 → 18:58 | 20:04 → 18:58 | 19:12 → 18:59 | 20:01 → 18:58 | 20:00 → 18:58 |
| stuck in_progress | 40 → **0** | 40 → **0** | 40 → **0** | 39 → **0** | 39 → **0** |
| reached RPC | 3,261 → 4,406 | 3,228 → 4,390 | 532 → 4,402 | 2,726 → 3,869 | 3,773 → 4,781 |
| PTP borrowers | 1,286 → 1,398 | 1,290 → 1,454 | 219 → 1,431 | 1,142 → 1,206 | 1,467 → 1,630 |
| worker exceptions | 0 → 0 | 0 → 0 | 40 → 0 | 0 → 0 | n/a → 0 |
\* no CP1 run for this scenario; left value is the original code.

**Concise RCA evidence for REPORT.md**
- Duplicates / post-PTP / over-cap: no claim; dispatcher only rejected `in_progress`. Fixed by one conditional UPDATE that
  is the only way to start a call. Proof: 0 in all scenarios; ~2,000 stale items per day rejected by the claim (logged).
- After-hours calls: `hour <= 19` predicate + no dispatch-time check. Fixed by `[08:00, 19:00)` IST + guard + three gates.
  Proof: 0 out-of-window, latest 18:58–18:59, including `--hang-rate 0`.

**AI mistakes / incomplete work found in this checkpoint (genuine)**
1. CP1's recommendation to retry unknown-outcome calls after a backoff was unsafe (a delay does not show the first call
   ended); the reviewer's prompt flagged it, and CP2 changed it to quarantine.
2. I over-specified one new test (storage detail instead of behaviour); replaced before the fix commit as described above.

**Remaining limitations**
- **Not a multi-pod proof.** The simulator has one process and SQLite. The claim relies on single-statement row
  atomicity, which Postgres also provides, but cross-pod behaviour was not executed. Channel and rate limits are still
  process-local (CP3).
- Quarantined borrowers need a reconciliation job against vendor CDRs (not built); until then they are never redialed.
- Claim leases are not renewed; safe only because `dial_timeout_s` bounds a call (lease = timeout + 5 min). Long-running
  calls in production need lease heartbeats.
- `timeout` retries rely on the vendor docs' "no final response" semantics; production needs an explicit hang-up/CANCEL.
- `attempts` is still lifetime, not per day; 429s still consume attempts and are re-queued immediately (CP3).
- Compliance initiation-only interpretation and the 60 s guard need lender sign-off; holidays/DND/consent not modelled.

---

## Entry 4 — Checkpoint 3: shared trunk budget, rate limiting, attempt integrity, PII-free logging

**Date:** 2026-11-28 · **Model:** Claude Opus 5.5 (`claude-opus-5-5`) in Claude Code (desktop)
**Prompt (summary):** "Consolidated CP3 (35 min): respect the shared 40-channel / 30-starts-per-rolling-minute trunk;
429s must not consume attempts or cause retry storms; remove PII from logs; keep CP1/CP2 invariants. Tests first
(capacity competition, two budget instances on one DB, window boundaries, bursts, recovery after exception/cancel, 429
with no attempt, repeated 429s, exactly-once fenced compensation, cancel while waiting for rate, rate wait across 19:00,
no names/phones/amounts in logs incl. exceptions), run on CP2 first. DB-backed TrunkBudget with transactional
operations and a PostgreSQL design; transactional, idempotent refunds; bounded jittered backoff; structured stdout
logging. Verify on default s7/s11, replicas 3, hang 0.05, concurrency 120 (stress, not licence)."

**Files changed**
- `pacer/budget.py` (new) — `TrunkBudget`: tables `trunk_channel_leases` (active / unknown / released) and
  `trunk_starts`; every check-and-take is one short `BEGIN IMMEDIATE` transaction (SAVEPOINT if the shared connection is
  already in one); channel waiters are FIFO with exactly one wake-up per release plus a 15 s fallback poll for releases
  by other processes; rate waits sleep until the oldest start leaves the window; inclusive 65 s window (60 s + 5 s
  latency-jitter margin); `unknown` leases are never auto-reclaimed (`reconcile_release` after CDR check).
- `pacer/store.py` — `claim()` now creates the `call_attempts` row in the same transaction as the claim and attempt
  reservation (closes the crash gap); `complete_claim` / `release_claim(_now)` / `quarantine` update the borrower and
  its attempt row together, fenced by the claim token, idempotent; `reject_streak` column for 429 backoff;
  `NOT_PLACED` outcomes documented.
- `pacer/dispatcher.py` — order: gate → local slot → gate → trunk channel → claim → trunk start token → final gate →
  dial. 429: refund + `60·2^streak` s capped at 900 s × U(0.5, 1) jitter, no re-queue. Cancel while waiting for a start
  token: claim released with refund. Cancel mid-dial or unknown outcome: channel held as `unknown`. All log lines are
  `event=… borrower=<id> attempt_id=<id>`; no name/phone/amount; exceptions logged by type, not message.
- `pacer/logging_utils.py` — `get_logger()` adds a redaction filter at the source; `setup_logging(path, stdout)` adds it
  to handlers too; redacts Indian-mobile-like digit runs in messages and formatted tracebacks.
- `pacer/scheduler.py` — `event=` logs via `get_logger`. `pacer/main.py` — logs to stdout (awslogs), file only if
  `LOG_PATH` is set. `pacer/config.py` — `trunk_channels`, `trunk_starts_limit`, `trunk_rate_window_s`, `trunk_id`,
  `reject_backoff_base_s`, `reject_backoff_max_s`; `max_concurrency` is now documented as the local in-flight limit.
- Tests: `tests/test_trunk_attempts_logging.py` (14). `tests/pacer_testkit.py`: `real_sleep` clock option, PII-bearing
  fixtures, `boom_pii` vendor step. `tests/test_worker_lifecycle.py`: the pre-dial-failure test now injects the failure
  into the claim's history INSERT (that INSERT moved into the claim transaction) and additionally asserts the attempt is
  rolled back — same intent, stricter.

**Rate-limiter alternatives considered**
| Option | Multi-pod | Notes |
|---|---|---|
| Process-local sliding window / token bucket | No (each pod gets the full 30) | What CP1/CP2 effectively had (nothing). Rejected. |
| Static split (30/N, 40/N per pod) | Only for fixed N | Breaks on autoscaling and deploy overlap (2N tasks). |
| **DB-backed leases + start log (chosen)** | Yes, via DB serialisation | No new infrastructure; 30 starts/min and 40 leases are trivial DB load. |
| Redis/ElastiCache token bucket | Yes | Better at hundreds of starts/s across many trunks; new critical dependency. |
| Single elected dialer per trunk | Yes | Simplest to reason about; failover must rebuild in-flight count (from these same lease rows). |

**PostgreSQL deployment requirements** (not executed here): same tables; `pg_advisory_xact_lock(hashtext(trunk_id))`
around count-and-insert (or 40 slot rows with `FOR UPDATE SKIP LOCKED`); `started_at = clock_timestamp()` from the DB to
remove pod clock skew; lease `holder` = ECS task ARN + heartbeat; a reaper moves leases of dead tasks to `unknown`, and
only CDR reconciliation releases them; index `(trunk_id, state)` and `(trunk_id, started_at)`; prune starts > 1 day.

**Attempt accounting decisions**
- Placed calls (vendor outcome, 503, timeout) count; NOT placed (429, compliance deferral, cancel before dial, failed
  claim transaction) do not. Invariant tested: `borrowers.attempts == count(call_attempts with a counted outcome)`.
- Daily vs lifetime: **not changed.** `attempts` is still a lifetime counter. The simulator covers one day, and
  `sim/report.py` compares `borrowers.attempts` with the day's CDR count, so a per-day reset would not change any
  harness metric but would change schema semantics without a multi-day test. Production plan: add `attempt_date`
  (IST) to `call_attempts`, derive "attempts today" from counted rows for today (or a `(borrower_id, ist_date)` counter
  row updated in the claim transaction), keep history rows forever (audit), backfill from existing rows; confirm with the
  lender whether the cap is per day, per week, or per campaign.

**Regression tests — before fix (CP2 code + new tests):** 66 collected → **13 failed, 53 passed.** The one new test that
passed (`test_attempt_refund_is_exactly_once_and_fenced`) is a guard: CP2's `release_claim` was already fenced. Failures:
no budget module / config fields; dispatcher has no shared channel limit; claim and history row not one transaction
("DID NOT RAISE"); 429 consumed an attempt (`assert 1 == 0`) and re-queued; attempt counter ≠ counted history (`(3, …)`);
synthetic phone found in logs; `setup_logging` had no stdout option. Full list (synthetic phone masked):
`bench/checkpoints/cp3/tests_before_fix.txt`.

**Regression tests — after fix:** **66 passed** (6 original + 17 CP1 + 29 CP2 + 14 CP3), 4 consecutive runs.

**Simulator** — `bench/checkpoints/cp3/COMPARISON.md` (cp2 → cp3 final; conc 120 vs original):

| | default s7 | default s11 | replicas 3 s7 | hang 0.05 s11 | conc 120 s7 |
|---|---|---|---|---|---|
| dials placed | 12,399 → 11,910 | 12,299 → 10,983 (repeats 11,941 / 11,848) | 12,274 → 11,027 | 10,993 → 10,369 | 5,570 → 11,190 |
| vendor 429s | 735 → 21 | 919 → 41 | 889 → 60 | 315 → 40 | 15,578 → 30 |
| attempts burned w/o dial | 720 → **0** | 890 → **0** | 815 → **0** | 315 → **0** | 2,525 → **0** |
| PII log lines | 25,291 → **0** | 25,261 → **0** | 25,174 → **0** | 21,725 → **0** | 26,598 → **0** |
| reached RPC | 4,406 → 4,313 | 4,390 → 3,964 (repeats 4,303 / 4,311) | 4,402 → 3,970 | 3,869 → 3,641 | 1,807 → 4,056 |
| PTP borrowers | 1,398 → 1,389 | 1,454 → 1,281 (repeats 1,435 / 1,426) | 1,431 → 1,326 | 1,206 → 1,139 | 584 → 1,262 |
| dup / after-PTP / over-cap / OOW / stuck | 0 → 0 | 0 → 0 | 0 → 0 | 0 → 0 | → 0 |
| max channels / max starts per 65 s | — → 40 / 30 | — → 40 / 30 | — → 40 / 30 | — → 40 / 30 | — → 40 / 30 |

Throughput: CP3 is 0–5 % below CP2 on the repeated scenario (s11: 12,299 vs 11,848–11,941) and within the documented
noise elsewhere; this is the cost of enforcing a limit CP2 did not enforce (CP2 sent starts until the vendor said 429;
those 429s then burned attempts). At concurrency 120 the pacer now behaves like the 40-channel trunk it has, instead of
collapsing into 15,578 rejections.

**AI mistakes / incomplete work found in this checkpoint (genuine)**
1. *Thundering herd in my first TrunkBudget.* Channel release woke every waiting worker. Found because the concurrency-120
   stress run placed fewer dials (10,238) than the default run (12,246). Changed to FIFO single wake-up; concurrency 120
   rose to 11,190. Both batches are kept.
2. *Over-reading one run.* After the change, default s11 dropped to 10,983 and I initially considered it a regression.
   Two repeats gave 11,941 / 11,848, so it was run-to-run noise; single-run cells must not be over-interpreted.
3. *Transaction handling bug in my first store change.* `claim()` rolled back when no row matched, which on a shared
   connection would also roll back unrelated uncommitted work, and `BEGIN IMMEDIATE` failed inside an open transaction.
   Caught by two CP2 tests; fixed (commit on no-match; SAVEPOINT when already in a transaction).
4. *Over-eager pruning.* Start records older than 10 windows were deleted inside the take-start transaction; the burst
   test (manual clock) showed records disappearing. Now kept for one day (also useful for audit).
5. *5 s rate margin is not enough in this compressed-time harness* (gate-to-vendor delay up to ~36 sim-s observed), so
   21–60 429s/day remain; all handled safely. I did not widen the margin to chase the seed-specific count.

**Remaining limitations**
- **Not an AWS multi-pod proof.** Two `TrunkBudget` instances on one SQLite file were tested; Postgres locking was not.
- Our start timestamps come from each process's clock; production must use the DB clock.
- `unknown` channel leases need a CDR reconciler (only a manual `reconcile_release` exists); a crashed pod's leases
  stay `active` until a heartbeat reaper exists (not built).
- `--replicas` still means scheduler coroutines in one process.
- Lifetime (not daily) attempt counter — documented plan above.
- Stale queue items rejected by the claim (2,659–4,330/day) come from the 20-min enqueue lease expiring while items sit in
  a 450–680-item backlog; harmless (claim rejects them) but wasteful — tune lease/backlog later.
- Redaction catches phone-like digit runs only; names/amounts are protected by not logging them.
- PII already shipped to CloudWatch in us-east-1 before this fix still needs deletion (infra checkpoint).

---

## Entry 5 — Checkpoint 4: graceful shutdown, task lifecycle, meaningful health checks

**Date:** 2026-11-28 · **Model:** Claude Opus 5.5 (`claude-opus-5-5`) in Claude Code (desktop)
**Prompt (summary):** "Consolidated CP4 (25 min, minimal and testable): RUNNING → DRAINING → STOPPED on SIGTERM; stop
intake, let active calls finish, persist outcomes, keep uncertain claims/leases protected, never auto-redial unknown
outcomes, exit on idle or deadline; env-gated ECS task-protection client with mocked tests and correct reference
counting; a health-check command separating liveness, readiness, draining, progress, stalls and expected inactivity,
with a degraded signal for unreconciled channel leases. Tests first; one default sim run for regressions; no Terraform."

**Files changed**
- `pacer/lifecycle.py` (new) — `Lifecycle` (state, idempotent `request_shutdown`, heartbeats, active-call count,
  atomic status-file writes); `TaskProtection` (ECS agent `PUT $ECS_AGENT_URI/task-protection/v1/state`, 15-minute
  expiry, re-asserted after 5 minutes, reference-counted hold/release under a lock, no-op without `ECS_AGENT_URI`,
  errors logged and exposed but never fatal); `install_signal_handlers` (loop handlers on POSIX, `signal.signal`
  fallback on Windows); `run_until_shutdown` (drain within `drain_deadline_s`; at the deadline cancel workers and
  quarantine the claims this owner still holds).
- `pacer/health.py` (new) — `python -m pacer.health`: exit 1 only when the status file or event loop is stale, the
  service has stopped, the scheduler has not ticked for 3 ticks + 60 s, or workers have not progressed for longer than
  any legitimate wait + call (965 s). Draining, idle (window closed / no work) and degraded (stall with work and free
  channels for 15 min; unreconciled `unknown` channel leases) all exit 0 and are reported for alarms.
- `pacer/dispatcher.py` — `lifecycle` hook; every gate checks "not draining" as well as the window; protection is
  acquired before the vendor is contacted and the gate is re-checked afterwards; a drain refusal after a claim gives the
  attempt back (`shutdown_before_dial`); worker heartbeats; a worker that receives an item after drain began puts it back.
- `pacer/budget.py` — `wake_all()` so channel waiters re-check their gates immediately on drain.
- `pacer/store.py` — `quarantine_owned_now(owner, reason)`; `shutdown_before_dial` added to `NOT_PLACED`.
- `pacer/scheduler.py` — `run(stop, lifecycle=None)` records a heartbeat and wakes immediately on drain.
- `pacer/main.py` — builds `Lifecycle` + `TaskProtection.from_env()`, installs signal handlers, runs
  `run_until_shutdown`; `workers` now follows `MAX_CONCURRENCY` (was fixed at 40); `TRUNK_CHANNELS`,
  `DRAIN_DEADLINE_S` (default 100 s, below Fargate's 120 s cap), `PACER_HEALTH_FILE`, `HOSTNAME` as claim owner.
- Tests: `tests/test_shutdown_health.py` (13 functions / 22 cases); `tests/pacer_testkit.py` adds a `slow` vendor step.

**Decisions and trade-offs**
- *Why SIGTERM handling alone cannot finish a 10-minute call:* Fargate kills the task at most 120 s after SIGTERM.
  Draining covers calls that end within the deadline; longer ones are cancelled and quarantined.
- *Task protection* makes ECS skip busy tasks for scale-in and for replacement during deployments, so routine stops
  wait until the task is idle. For deployments, old tasks must first stop taking work (a drain signal); otherwise a
  constantly busy task holds the deployment until protection expires. The drain trigger is documented, not automated
  (intended mechanism: a DB or SSM drain flag polled by the monitor loop). Protection does not help with OOM kills,
  host/AZ failure, Spot interruption, manual StopTask or expiry. The task role needs `ecs:UpdateTaskProtection` (CP5).
- *Uncertain calls:* at the drain deadline, calls still running are cancelled, their claims are quarantined at once
  (`interrupted_by_shutdown`) and their channels stay `unknown`. On SIGKILL nothing runs: the claim lease expires and
  the scheduler's reaper on a surviving task quarantines it. Neither path redials.
- *Health:* a restart cannot fix a vendor outage and kills live calls, so stalls are "degraded" (alarm), not exit 1.
  The check reads a status file the service writes atomically every 5 s: no HTTP server, no dependencies.
- *Protection toggles* on every busy → idle transition; at campaign load the task is rarely idle, so this is cheap.
  A debounce is a possible refinement.

**Commands**
```
python bench/tools/run.py pytest -q -p no:cacheprovider -rA --tb=line     # before (22 failed / 66 passed) and after (88 passed, ×5)
PY=<py3.14> bash bench/run_matrix.sh bench/checkpoints/cp4 cp4             # default s7, s11
<py3.14> <scratch>/smoke_main.py <repo>                                    # serve() + health CLI + in-process SIGINT
```

**Regression tests — before:** 88 collected → **22 failed, 66 passed** (all 22 new cases: no lifecycle, protection or
health component existed; originally no SIGTERM handler and `healthCheck = exit 0`). `bench/checkpoints/cp4/tests_before_fix.txt`.
**After:** **88 passed** (6 original + 17 CP1 + 29 CP2 + 14 CP3 + 22 CP4), 5 consecutive runs (~8 s each).

**Simulator (regression only):** default s7 12,050 dials / s11 12,157; 429s 30 / 30 (refunded); attempts burned 0;
PII lines 0; dup / after-PTP / over-cap / out-of-window / stuck all 0; max 40 channels / 30 starts.
`bench/checkpoints/cp4/COMPARISON.md`. Entry-point smoke test: health `idle` (exit 0) while running, SIGINT →
DRAINING → STOPPED in ~3 s, then health `unhealthy` (exit 1).

**AI mistakes found in this checkpoint (genuine)**
1. Two of my new tests initially failed because the test vendor's "slow" call (0.2 s real) exceeded the default dial
   timeout at test speed (0.06 s), so the call timed out instead of completing. Fixed the fixture (longer timeout);
   assertions unchanged.
2. A combined shell command for docs + commit failed to parse (quoting) before running anything; redone with file tools.

**Remaining risks / not implemented**
- No automated deploy-time drain trigger (procedure only); no CDR reconciler for quarantined claims and `unknown`
  leases; no heartbeat reaper for leases of dead tasks; the Linux `add_signal_handler` path was not executed here;
  ECS task-protection behaviour was not validated against AWS (no account) — only the request shape is tested.
- The task definition still needs the health-check command, `stopTimeout = 120` and the IAM permission (CP5).
- Health status is a local file: if it cannot be written, the check reports unhealthy (by design).

---

## Entry 6 — Checkpoint 5: AWS infrastructure, security and deployment remediation

**Date:** 2026-11-28 · **Model:** Claude Opus 5.5 (`claude-opus-5-5`) in Claude Code (desktop)
**Prompt (summary):** "Consolidated CP5 (40 min), IaC only, no AWS: private Multi-AZ encrypted RDS in ap-south-1,
SG-to-SG paths, vendor egress; Secrets Manager, `.env.example`, split least-privilege roles incl. task protection;
SQS visibility/retention/long polling/KMS/DLQ with honest duplicate-delivery semantics; ECS health command, stopTimeout
120, drain deadline, immutable images, circuit breaker, no CPU scaling, conservative single-dialer constraint, protection
failure handling, deploy drain procedure; hardened Dockerfile + `.dockerignore`; 3–5 alarms on emitted metrics within
~10 min; fmt / validate / Checkov / Docker where possible; document evidence and cost assumptions; commit."

**Files changed**
- `infra/main.tf` — rewritten (see `infra/README.md` §1 for the before/after table).
- `infra/README.md` (new) — before/after, incident→infra matrix, deploy procedure, scaling, SQS contract, alarms,
  rotation and data-migration actions, validation results, cost assumptions.
- `Dockerfile` — `python:3.12.8-slim-bookworm`, runtime deps only, uid 10001, HEALTHCHECK, exec-form entrypoint,
  `/tmp` for status/drain files. `.dockerignore` (new) — allow-list: `pacer/` + `requirements-runtime.txt`.
- `requirements-runtime.txt` (new) — `tzdata==2025.2` (IANA data for `ZoneInfo("Asia/Kolkata")` independent of the OS
  image; this Windows host showed the failure mode in Phase 1). Not installed locally (no downloads in this session).
- `.env` removed (original FAKE values remain in baseline commit `788968a` as evidence); `.env.example` (placeholders);
  `.gitignore` now ignores `.env*` (except the example), `*.tfvars`, `*.tfplan`, `*.key`, `crash.log`.
- App hooks needed by the infrastructure: `pacer/lifecycle.py` — `TaskProtection(required=…)` (`REQUIRE_TASK_PROTECTION`):
  if protection is required and cannot be set, `hold()` reports it and the dispatcher starts no new call (claim given
  back as `protection_unavailable`, no attempt used, active calls untouched); `Lifecycle(drain_file=…)` drains when
  `PACER_DRAIN_FILE` appears (deploy trigger via ECS Exec); `check_stall()` logs `event=dispatch_stall` after
  `STALL_ALERT_S` (300 s) with work and free channels (alarm source, independent of the 15-min health threshold).
  `pacer/dispatcher.py`, `pacer/store.py` (`protection_unavailable` in `NOT_PLACED`), `pacer/health.py` (protection error →
  degraded), `pacer/main.py` (env wiring). Tests: `tests/test_ops_hooks.py` (5).

**Decisions**
- *Single active dialer (`desired_count = 1`) with no deploy overlap (`min 0 / max 100`).* The shared claim/budget logic
  only works across tasks on a shared Postgres; this repo has no Postgres/SQS adapters. A short dialing gap per deploy
  is preferred to two pacers on one trunk.
- *No autoscaling at all* rather than a different metric: throughput is trunk-bound (simulator: ~560/h at 20 channels,
  ~1,100–1,250/h at 40, ~1,750/h plateau at the start cap).
- *SQS 960 s visibility, 1 h retention, DLQ 5 receives*: the DB claim is authoritative; the queue is a hint.
- *Alarms on log metric filters* over `event=` lines the app emits (no new dependencies, no EMF assumptions).
- *VPC/NAT supplied as prerequisites*, not created here (scope); egress 443 to `0.0.0.0/0` because the vendor's API IP
  ranges are unknown — narrow when published.
- *Instance sizes* (`db.t4g.medium` Multi-AZ; 0.5 vCPU / 1 GB task) are judgement, not load-tested.

**Commands and results**
```
terraform -chdir=infra fmt -check -diff                       # Terraform v1.17.2: exit 0 (original: exit 3)
checkov -d infra --framework terraform --compact --quiet --skip-download -o cli   # 3.4.11: 140 passed / 5 failed (orig 22 / 31)
checkov -f Dockerfile --framework dockerfile --compact -o cli # 47 passed / 0 failed (orig 21 / 3)
python bench/tools/run.py pytest -q -p no:cacheprovider       # 93 passed
```
Not run: `terraform init/validate` (provider download not approved), `docker build`, hadolint (not installed).
Remaining Checkov findings are documented exceptions (KMS default key policy ×3, vendor-secret auto-rotation, 1-year
log retention) — no suppressions. Raw outputs: `bench/checkpoints/cp5/`.

**Tests:** 93 passed (88 previous + 5 new). The 5 hook tests were written after the hook code in this checkpoint, so
there is no recorded failing-before run for them (they would fail on CP4 because the parameters did not exist).

**AI mistakes found in this checkpoint (genuine)**
1. My first Dockerfile used a `pip install --require-hashes … || pip install …` fallback, which silently disables the
   hash check; replaced with a plain pinned install (hash pinning belongs in a generated lock file).
2. A scripted text replacement on the Dockerfile did not apply (escaped backslash mismatch) and printed the unchanged
   line; caught by grepping the result and fixed with an exact edit.

**Remaining risks / prerequisites before any deployment**
- `terraform validate` + a reviewed `plan` in a sandbox account; LocalStack or AWS docs check of task-protection
  semantics during deployments and of `aws:SourceAccount` / KMS key-policy conditions.
- Postgres store, Postgres-backed TrunkBudget (advisory lock, DB clock, heartbeats) and an SQS adapter
  (receive → claim → delete, visibility extension) — required before >1 task.
- Credential rotation and US data migration/deletion (`infra/README.md` §6).
- CDR reconciliation job and CDR-based compliance metrics; automated deploy drain in the pipeline.
- Docker image build/scan in CI (hadolint, Trivy), image digest pinning, ECR immutable tags.

---

## Entry 7 — Checkpoint 5 closure: Terraform validation and independent review

**Date:** 2026-11-28 · **Model:** Claude Opus 5.5 (`claude-opus-5-5`) in Claude Code (desktop); external reviewer: ChatGPT
(review run by the user, not by this session).
**Prompt (summary):** "Complete CP5 validation: `terraform init -backend=false`, `fmt -check`, `validate` (provider download
from the official registry explicitly approved; no plan/apply, no AWS). Verify an independent ChatGPT finding that the ECS
Exec drain procedure conflicts with the read-only root filesystem; keep the hardening, replace the mechanism without a new
subsystem; re-inspect writable paths, task-protection IAM, deployment percentages, secret injection, network assumptions,
alarm sources; optional Docker/hadolint; re-run tests/Checkov; document; commit."

**Commands and actual results**
```
terraform -chdir=infra init -backend=false        # v1.17.2: success, hashicorp/aws 5.100.0
terraform -chdir=infra validate                   # 1st run: BLOCKED - "An Application Control policy has blocked this file"
                                                  #   (Windows blocked the newly downloaded provider .exe; nothing evaluated)
terraform -chdir=infra providers lock -platform=linux_amd64 -platform=windows_amd64
terraform -chdir=infra validate                   # "Success! The configuration is valid." (x3; -json: 0 errors, 0 warnings)
terraform -chdir=infra fmt -check                 # exit 0
checkov -d infra --framework terraform ...        # 3.4.11: 139 passed / 5 failed (same documented exceptions)
checkov -f Dockerfile --framework dockerfile ...  # 47 passed / 0 failed
python bench/tools/run.py pytest -q -p no:cacheprovider   # 93 passed
```
No security setting was changed to get past the first blocked run; subsequent runs were simply allowed. Docker and hadolint
are not installed; the image was not built (left as a documented limitation). `.terraform.lock.hcl` is now committed
(removed from `.gitignore`); `.terraform/` (provider binaries) stays ignored.

**Independent review finding — verified and fixed (an AI mistake in my CP5 design)**
- *Finding (ChatGPT):* the deploy procedure used `aws ecs execute-command … touch /tmp/pacer-drain` while the task definition
  sets `readonlyRootFilesystem = true`.
- *Verification:* the AWS ECS developer guide's ECS Exec page says the SSM agent needs a writable container filesystem and a
  read-only root filesystem "isn't supported" (read via the web-fetch tool). My CP5 procedure therefore could not work. I had
  also added an ECS Exec logging configuration partly to satisfy Checkov `CKV_AWS_224` without checking the feature's own
  prerequisites — a case of a scanner rule steering the design.
- *Fix:* kept the read-only root filesystem; removed ECS Exec (`enable_execute_command = false`, `ssmmessages:*` statement,
  cluster exec configuration, `PACER_DRAIN_FILE` from the task definition and Dockerfile). The deploy procedure now relies on
  the calling window plus task protection: deploy after ~19:15 IST when the task is idle; an in-window deploy waits until the
  task goes idle; emergency replacement via StopTask drains 100 s and quarantines the rest. A Postgres-backed drain flag is
  recorded as a future prerequisite; the local `drain_file` hook stays (tested, not wired to production).
- *Other items re-inspected:* writable paths (SQLite is in-memory; only `/tmp` health file — writability of the Fargate
  bind-mount volume by uid 10001 must be verified), task-protection IAM ARN, `min 0 / max 100` with one task, secret
  injection (execution role + CMK decrypt, `<arn>:<json-key>::`), NAT prerequisite for AWS APIs and the vendor, alarm metric
  sources vs strings the app logs. No other material inconsistencies found. Also corrected an overstatement in
  `infra/README.md`: borrower state survives task replacement only once the Postgres store exists.

**Remaining limitations**
- No `plan`/`apply` and no AWS account: IAM policy evaluation, KMS key-policy conditions, task-protection behaviour during
  deployments, StopTask vs protection, circuit-breaker behaviour while a deploy waits, and `/tmp` volume permissions are
  unverified against AWS.
- No image build or container smoke test (no Docker/hadolint on this host).
- 5 Checkov findings remain as documented exceptions; `CKV_AWS_224` is now not applicable (no ECS Exec).
- Postgres/SQS adapters, production drain flag, CDR reconciliation, US data migration/deletion and credential rotation
  remain open.

---

## Entry 8 — Checkpoint 6: final verification, report, cost estimate, documentation

**Date:** 2026-11-28 · **Model:** Claude Opus 5.5 (`claude-opus-5-5`) in Claude Code (desktop)
**Prompt (summary):** "Final verification and documentation (40 min): full pytest; final calibrated matrix (default s7/s11
with repeats, replicas 3, hang 0.05, concurrency 120, concurrency 20 vs 40) against reused original baselines; REPORT.md
≤ 6 pages with RCA, claims, unreported issues, fixes, trade-offs, results, infrastructure, alarms, scaling, AWS cost
(official Mumbai prices where verifiable), future architecture incl. the human-suggested PTP lifecycle (not implemented);
finalise AI_LOG and README; integrity checks; commit. No new features."

**Commands**
```
python bench/tools/run.py pytest -q -p no:cacheprovider          # 93 passed
PY=<py3.14> bash bench/run_matrix.sh bench/final final            # 11 runs, 36-38 s each, 2026-11-28 ~13:59-14:06 IST
python bench/tools/consolidate.py > bench/final/SUMMARY.md        # original vs final
terraform -chdir=infra fmt -check ; terraform -chdir=infra validate
```
Pricing: web-fetch subagents read the official AWS Price List files for ap-south-1 (publication 2026-11-25); Fargate,
VPC endpoint and CloudWatch SKUs were then parsed locally from the saved JSON (exact values, not summaries). RDS (file
> 10 MB) and NAT Gateway (in the EC2 offer) could not be verified, so the report shows them as illustrative ranges.

**Results:** all 11 final runs have 0 duplicates, 0 calls after PTP, 0 over-cap, 0 out-of-window, 0 stuck, 0 wasted
attempts, 0 PII log lines, 0 worker errors, peak 40 channels / 30 starts; default s7 dials 2,092 → 11,664 (5.6×), right-party
contacts 578 → 4,154 (7.2×), PTP borrowers 223 → 1,344 (6.0×). `bench/final/SUMMARY.md`, REPORT.md §8.

**AI mistakes found in this checkpoint (genuine)**
1. My first draft of the scaling section computed hourly rates from the 13:00 / 18:00 hours (≈ 545 and ≈ 1,110/h) but
   described them as day averages; recomputed from the daily totals over the 11-hour window (≈ 560 and ≈ 1,140/h) and
   adjusted the Little's-law hold time (127–129 s) and the 2× requirement.
2. Price lookups through the fetch tool returned model summaries for parts of large files; I did not use summary values
   for the verified table and parsed the saved files instead.

**Limitations:** RDS and NAT prices unverified; REPORT length estimated from word count (~3,900 words incl. tables), not
from a rendered PDF; the participant's own contributions and any external mentoring are placeholders in the Summary for
the participant to complete.
