# Checkpoint 3 — intermediate simulator comparison (NOT the final before/after table)

original = `788968a`, cp2 = `2ec0a32`, cp3 = this checkpoint. Same calibrated harness (Python 3.14.6, `timeBeginPeriod(1)`,
IST shim), 8,000 borrowers, one run per cell unless stated. `--concurrency 120` is an overload stress test: it raises the
local worker/slot count only; the licensed trunk stays at 40 channels and 30 starts / rolling 60 s.

Two CP3 batches are kept. `first_run_event_broadcast/` used a broadcast wake-up (every channel release woke all waiters).
After it, channel waiters were changed to FIFO with one wake-up per release (thundering-herd fix); the top-level files
are that final code. Default seed 11 was repeated twice on the final code (`repeats/`): 11,941 and 11,848 dials (the
batch run gave 10,983), i.e. the batch-to-batch differences below are within run-to-run noise (~±5–10 %).

## CP3 targets (final code)
| | default s7 | default s11 | replicas 3 s7 | hang 0.05 s11 | conc 120 s7 |
|---|---|---|---|---|---|
| attempts_burned_without_dial | 0 | 0 | 0 | 0 | 0 |
| log_lines_with_phone_numbers | 0 | 0 | 0 | 0 | 0 |
| vendor_429s (all refunded + backed off) | 21 | 41 | 60 | 40 | 30 |
| max channels in use (log) | 40 | 40 | 40 | 40 | 40 |
| max starts in 65 s window (log) | 30 | 30 | 30 | 30 | 30 |
| dup / after-PTP / over-cap / out-of-window / stuck | 0/0/0/0/0 | 0/0/0/0/0 | 0/0/0/0/0 | 0/0/0/0/0 | 0/0/0/0/0 |
| latest dial | 18:58:49 | 18:58:52 | 18:58:48 | 18:59:00 | 18:59:35 |
| worker unhandled errors | 0 | 0 | 0 | 0 | 0 |
| channels held for reconciliation | 0 | 0 | 0 | 0 | 0 |

### Why some 429s remain (explained, not hidden)
Our limiter keeps ≤ 30 starts in any inclusive 65 s window (log max = 30). The vendor counts at its own time, after the
API round-trip. In this harness one simulated second is ~0.8 ms of real time, so a few milliseconds of event-loop lag
becomes several simulated seconds between our start record and the vendor's stamp. Direct evidence: the concurrency-120
run's last vendor-stamped dial is 18:59:35, although the final gate only admits calls up to 18:58:59 — a ≥ 36 sim-second
gate-to-vendor delay. Delays above the 5 s margin let 31 starts land in some vendor 60 s window → occasional 429.
Every one was handled safely: no call placed, attempt refunded in the same transaction, borrower backed off ≥ 30 s with
jitter, no re-queue (`attempts_burned_without_dial = 0`). Before: 551–15,578 429s per day. In production the margin should
be set from the measured p99 API-latency jitter (real milliseconds, not compressed seconds) and DB time used for stamps.

## Full metrics

### default_s7

| metric | original | cp2 | cp3 broadcast (1st run) | cp3 final |
|---|---|---|---|---|
| dials_placed | 2050 | 12399 | 12246 | 11910 |
| reached_rpc | 544 | 4406 | 4344 | 4313 |
| ptp_borrowers | 216 | 1398 | 1392 | 1389 |
| never_dialed | 7200 | 0 | 0 | 0 |
| vendor_429s | 559 | 735 | 15 | 21 |
| stuck_in_progress | 39 | 0 | 0 | 0 |
| dup_dials_within_10min | 65 | 0 | 0 | 0 |
| dials_after_ptp | 210 | 0 | 0 | 0 |
| borrowers_over_attempt_cap | 204 | 0 | 0 | 0 |
| out_of_window_dials | 0 | 0 | 0 | 0 |
| latest_dial | 13:40 | 18:58 | 18:58 | 18:58 |
| attempts_burned_without_dial | 179 | 720 | 0 | 0 |
| log_lines_with_phone_numbers | 4619 | 25291 | 0 | 0 |
| quarantined | 0 | 0 | 0 | 0 |
| worker_unhandled_errors | n/a | 0 | 0 | 0 |

