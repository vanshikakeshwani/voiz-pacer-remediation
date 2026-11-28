# Checkpoint 2 — intermediate simulator comparison (NOT the final before/after table)

original = `788968a` (`bench/before/calibrated_py314`), cp1 = `2a97a51`, cp2 = this checkpoint. Same calibrated harness
(Python 3.14.6, `timeBeginPeriod(1)`, IST shim), 8,000 borrowers, one run per cell. `-` = scenario not run at that checkpoint.
`worker_unhandled_errors` for the original runs was counted from Phase 1 logs: 40 in every scenario (one per leaked slot).
(The CP2 pytest suite was re-run once while the first simulator run was in progress; ~1 s of CPU, noted for completeness.)

## Correctness targets (cp2, all five scenarios)
| invariant | default s7 | default s11 | replicas 3 s7 | hang 0.05 s11 | hang 0 s7 |
|---|---|---|---|---|---|
| dup_dials_within_10min | 0 | 0 | 0 | 0 | 0 |
| dials_after_ptp | 0 | 0 | 0 | 0 | 0 |
| borrowers_over_attempt_cap | 0 | 0 | 0 | 0 | 0 |
| out_of_window_dials | 0 | 0 | 0 | 0 | 0 |
| latest_dial | 18:58 | 18:58 | 18:59 | 18:58 | 18:58 |
| stuck_in_progress | 0 | 0 | 0 | 0 | 0 |
| worker_unhandled_errors | 0 | 0 | 0 | 0 | 0 |

Dispatch-time evidence from the cp2 logs (outside the repo; counts only):

| | default s7 | default s11 | replicas 3 s7 | hang 0.05 s11 | hang 0 s7 |
|---|---|---|---|---|---|
| items rejected by the claim (`not_claimable`) | 2,258 | 2,041 | 2,074 | 2,560 | 1,304 |
| items stopped by the window gate | 343 | 460 | 452 | 447 | 424 |
| hung calls timed out and recovered | 242 | 256 | 263 | 576 | 0 |
| expired claims quarantined / stale-token writes | 0 / 0 | 0 / 0 | 0 / 0 | 0 / 0 | 0 / 0 |

Most rejected items come from the still-unfixed 429 path (CP3): a rate-limited borrower is re-queued immediately *and*
becomes visible to the scheduler again, so two items exist and the claim lets exactly one through.

## Full metrics

### default_s7

| metric | original | cp1 | cp2 |
|---|---|---|---|
| dials_placed | 2050 | 12680 | 12399 |
| reached_rpc | 544 | 3261 | 4406 |
| ptp_borrowers | 216 | 1286 | 1398 |
| never_dialed | 7200 | 3460 | 0 |
| vendor_429s | 559 | 1124 | 735 |
| stuck_in_progress | 39 | 40 | 0 |
| dup_dials_within_10min | 65 | 3338 | 0 |
| dials_after_ptp | 210 | 1437 | 0 |
| borrowers_over_attempt_cap | 204 | 1530 | 0 |
| out_of_window_dials | 0 | 1030 | 0 |
| latest_dial | 13:40 | 20:00 | 18:58 |
| attempts_burned_without_dial | 179 | 881 | 720 |
| log_lines_with_phone_numbers | 4619 | 26187 | 25291 |
| quarantined | 0 | 0 | 0 |
| worker_unhandled_errors | n/a | 0 | 0 |

original dials/hour 08..19: 918 / 474 / 313 / 212 / 108 / 25 / 0 / 0 / 0 / 0 / 0 / 0

cp1 dials/hour 08..19: 1148 / 1027 / 1056 / 1075 / 1033 / 1039 / 1033 / 1045 / 1084 / 1099 / 1011 / 1017

cp2 dials/hour 08..19: 1218 / 1122 / 1134 / 1110 / 1122 / 1091 / 1182 / 1129 / 1128 / 1062 / 1101 / 0

### default_s11

| metric | original | cp1 | cp2 |
|---|---|---|---|
| dials_placed | 2094 | 12844 | 12299 |
| reached_rpc | 566 | 3228 | 4390 |
| ptp_borrowers | 224 | 1290 | 1454 |
| never_dialed | 7141 | 3507 | 0 |
| vendor_429s | 551 | 903 | 919 |
| stuck_in_progress | 40 | 40 | 0 |
| dup_dials_within_10min | 70 | 3515 | 0 |
| dials_after_ptp | 216 | 1503 | 0 |
| borrowers_over_attempt_cap | 8 | 1591 | 0 |
| out_of_window_dials | 0 | 1122 | 0 |
| latest_dial | 14:14 | 20:04 | 18:58 |
| attempts_burned_without_dial | 184 | 662 | 890 |
| log_lines_with_phone_numbers | 4699 | 26286 | 25261 |
| quarantined | 0 | 0 | 0 |
| worker_unhandled_errors | n/a | 0 | 0 |

original dials/hour 08..19: 982 / 521 / 230 / 200 / 107 / 37 / 17 / 0 / 0 / 0 / 0 / 0

cp1 dials/hour 08..19: 1135 / 1054 / 1093 / 1004 / 1073 / 1078 / 1025 / 1108 / 1083 / 1059 / 1010 / 1044

cp2 dials/hour 08..19: 1177 / 1181 / 1146 / 1083 / 1147 / 1094 / 1142 / 1129 / 1013 / 1108 / 1079 / 0

