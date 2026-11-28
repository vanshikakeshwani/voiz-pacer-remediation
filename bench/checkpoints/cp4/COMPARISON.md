# Checkpoint 4 — regression check (NOT the final before/after table)

Primary evidence for CP4 is the targeted shutdown / protection / health tests (`tests/test_shutdown_health.py`): the
simulator never sends SIGTERM and does not model ECS deployments. These runs only check that the lifecycle changes did not
regress CP1–CP3. Same calibrated harness; one run each.

| metric | default s7 (cp3 → cp4) | default s11 (cp3 → cp4) |
|---|---|---|
| dials_placed | 11,910 → 12,050 | 10,983 (repeats 11,941 / 11,848) → 12,157 |
| reached_rpc | 4,313 → 4,299 | 3,964 (repeats 4,303 / 4,311) → 4,300 |
| ptp_borrowers | 1,389 → 1,356 | 1,281 (repeats 1,435 / 1,426) → 1,429 |
| vendor_429s (refunded, backed off) | 21 → 30 | 41 → 30 |
| attempts_burned_without_dial | 0 → 0 | 0 → 0 |
| log_lines_with_phone_numbers | 0 → 0 | 0 → 0 |
| dup / after-PTP / over-cap / out-of-window / stuck | 0 → 0 | 0 → 0 |
| latest_dial | 18:58:49 → 18:59:01 | 18:58:52 → 18:58:50 |
| max channels in use / max starts per 65 s | 40 / 30 → 40 / 30 | 40 / 30 → 40 / 30 |
| worker unhandled errors | 0 → 0 | 0 → 0 |

Entry-point smoke test on this Windows host (a throw-away script in the session scratchpad, not committed): `serve()`
started, `python -m pacer.health` returned `idle` (exit 0) while running with no work, an in-process SIGINT moved the
service RUNNING → DRAINING → STOPPED in ~3 s, and the health check then returned `unhealthy` / `stopped` (exit 1).
The Linux SIGTERM path (`loop.add_signal_handler`) was not executed here.