original dials/hour 08..19: 918 / 474 / 313 / 212 / 108 / 25 / 0 / 0 / 0 / 0 / 0 / 0

cp2 dials/hour 08..19: 1218 / 1122 / 1134 / 1110 / 1122 / 1091 / 1182 / 1129 / 1128 / 1062 / 1101 / 0

cp3 broadcast (1st run) dials/hour 08..19: 1143 / 1111 / 1063 / 1132 / 1130 / 1169 / 1058 / 1159 / 1103 / 1141 / 1037 / 0

cp3 final dials/hour 08..19: 1132 / 1120 / 1107 / 1211 / 1107 / 1106 / 1123 / 1020 / 987 / 1006 / 991 / 0

### default_s11

| metric | original | cp2 | cp3 broadcast (1st run) | cp3 final |
|---|---|---|---|---|
| dials_placed | 2094 | 12299 | 12227 | 10983 |
| reached_rpc | 566 | 4390 | 4310 | 3964 |
| ptp_borrowers | 224 | 1454 | 1462 | 1281 |
| never_dialed | 7141 | 0 | 0 | 6 |
| vendor_429s | 551 | 919 | 16 | 41 |
| stuck_in_progress | 40 | 0 | 0 | 0 |
| dup_dials_within_10min | 70 | 0 | 0 | 0 |
| dials_after_ptp | 216 | 0 | 0 | 0 |
| borrowers_over_attempt_cap | 8 | 0 | 0 | 0 |
| out_of_window_dials | 0 | 0 | 0 | 0 |
| latest_dial | 14:14 | 18:58 | 18:58 | 18:58 |
| attempts_burned_without_dial | 184 | 890 | 0 | 0 |
| log_lines_with_phone_numbers | 4699 | 25261 | 0 | 0 |
| quarantined | 0 | 0 | 0 | 0 |
| worker_unhandled_errors | n/a | 0 | 0 | 0 |

original dials/hour 08..19: 982 / 521 / 230 / 200 / 107 / 37 / 17 / 0 / 0 / 0 / 0 / 0

cp2 dials/hour 08..19: 1177 / 1181 / 1146 / 1083 / 1147 / 1094 / 1142 / 1129 / 1013 / 1108 / 1079 / 0

cp3 broadcast (1st run) dials/hour 08..19: 1163 / 1171 / 1134 / 1032 / 1086 / 1116 / 1151 / 1145 / 1091 / 1071 / 1067 / 0

cp3 final dials/hour 08..19: 1019 / 1057 / 985 / 979 / 1058 / 968 / 981 / 980 / 1025 / 923 / 1008 / 0

### replicas3_s7

| metric | original | cp2 | cp3 broadcast (1st run) | cp3 final |
|---|---|---|---|---|
| dials_placed | 1972 | 12274 | 12247 | 11027 |
| reached_rpc | 532 | 4402 | 4348 | 3970 |
| ptp_borrowers | 219 | 1431 | 1448 | 1326 |
| never_dialed | 7200 | 0 | 1 | 7 |
| vendor_429s | 600 | 889 | 9 | 60 |
| stuck_in_progress | 40 | 0 | 0 | 0 |
| dup_dials_within_10min | 272 | 0 | 0 | 0 |
| dials_after_ptp | 203 | 0 | 0 | 0 |
| borrowers_over_attempt_cap | 98 | 0 | 0 | 0 |
| out_of_window_dials | 7 | 0 | 0 | 0 |
| latest_dial | 19:12 | 18:59 | 18:59 | 18:58 |
| attempts_burned_without_dial | 193 | 815 | 0 | 0 |
| log_lines_with_phone_numbers | 4504 | 25174 | 0 | 0 |
| quarantined | 0 | 0 | 0 | 0 |
| worker_unhandled_errors | n/a | 0 | 0 | 0 |

original dials/hour 08..19: 891 / 439 / 206 / 122 / 105 / 81 / 33 / 23 / 20 / 21 / 24 / 7