### replicas3_s7

| metric | original | cp1 | cp2 |
|---|---|---|---|
| dials_placed | 1972 | - | 12274 |
| reached_rpc | 532 | - | 4402 |
| ptp_borrowers | 219 | - | 1431 |
| never_dialed | 7200 | - | 0 |
| vendor_429s | 600 | - | 889 |
| stuck_in_progress | 40 | - | 0 |
| dup_dials_within_10min | 272 | - | 0 |
| dials_after_ptp | 203 | - | 0 |
| borrowers_over_attempt_cap | 98 | - | 0 |
| out_of_window_dials | 7 | - | 0 |
| latest_dial | 19:12 | - | 18:59 |
| attempts_burned_without_dial | 193 | - | 815 |
| log_lines_with_phone_numbers | 4504 | - | 25174 |
| quarantined | 0 | - | 0 |
| worker_unhandled_errors | n/a | - | 0 |

original dials/hour 08..19: 891 / 439 / 206 / 122 / 105 / 81 / 33 / 23 / 20 / 21 / 24 / 7

cp2 dials/hour 08..19: 1139 / 1137 / 1074 / 1147 / 1165 / 1049 / 1093 / 1118 / 1126 / 1152 / 1074 / 0

### hang005_s11

| metric | original | cp1 | cp2 |
|---|---|---|---|
| dials_placed | 717 | 11505 | 10993 |
| reached_rpc | 222 | 2726 | 3869 |
| ptp_borrowers | 80 | 1142 | 1206 |
| never_dialed | 7600 | 4344 | 0 |
| vendor_429s | 419 | 538 | 315 |
| stuck_in_progress | 40 | 39 | 0 |
| dup_dials_within_10min | 22 | 2420 | 0 |
| dials_after_ptp | 43 | 1538 | 0 |
| borrowers_over_attempt_cap | 0 | 2006 | 0 |
| out_of_window_dials | 0 | 1005 | 0 |
| latest_dial | 10:55 | 20:01 | 18:58 |
| attempts_burned_without_dial | 185 | 434 | 315 |
| log_lines_with_phone_numbers | 1813 | 22962 | 21725 |
| quarantined | 0 | 0 | 0 |
| worker_unhandled_errors | n/a | 0 | 0 |

original dials/hour 08..19: 587 / 99 / 31 / 0 / 0 / 0 / 0 / 0 / 0 / 0 / 0 / 0

cp1 dials/hour 08..19: 1031 / 936 / 965 / 949 / 970 / 949 / 949 / 942 / 971 / 954 / 884 / 974

cp2 dials/hour 08..19: 1036 / 989 / 1028 / 988 / 983 / 965 / 1031 / 987 / 1005 / 994 / 987 / 0

### hang0_s7

| metric | original | cp1 | cp2 |
|---|---|---|---|
| dials_placed | 13553 | - | 13472 |
| reached_rpc | 3773 | - | 4781 |
| ptp_borrowers | 1467 | - | 1630 |
| never_dialed | 2618 | - | 4 |
| vendor_429s | 2367 | - | 1639 |
| stuck_in_progress | 39 | - | 0 |
| dup_dials_within_10min | 3979 | - | 0 |
| dials_after_ptp | 1334 | - | 0 |
| borrowers_over_attempt_cap | 1133 | - | 0 |
| out_of_window_dials | 1123 | - | 0 |
| latest_dial | 20:00 | - | 18:58 |
| attempts_burned_without_dial | 1540 | - | 1476 |
| log_lines_with_phone_numbers | 29441 | - | 28583 |
| quarantined | 0 | - | 0 |
| worker_unhandled_errors | n/a | - | 0 |

original dials/hour 08..19: 1252 / 1098 / 1133 / 1189 / 1139 / 1124 / 1094 / 1110 / 1153 / 1077 / 1061 / 1117

cp2 dials/hour 08..19: 1228 / 1195 / 1243 / 1288 / 1215 / 1230 / 1238 / 1227 / 1194 / 1181 / 1233 / 0

## Reading
- **All correctness invariants hold in every scenario**, including `--replicas 3` and `--hang-rate 0` (the scenario that
  exposed 1,123 out-of-window dials on the original code).
- **Fewer raw dials than cp1 is expected and correct:** cp1's extra dials were duplicates, post-PTP redials and over-cap
  calls. Useful outcomes went *up*: right-party contacts 3,261 → 4,406 (s7), 3,228 → 4,390 (s11), 2,726 → 3,869 (5 %
  hangs); PTP borrowers 1,286 → 1,398 / 1,290 → 1,454 / 1,142 → 1,206; never-dialed borrowers 3,460–4,344 → 0
  (4 with hang 0). Capacity that used to go on duplicates now reaches new borrowers.
- **`stuck_in_progress` is now 0:** dialing stops at 18:59, so every call has ended before the simulator stops at 20:00.
- **Not fixed yet (CP3):** `attempts_burned_without_dial` 315–1,476 and `vendor_429s` 315–1,639 — 429s still consume an
  attempt and are re-queued immediately. `log_lines_with_phone_numbers` unchanged (logging checkpoint).
- `quarantined` = 0 in the simulator because the mock vendor never raises unexpected exceptions and no worker dies mid-run;
  the quarantine and lease paths are covered by unit tests only.
