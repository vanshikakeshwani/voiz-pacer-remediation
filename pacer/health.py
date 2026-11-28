"""Container health check: `python -m pacer.health` (exit 0 = healthy for ECS, 1 = replace the task).

Reads the status file the service writes every few seconds (PACER_HEALTH_FILE) and separates:
  unhealthy (exit 1)  process/event loop not writing, or the scheduler / worker loops stopped making
                      progress for longer than any legitimate call -> ECS should replace the task.
  draining  (exit 0)  shutdown in progress: never kill a task that is finishing calls.
  idle      (exit 0)  calling window closed or no work: expected, not a failure.
  degraded  (exit 0)  needs a human/alarm, NOT a restart: eligible work and free channels but no call started
                      for `stall_s` (vendor outage looks like this too), or channels held for reconciliation.
  healthy   (exit 0)
A restart cannot fix a vendor outage and would cut live calls, so stalls page via alarms instead.
Output is one JSON line with ids/counters only (no PII).
"""
import argparse
import json
import os
import sys
import time

STALE_S = 60.0          # status must be refreshed at least this often
STALL_S = 900.0         # 15 min with work + capacity and no call start -> degraded


def evaluate(s: dict, now: float, stale_s: float = STALE_S, stall_s: float = STALL_S):
    reasons = []

    def age(key):
        v = s.get(key)
        return None if v is None else now - v

    if age("written_at") is None or age("written_at") > stale_s:
        return 1, "unhealthy", ["status_not_updated"]
    if age("loop_heartbeat") is None or age("loop_heartbeat") > stale_s:
        return 1, "unhealthy", ["event_loop_unresponsive"]
    if s.get("state") == "STOPPED":
        return 1, "unhealthy", ["stopped"]
    if s.get("state") == "DRAINING":
        return 0, "draining", ["draining"]

    tick = s.get("scheduler_tick_s", 60)
    if s.get("scheduler_enabled", True) and age("scheduler_heartbeat") is not None and age("scheduler_heartbeat") > 3 * tick + stale_s:
        return 1, "unhealthy", ["scheduler_not_ticking"]
    worker_limit = s.get("dial_timeout_s", 600) + 65 + 300      # longest legitimate wait + call
    if age("worker_heartbeat") is not None and age("worker_heartbeat") > worker_limit:
        return 1, "unhealthy", ["workers_not_progressing"]

    if s.get("unknown_leases", 0) > 0:
        reasons.append("channels_held_for_reconciliation")
    if s.get("protection_error"):
        reasons.append("task_protection_unavailable")
    has_work = s.get("in_window") and s.get("backlog", 0) > 0
    since_call = age("last_call_started")
    if has_work and s.get("channels_free", 0) > 0 and (since_call is None or since_call > stall_s):
        reasons.append("calling_stalled")
    if reasons:
        return 0, "degraded", reasons
    if not s.get("in_window") or (s.get("backlog", 0) == 0 and s.get("active_calls", 0) == 0):
        return 0, "idle", ["no_eligible_work"]
    return 0, "healthy", []


def main(argv=None) -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--file", default=os.getenv("PACER_HEALTH_FILE", "/tmp/pacer-health.json"))
    args = p.parse_args(argv)
    try:
        with open(args.file) as f:
            s = json.load(f)
    except (OSError, ValueError):
        print(json.dumps({"status": "unhealthy", "reasons": ["no_status_file"]}))
        return 1
    code, label, reasons = evaluate(s, time.time())
    print(json.dumps({"status": label, "reasons": reasons, "state": s.get("state"),
                      "active_calls": s.get("active_calls"), "unknown_leases": s.get("unknown_leases")}))
    return code


if __name__ == "__main__":
    sys.exit(main())
