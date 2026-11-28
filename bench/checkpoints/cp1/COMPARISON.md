# Checkpoint 1 — intermediate simulator comparison (NOT the final before/after table)

Before = original code (`788968a`), `bench/before/calibrated_py314/`. After = worker-lifecycle fix only.
Same calibrated harness (Python 3.14.6, `timeBeginPeriod(1)`, IST shim), 8,000 borrowers. One run per cell.
`worker_unhandled_errors` = `unhandled error` lines in the run's pacer.log (logs kept outside the repo).
Baseline values for that row were counted from the Phase 1 logs: **40 / 40 / 40** (one per leaked slot).

| metric | default_s7 before | default_s7 after | default_s11 before | default_s11 after | hang005_s11 before | hang005_s11 after |
|---|---|---|---|---|---|---|
| dials_placed | 2050 | 12680 | 2094 | 12844 | 717 | 11505 |
| vendor_429s | 559 | 1124 | 551 | 903 | 419 | 538 |
| reached_rpc | 544 | 3261 | 566 | 3228 | 222 | 2726 |
| ptp_borrowers | 216 | 1286 | 224 | 1290 | 80 | 1142 |
| never_dialed | 7200 | 3460 | 7141 | 3507 | 7600 | 4344 |
| stuck_in_progress | 39 | 40 | 40 | 40 | 40 | 39 |
| dup_dials_within_10min | 65 | 3338 | 70 | 3515 | 22 | 2420 |
| dials_after_ptp | 210 | 1437 | 216 | 1503 | 43 | 1538 |
| borrowers_over_attempt_cap | 204 | 1530 | 8 | 1591 | 0 | 2006 |
| out_of_window_dials | 0 | 1030 | 0 | 1122 | 0 | 1005 |
| latest_dial | 13:40 | 20:00 | 14:14 | 20:04 | 10:55 | 20:01 |
| attempts_burned_without_dial | 179 | 881 | 184 | 662 | 185 | 434 |
| log_lines_with_phone_numbers | 4619 | 26187 | 4699 | 26286 | 1813 | 22962 |
| worker_unhandled_errors | 40 | 0 | 40 | 0 | 40 | 0 |

default_s7 before dials/hour 08..19: 918 / 474 / 313 / 212 / 108 / 25 / 0 / 0 / 0 / 0 / 0 / 0

default_s7 after dials/hour 08..19: 1148 / 1027 / 1056 / 1075 / 1033 / 1039 / 1033 / 1045 / 1084 / 1099 / 1011 / 1017

default_s11 before dials/hour 08..19: 982 / 521 / 230 / 200 / 107 / 37 / 17 / 0 / 0 / 0 / 0 / 0

default_s11 after dials/hour 08..19: 1135 / 1054 / 1093 / 1004 / 1073 / 1078 / 1025 / 1108 / 1083 / 1059 / 1010 / 1044

hang005_s11 before dials/hour 08..19: 587 / 99 / 31 / 0 / 0 / 0 / 0 / 0 / 0 / 0 / 0 / 0

hang005_s11 after dials/hour 08..19: 1031 / 936 / 965 / 949 / 970 / 949 / 949 / 942 / 971 / 954 / 884 / 974

Timed-out (hung) calls handled and recovered after the fix: **257 / 265 / 547** (from `call timed out` log lines) —
6–14× the 40-slot capacity, with no loss of throughput.

## Reading
- **Slot leak fixed:** throughput is flat across the whole day (≈1,000–1,150 dials/h default; ≈880–1,030/h at 5 % hangs)
  instead of decaying to 0 by ~14:00 (default) or ~11:00 (5 % hangs). Dials placed ×6.2 / ×6.1 / ×16; PTP borrowers ×6.0 / ×5.8 / ×14.
- **Worker exceptions:** 40 → 0 in every scenario.
- **`stuck_in_progress` is still 39–40 — not an improvement on this metric, and not a leak.** These are calls in flight when
  the simulator cancels all tasks at 20:00 (the pacer still dials until 20:00 because of the open compliance bug). Evidence: the
  original code with `--hang-rate 0` (no hangs, so no leak possible) also ends with 39–40 `in_progress`; and after the fix
  hundreds of timeouts were absorbed with flat throughput. Expected to reach ≈0 once dialing stops at 19:00 (compliance
  checkpoint; calls then end by ~19:10) and with a drain on shutdown (shutdown checkpoint).
- **Masked bugs now visible, as predicted in Phase 1:** out-of-window dials 0 → 1,005–1,122 (latest 20:00–20:04), duplicates
  within 10 min → 2,420–3,515, dials after PTP → 1,437–1,538, over-cap borrowers → 1,530–2,006, attempts burned → 434–881
  (more dials ⇒ more 429s ⇒ more burned attempts), PII log lines ×5. These are scheduled for the claiming, compliance,
  rate-limit/attempt and logging checkpoints; nothing here was tuned or hidden.
