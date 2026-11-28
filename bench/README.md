# Benchmarks

`bench/before/` = original code (commit `788968a`). Intermediate checkpoint results live in `bench/checkpoints/<cp>/`
and are **not** the final before/after table.

## Environment of the recorded runs
| Item | Value |
|---|---|
| OS | Windows 11 (10.0.26200) |
| Simulator Python | 3.14.6 (`time.monotonic` = QueryPerformanceCounter), SQLite 3.50.4 |
| Test Python | 3.12.10 + pytest 9.2.0 (3.14 install has no pytest; nothing was installed) |
| Timezone | Host has no IANA tz database / `tzdata` package. `bench/tools/ist_shim.py` maps `Asia/Kolkata` to fixed UTC+05:30 (IST has no DST since 1945, so behaviour is identical). Not needed on Linux/macOS or with `pip install tzdata`. |
| Timer | Default Windows timer (~15.6 ms) makes each 0.02 sim-s DB round-trip cost ~12–19 sim-s at speed 1200. `bench/tools/run_hires.py` calls `timeBeginPeriod(1)` → ~1.1–1.6 sim-s per round-trip (comparable to Linux epoll's 1 ms granularity). **All comparisons must use the same harness.** |
| Scale | 8,000 borrowers, speed 1200, 07:55–20:00 IST, ~37 s wall per run |

`before/calibrated_py314/` is the reference baseline. `before/lowres_py312/` (default timer, Python 3.12) is kept for
transparency only; its absolute numbers differ and are not used for comparison.

## Reproduce
```bash
# from repo root; PY must point to Python >= 3.11
PY=python bash bench/run_matrix.sh bench/before/calibrated_py314 baseline   # original code (git checkout 788968a)
PY=python bash bench/run_matrix.sh bench/checkpoints/cp1 cp1
python bench/tools/summarize.py bench/before/calibrated_py314                # markdown table
python bench/tools/run.py pytest -q -p no:cacheprovider                     # tests with the tz shim
python bench/tools/repro.py                                                 # deterministic bug reproductions
```
Seeds: 7, 11 (7 repeated once). Scenario flags: default; `--replicas 1|3`; `--hang-rate 0|0.05`; `--concurrency 20|120`
(with and without `--hang-rate 0`).

## Privacy
Only report JSON (aggregate counts) and printed reports are stored here. Raw `pacer.log` files contain borrower names,
phones and amounts in the original code and are written outside the repo and git-ignored.

## Protected-file integrity (sha256 of the supplied files, LF line endings)
```
c1727cf04ed8746a04bbacc8359a22791eb72854326efdc486184e6d66949f28  pacer/telephony.py
6edc52f845ca80e03ff6246b80c0fbb991e6f3a7b8dbe6037f0ebb6d55ed1342  sim/report.py
```
Check: `sha256sum pacer/telephony.py sim/report.py` and `git diff 788968a -- pacer/telephony.py sim/report.py` (must be empty).
