# Final benchmark summary (original code vs final code)

Original = commit 788968a, `bench/before/calibrated_py314`. Final = commit after CP5, `bench/final` (run 2026-11-28 ~13:59-14:06 IST).
Same calibrated harness for both: Windows 11, Python 3.14.6, `bench/tools/run_hires.py` (1 ms timer, IST shim), 8,000 borrowers,
speed 1200. Commands: first line of each `bench/final/*.txt`. Repeats are averaged with (min-max). `h13`/`h18` = dials in the 13:00 / 18:00
hour. `max_channels_in_use` / `max_starts_in_window` come from the final code's `event=call_started` log lines (the original had no
limiter, so n/a). `--concurrency` sets the local worker/slot count only; the licensed trunk stays at 40 channels.
`concurrency 20` caps in-flight calls at 20 locally (hence max 20 channels).

| scenario | metric | original | final |
|---|---|---|---|
| default s7 | dials_placed | 2,092 (2,050–2,134) | 11,664 (11,624–11,704) |
| default s7 | reached_rpc | 578 (544–613) | 4,154 (4,145–4,164) |
| default s7 | ptp_borrowers | 223 (216–230) | 1,344 (1,322–1,365) |
| default s7 | never_dialed | 7,156 (7,111–7,200) | 2 (1–2) |
| default s7 | dup_dials_within_10min | 98 (65–131) | 0 |
| default s7 | dials_after_ptp | 214 (210–217) | 0 |
| default s7 | borrowers_over_attempt_cap | 130 (56–204) | 0 |
| default s7 | out_of_window_dials | 0 | 0 |
| default s7 | stuck_in_progress | 40 (39–40) | 0 |
| default s7 | attempts_burned_without_dial | 205 (179–231) | 0 |
| default s7 | vendor_429s | 594 (559–630) | 12 (10–13) |
| default s7 | log_lines_with_phone_numbers | 4,738 (4,619–4,858) | 0 |
| default s7 | h13 | 31 (25–37) | 1,048 (1,028–1,068) |
| default s7 | h18 | 0 | 1,017 (1,015–1,019) |
| default s7 | latest | 13:40/13:54 | 18:58/18:59 |
| default s7 | max_channels_in_use | n/a | 40 |
| default s7 | max_starts_in_window | n/a | 30 |
| default s11 | dials_placed | 2,094 | 11,631 (11,584–11,678) |
| default s11 | reached_rpc | 566 | 4,225 (4,206–4,244) |
| default s11 | ptp_borrowers | 224 | 1,392 (1,379–1,406) |
| default s11 | never_dialed | 7,141 | 2 (2–3) |
| default s11 | dup_dials_within_10min | 70 | 0 |
| default s11 | dials_after_ptp | 216 | 0 |
| default s11 | borrowers_over_attempt_cap | 8 | 0 |
| default s11 | out_of_window_dials | 0 | 0 |
| default s11 | stuck_in_progress | 40 | 0 |
| default s11 | attempts_burned_without_dial | 184 | 0 |
| default s11 | vendor_429s | 551 | 12 (11–14) |
| default s11 | log_lines_with_phone_numbers | 4,699 | 0 |
| default s11 | h13 | 37 | 1,057 (1,055–1,059) |
| default s11 | h18 | 0 | 1,008 (985–1,031) |
| default s11 | latest | 14:14 | 18:58/18:58 |
| default s11 | max_channels_in_use | n/a | 40 |
| default s11 | max_starts_in_window | n/a | 30 |
| replicas 3, s7 | dials_placed | 1,972 | 11,599 |
| replicas 3, s7 | reached_rpc | 532 | 4,134 |
| replicas 3, s7 | ptp_borrowers | 219 | 1,347 |
| replicas 3, s7 | never_dialed | 7,200 | 4 |
| replicas 3, s7 | dup_dials_within_10min | 272 | 0 |
| replicas 3, s7 | dials_after_ptp | 203 | 0 |
| replicas 3, s7 | borrowers_over_attempt_cap | 98 | 0 |
| replicas 3, s7 | out_of_window_dials | 7 | 0 |
| replicas 3, s7 | stuck_in_progress | 40 | 0 |
| replicas 3, s7 | attempts_burned_without_dial | 193 | 0 |
| replicas 3, s7 | vendor_429s | 600 | 14 |
| replicas 3, s7 | log_lines_with_phone_numbers | 4,504 | 0 |
| replicas 3, s7 | h13 | 81 | 1,076 |
| replicas 3, s7 | h18 | 24 | 1,007 |
| replicas 3, s7 | latest | 19:12 | 18:58 |
| replicas 3, s7 | max_channels_in_use | n/a | 40 |
| replicas 3, s7 | max_starts_in_window | n/a | 30 |
| hang 0.05, s11 | dials_placed | 717 | 10,374 |
| hang 0.05, s11 | reached_rpc | 222 | 3,734 |
| hang 0.05, s11 | ptp_borrowers | 80 | 1,201 |
| hang 0.05, s11 | never_dialed | 7,600 | 1 |
| hang 0.05, s11 | dup_dials_within_10min | 22 | 0 |
| hang 0.05, s11 | dials_after_ptp | 43 | 0 |
| hang 0.05, s11 | borrowers_over_attempt_cap | 0 | 0 |
| hang 0.05, s11 | out_of_window_dials | 0 | 0 |
| hang 0.05, s11 | stuck_in_progress | 40 | 0 |
| hang 0.05, s11 | attempts_burned_without_dial | 185 | 0 |
| hang 0.05, s11 | vendor_429s | 419 | 9 |
| hang 0.05, s11 | log_lines_with_phone_numbers | 1,813 | 0 |
| hang 0.05, s11 | h13 | 0 | 881 |
| hang 0.05, s11 | h18 | 0 | 876 |
| hang 0.05, s11 | latest | 10:55 | 18:58 |
| hang 0.05, s11 | max_channels_in_use | n/a | 40 |
| hang 0.05, s11 | max_starts_in_window | n/a | 30 |
| hang 0, s7 | dials_placed | 13,553 | 12,497 |
| hang 0, s7 | reached_rpc | 3,773 | 4,529 |
| hang 0, s7 | ptp_borrowers | 1,467 | 1,489 |
| hang 0, s7 | never_dialed | 2,618 | 4 |
| hang 0, s7 | dup_dials_within_10min | 3,979 | 0 |
| hang 0, s7 | dials_after_ptp | 1,334 | 0 |
| hang 0, s7 | borrowers_over_attempt_cap | 1,133 | 0 |
| hang 0, s7 | out_of_window_dials | 1,123 | 0 |
| hang 0, s7 | stuck_in_progress | 39 | 0 |
| hang 0, s7 | attempts_burned_without_dial | 1,540 | 0 |
| hang 0, s7 | vendor_429s | 2,367 | 14 |
| hang 0, s7 | log_lines_with_phone_numbers | 29,441 | 0 |
| hang 0, s7 | h13 | 1,124 | 1,114 |
| hang 0, s7 | h18 | 1,061 | 1,009 |
| hang 0, s7 | latest | 20:00 | 18:58 |
| hang 0, s7 | max_channels_in_use | n/a | 40 |
| hang 0, s7 | max_starts_in_window | n/a | 30 |
| concurrency 120, s7 | dials_placed | 5,570 | 11,849 |
| concurrency 120, s7 | reached_rpc | 1,807 | 4,199 |
| concurrency 120, s7 | ptp_borrowers | 584 | 1,346 |
| concurrency 120, s7 | never_dialed | 4,440 | 0 |
| concurrency 120, s7 | dup_dials_within_10min | 424 | 0 |
| concurrency 120, s7 | dials_after_ptp | 293 | 0 |
| concurrency 120, s7 | borrowers_over_attempt_cap | 386 | 0 |
| concurrency 120, s7 | out_of_window_dials | 34 | 0 |
| concurrency 120, s7 | stuck_in_progress | 117 | 0 |
| concurrency 120, s7 | attempts_burned_without_dial | 2,525 | 0 |
| concurrency 120, s7 | vendor_429s | 15,578 | 3 |
| concurrency 120, s7 | log_lines_with_phone_numbers | 26,598 | 0 |
| concurrency 120, s7 | h13 | 129 | 1,070 |
| concurrency 120, s7 | h18 | 33 | 1,027 |
| concurrency 120, s7 | latest | 19:58 | 18:58 |
| concurrency 120, s7 | max_channels_in_use | n/a | 40 |
| concurrency 120, s7 | max_starts_in_window | n/a | 30 |
| concurrency 120, hang 0, s7 | dials_placed | 11,257 | 12,584 |
| concurrency 120, hang 0, s7 | reached_rpc | 4,218 | 4,625 |
| concurrency 120, hang 0, s7 | ptp_borrowers | 1,384 | 1,519 |
| concurrency 120, hang 0, s7 | never_dialed | 0 | 0 |
| concurrency 120, hang 0, s7 | dup_dials_within_10min | 811 | 0 |
| concurrency 120, hang 0, s7 | dials_after_ptp | 11 | 0 |
| concurrency 120, hang 0, s7 | borrowers_over_attempt_cap | 18 | 0 |
| concurrency 120, hang 0, s7 | out_of_window_dials | 0 | 0 |
| concurrency 120, hang 0, s7 | stuck_in_progress | 0 | 0 |
| concurrency 120, hang 0, s7 | attempts_burned_without_dial | 7,544 | 0 |
| concurrency 120, hang 0, s7 | vendor_429s | 48,281 | 7 |
| concurrency 120, hang 0, s7 | log_lines_with_phone_numbers | 70,795 | 0 |
| concurrency 120, hang 0, s7 | h13 | 1,753 | 1,120 |
| concurrency 120, hang 0, s7 | h18 | 0 | 1,084 |
| concurrency 120, hang 0, s7 | latest | 15:14 | 18:58 |
| concurrency 120, hang 0, s7 | max_channels_in_use | n/a | 40 |
| concurrency 120, hang 0, s7 | max_starts_in_window | n/a | 30 |
| concurrency 20, hang 0, s7 | dials_placed | 6,638 | 6,138 |
| concurrency 20, hang 0, s7 | reached_rpc | 1,555 | 2,428 |
| concurrency 20, hang 0, s7 | ptp_borrowers | 674 | 709 |
| concurrency 20, hang 0, s7 | never_dialed | 6,025 | 1,956 |
| concurrency 20, hang 0, s7 | dup_dials_within_10min | 565 | 0 |
| concurrency 20, hang 0, s7 | dials_after_ptp | 957 | 0 |
| concurrency 20, hang 0, s7 | borrowers_over_attempt_cap | 1,336 | 0 |
| concurrency 20, hang 0, s7 | out_of_window_dials | 538 | 0 |
| concurrency 20, hang 0, s7 | stuck_in_progress | 20 | 0 |
| concurrency 20, hang 0, s7 | attempts_burned_without_dial | 59 | 0 |
| concurrency 20, hang 0, s7 | vendor_429s | 59 | 0 |
| concurrency 20, hang 0, s7 | log_lines_with_phone_numbers | 13,315 | 0 |
| concurrency 20, hang 0, s7 | h13 | 537 | 564 |
| concurrency 20, hang 0, s7 | h18 | 539 | 538 |
| concurrency 20, hang 0, s7 | latest | 20:01 | 18:59 |
| concurrency 20, hang 0, s7 | max_channels_in_use | n/a | 20 |
| concurrency 20, hang 0, s7 | max_starts_in_window | n/a | 30 |
| concurrency 20, s7 | dials_placed | — | 5,745 |
| concurrency 20, s7 | reached_rpc | — | 2,183 |
| concurrency 20, s7 | ptp_borrowers | — | 668 |
| concurrency 20, s7 | never_dialed | — | 2,699 |
| concurrency 20, s7 | dup_dials_within_10min | — | 0 |
| concurrency 20, s7 | dials_after_ptp | — | 0 |
| concurrency 20, s7 | borrowers_over_attempt_cap | — | 0 |
| concurrency 20, s7 | out_of_window_dials | — | 0 |
| concurrency 20, s7 | stuck_in_progress | — | 0 |
| concurrency 20, s7 | attempts_burned_without_dial | — | 0 |
| concurrency 20, s7 | vendor_429s | — | 0 |
| concurrency 20, s7 | log_lines_with_phone_numbers | — | 0 |
| concurrency 20, s7 | h13 | — | 501 |
| concurrency 20, s7 | h18 | — | 510 |
| concurrency 20, s7 | latest | — | 18:58 |
| concurrency 20, s7 | max_channels_in_use | — | 20 |
| concurrency 20, s7 | max_starts_in_window | — | 30 |
