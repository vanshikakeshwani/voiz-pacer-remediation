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
