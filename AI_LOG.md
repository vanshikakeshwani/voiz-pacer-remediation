# AI_LOG

## Tools
| Tool | Model / version | Used for |
|---|---|---|
| Claude Code (desktop app, Code tab) | Claude Opus 5.5 (`claude-opus-5-5`) | Phase 1 investigation & ideation (this entry) |
| checkov (local, offline) | as installed | Static scan of `infra/main.tf` and `Dockerfile` (input to judgement) |
| terraform (local) | as installed | `terraform fmt -check` only (no `init`/`validate`: would download the provider) |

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
