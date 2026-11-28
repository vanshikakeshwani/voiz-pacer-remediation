# VOIZ Campaign Pacer — incident INC-2411 remediation

The pacer decides **who gets called, when, and how fast** in an outbound collections campaign run by an AI voice
agent. On 24-Nov-2026 a production campaign called borrowers twice, called after 19:00, lost throughput and leaked
borrower data into logs. This repository contains the root-cause analysis, the code and infrastructure fixes, the tests
that prove them, and the benchmark evidence.

**Start here:** [REPORT.md](REPORT.md) (RCA, decisions, results, infrastructure, cost, way forward) ·
[AI_LOG.md](AI_LOG.md) (how AI tools were used, and where they were wrong) · [INCIDENT.md](INCIDENT.md) (the brief's thread).

> Not a deployed system. The Terraform was validated locally (`terraform validate`) but never planned or applied;
> nothing ran on AWS. Postgres and SQS production adapters, an automated production drain control and vendor CDR
> reconciliation are **not implemented** (see REPORT.md §14).

## Results at a glance

These are simulator results from the local calibrated harness, not production measurements. The throughput figures
are averages of two runs of the default scenario (seed 7, 8,000 synthetic borrowers). Full evidence for every scenario
and seed: [bench/final/SUMMARY.md](bench/final/SUMMARY.md).

| Metric (default scenario, seed 7, mean of 2 runs) | Original | Final | Improvement |
|---|---|---|---|
| Daily dials | 2,092 | 11,664 | 5.6× |
| Right-party contacts | 578 | 4,154 | 7.2× |
| Promise-to-pay borrowers | 223 | 1,344 | 6.0× |

- **Tests:** 93/93 passing.
- **Correctness:** 11/11 final simulator runs had zero measured correctness violations: duplicate dials within
  10 minutes, calls after a PTP, borrowers over the attempt cap, out-of-window dials, stuck borrowers, attempts burned
  without a dial, and log lines with phone numbers.
- **Trunk limits:** in the final experiments, the pacer's shared trunk budget never had more than the 40 licensed
  channels in use or 30 call starts in its rolling window (logged maxima: 40 and 30). The mock vendor still rejected
  0–14 starts per run-day, a timing artefact of the time-compressed simulator. Each rejection was refunded and backed
  off.
- **Terraform:** `fmt -check` and `validate` passed locally (no plan or apply).

## Architecture (after the fixes)

```
 scheduler(s) ──reserve_due (enqueue lease)──► queue (hint: borrower id only)
                                                   │
 worker ─► compliance gate ─► local slot ─► gate ─► TRUNK CHANNEL lease ─► gate ─► ATOMIC DB CLAIM
        (+ attempt reserved + call_attempts row, one transaction) ─► TRUNK START token (≤30 / 65 s)
        ─► final gate (IST [08:00,19:00) − 60 s guard, not draining) ─► task protection ─► vendor dial
        ─► record outcome under the claim's fencing token (429 → refund + backoff; unknown → quarantine)
 lifecycle: RUNNING → DRAINING (SIGTERM) → STOPPED · status file → `python -m pacer.health`
```

The trunk budget and claims live in the database so several processes can share them; in this repository the database
is an in-memory SQLite stand-in (one process). The proposed production configuration uses a single dialer until the
shared PostgreSQL and SQS adapters are implemented.

## Requirements

- Python **3.11+** (developed with 3.12 for tests and 3.14 for the simulator).
- `pytest` for tests (`requirements.txt`). The service itself uses only the standard library, plus `tzdata`
  (`requirements-runtime.txt`) where the OS has no IANA timezone database.
- Optional: Terraform ≥ 1.6, Checkov, Docker.

### Linux / macOS

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt -r requirements-runtime.txt
python -m pytest -q
python -m sim.run_campaign --seed 7
```

### Windows (PowerShell)

```powershell
py -3.12 -m venv .venv; .\.venv\Scripts\Activate.ps1
pip install -r requirements.txt -r requirements-runtime.txt
python -m pytest -q
python bench\tools\run_hires.py sim.run_campaign --seed 7
```

**Windows notes (important for reproducing numbers).**
- *Timezone:* without the `tzdata` package, `ZoneInfo("Asia/Kolkata")` raises on Windows. Install
  `requirements-runtime.txt`, or run through `bench/tools/run.py` / `run_hires.py`, which map Asia/Kolkata to a fixed
  UTC+05:30 zone (IST has no DST, so behaviour is identical). The recorded results used the shim.
- *Timer resolution:* the simulator compresses a day ~1,200×. With Windows' default ~15.6 ms timer each simulated DB
  round-trip (0.02 s) costs ~12–19 simulated seconds, which distorts throughput. `bench/tools/run_hires.py` requests a
  1 ms timer (`timeBeginPeriod(1)`), giving ~1–1.6 simulated seconds — comparable to Linux. **All recorded benchmarks use
  this calibrated runner; compare runs only within the same harness.**

## Tests

```bash
python -m pytest -q                                   # 93 tests (6 original + 87 added)
python bench/tools/run.py pytest -q -p no:cacheprovider   # same, with the IST shim (no tzdata needed)
```
Test files: `test_worker_lifecycle.py` (slot leak), `test_claiming_compliance.py` (duplicates, 19:00 window),
`test_trunk_attempts_logging.py` (trunk budget, 429 attempts, PII), `test_shutdown_health.py` (drain, task protection,
health), `test_ops_hooks.py` (deploy hooks). Regression tests for checkpoints 1–4 were committed before their
corresponding fixes. Five additional infrastructure hook tests were added during checkpoint 5, after the corresponding
implementation. The failing pre-fix results for checkpoints 1–4 are in `bench/checkpoints/cp*/tests_before_fix.txt`.

## Simulator and benchmarks

```bash
python -m sim.run_campaign --help                     # --seed --replicas --hang-rate --concurrency ...
PY=python bash bench/run_matrix.sh bench/final final  # the final matrix (11 runs, ~40 s each); logs go outside the repo
python bench/tools/compare_multi.py original=bench/before/calibrated_py314 final=bench/final -- default_s7 default_s11
```
Methodology: same machine and harness for before/after; seeds 7 and 11 with repeats; non-default scenarios
(`--replicas 3`, `--hang-rate 0.05`, `--hang-rate 0`, `--concurrency 20/120`). Run-to-run noise is about ±5–10 %, so
single-run throughput differences below that are not meaningful; correctness metrics must be exactly 0 in every run.
Only aggregate JSON/text reports are stored; raw `pacer.log` files (which contained PII before the fix) are kept out of
the repository. Environment details: [bench/README.md](bench/README.md).

## Infrastructure validation (no AWS account needed)

```bash
terraform -chdir=infra init -backend=false            # downloads the AWS provider
terraform -chdir=infra fmt -check
terraform -chdir=infra validate
checkov -d infra --framework terraform --compact --quiet
checkov -f Dockerfile --framework dockerfile --compact
python -m pacer.health --file /tmp/pacer-health.json  # the container health check
```
Never run `terraform apply` from this repository. Details and remaining findings: [infra/README.md](infra/README.md).

## Repository map

| Path | What it is |
|---|---|
| `pacer/` | The service. `dispatcher.py` (call lifecycle), `store.py` (claims, attempts), `budget.py` (shared trunk budget), `compliance.py` (IST window), `lifecycle.py` (drain, task protection, status), `health.py` (health check), `logging_utils.py` (PII-free logs) |
| `pacer/telephony.py`, `sim/report.py` | Vendor mock and measurement harness — **unchanged** (sha256 in `bench/README.md`) |
| `sim/run_campaign.py` | Simulator (unchanged) |
| `tests/` | Regression tests; `pacer_testkit.py` holds deterministic test doubles |
| `bench/before/` | Baseline results from the original code; `bench/checkpoints/cp1…cp5/` intermediate evidence; `bench/final/` final matrix |
| `bench/tools/` | Timezone shim, calibrated runner, summarisers, deterministic bug reproductions |
| `infra/` | Remediated Terraform + notes; `Dockerfile`, `.dockerignore`, `.env.example` |
| `PHASE1_INVESTIGATION.md` | Initial investigation and option analysis |

## Known limitations (summary; full list in REPORT.md §14)

- No Postgres / SQS adapters: claims and the trunk budget are proven on SQLite in one process; multi-pod behaviour is
  designed and argued, not executed. The proposed production configuration therefore uses a single dialer until the
  shared PostgreSQL and SQS adapters are implemented.
- No vendor CDR reconciliation; quarantined borrowers and `unknown` channel leases need manual reconciliation.
- No automated production drain control; the proposed deploy procedure relies on the calling window plus ECS task
  protection.
- Attempts are counted per lifetime, not per day.
- Docker image not built here (no Docker on the host); AWS behaviour (IAM, task protection, Fargate volumes) unverified.