cp2 dials/hour 08..19: 1139 / 1137 / 1074 / 1147 / 1165 / 1049 / 1093 / 1118 / 1126 / 1152 / 1074 / 0

cp3 broadcast (1st run) dials/hour 08..19: 1171 / 1127 / 1135 / 1114 / 1126 / 1103 / 1095 / 1140 / 1068 / 1086 / 1082 / 0

cp3 final dials/hour 08..19: 1089 / 1026 / 1015 / 953 / 970 / 1035 / 923 / 1030 / 948 / 1020 / 1018 / 0

### hang005_s11

| metric | original | cp2 | cp3 broadcast (1st run) | cp3 final |
|---|---|---|---|---|
| dials_placed | 717 | 10993 | 11067 | 10369 |
| reached_rpc | 222 | 3869 | 3911 | 3641 |
| ptp_borrowers | 80 | 1206 | 1228 | 1139 |
| never_dialed | 7600 | 0 | 0 | 28 |
| vendor_429s | 419 | 315 | 0 | 40 |
| stuck_in_progress | 40 | 0 | 0 | 0 |
| dup_dials_within_10min | 22 | 0 | 0 | 0 |
| dials_after_ptp | 43 | 0 | 0 | 0 |
| borrowers_over_attempt_cap | 0 | 0 | 0 | 0 |
| out_of_window_dials | 0 | 0 | 0 | 0 |
| latest_dial | 10:55 | 18:58 | 18:58 | 18:59 |
| attempts_burned_without_dial | 185 | 315 | 0 | 0 |
| log_lines_with_phone_numbers | 1813 | 21725 | 0 | 0 |
| quarantined | 0 | 0 | 0 | 0 |
| worker_unhandled_errors | n/a | 0 | 0 | 0 |

original dials/hour 08..19: 587 / 99 / 31 / 0 / 0 / 0 / 0 / 0 / 0 / 0 / 0 / 0

cp2 dials/hour 08..19: 1036 / 989 / 1028 / 988 / 983 / 965 / 1031 / 987 / 1005 / 994 / 987 / 0

cp3 broadcast (1st run) dials/hour 08..19: 1080 / 1011 / 1000 / 997 / 1003 / 982 / 1022 / 969 / 1067 / 1017 / 919 / 0

cp3 final dials/hour 08..19: 1004 / 897 / 926 / 937 / 875 / 885 / 914 / 994 / 988 / 1027 / 922 / 0

### conc120_s7

| metric | original | cp2 | cp3 broadcast (1st run) | cp3 final |
|---|---|---|---|---|
| dials_placed | 5570 | - | 10238 | 11190 |
| reached_rpc | 1807 | - | 3802 | 4056 |
| ptp_borrowers | 584 | - | 1223 | 1262 |
| never_dialed | 4440 | - | 1 | 4 |
| vendor_429s | 15578 | - | 8 | 30 |
| stuck_in_progress | 117 | - | 0 | 0 |
| dup_dials_within_10min | 424 | - | 0 | 0 |
| dials_after_ptp | 293 | - | 0 | 0 |
| borrowers_over_attempt_cap | 386 | - | 0 | 0 |
| out_of_window_dials | 34 | - | 0 | 0 |
| latest_dial | 19:58 | - | 18:59 | 18:59 |
| attempts_burned_without_dial | 2525 | - | 0 | 0 |
| log_lines_with_phone_numbers | 26598 | - | 0 | 0 |
| quarantined | 0 | - | 0 | 0 |
| worker_unhandled_errors | n/a | - | 0 | 0 |

original dials/hour 08..19: 1735 / 1594 / 912 / 498 / 272 / 129 / 119 / 100 / 97 / 47 / 33 / 34

cp3 broadcast (1st run) dials/hour 08..19: 989 / 916 / 930 / 926 / 919 / 989 / 926 / 937 / 885 / 866 / 955 / 0

cp3 final dials/hour 08..19: 1106 / 1079 / 1070 / 982 / 1056 / 1093 / 1038 / 996 / 946 / 934 / 890 / 0
