"""Service entrypoint (what the container runs).

Wires the same components as the simulator. In this repo the queue and store are in-memory stand-ins
for SQS and RDS. Runs until SIGTERM/SIGINT, then drains (see pacer.lifecycle):

  RUNNING  -> scheduler + workers active, task protection held while calls are in flight
  DRAINING -> no new calls; in-flight calls finish; waiting workers give claims back (no attempt used)
  STOPPED  -> exit 0; calls still running at DRAIN_DEADLINE_S are quarantined for reconciliation

Environment: MAX_CONCURRENCY (local in-flight limit), TRUNK_CHANNELS (licence, shared), RUN_SCHEDULER,
LOG_PATH (optional file; logs always go to stdout), PACER_HEALTH_FILE (read by `python -m pacer.health`),
DRAIN_DEADLINE_S (keep below the ECS stopTimeout, max 120 s on Fargate), ECS_AGENT_URI (set by ECS),
REQUIRE_TASK_PROTECTION (refuse new calls if protection cannot be set), PACER_DRAIN_FILE (if this file appears the
task drains and exits; local hook only, see infra/README.md §3), STALL_ALERT_S (event=dispatch_stall threshold, alarm source).
"""
import asyncio
import os
from datetime import datetime

from .clock import IST, SimClock
from .config import PacerConfig
from .dispatcher import Dispatcher
from .lifecycle import Lifecycle, TaskProtection, install_signal_handlers, run_until_shutdown
from .logging_utils import setup_logging
from .scheduler import Scheduler
from .slots import SlotPool
from .store import Store
from .telephony import MockTelephony


async def serve() -> None:
    concurrency = int(os.getenv("MAX_CONCURRENCY", "40"))
    cfg = PacerConfig(max_concurrency=concurrency, workers=concurrency,
                      trunk_channels=int(os.getenv("TRUNK_CHANNELS", "40")))
    clock = SimClock(datetime.now(IST), speed=1.0)
    # stdout for the awslogs driver; a file only if LOG_PATH is set explicitly
    setup_logging(os.getenv("LOG_PATH") or None, stdout=True)
    store = Store(clock)
    queue: asyncio.Queue = asyncio.Queue()
    slots = SlotPool(cfg.max_concurrency)
    lifecycle = Lifecycle(clock, TaskProtection.from_env(),
                          status_path=os.getenv("PACER_HEALTH_FILE", "/tmp/pacer-health.json"),
                          drain_file=os.getenv("PACER_DRAIN_FILE", "/tmp/pacer-drain"),
                          stall_alert_s=float(os.getenv("STALL_ALERT_S", "300")))
    dispatcher = Dispatcher(store, queue, MockTelephony(clock), slots, clock, cfg,
                            owner=os.getenv("HOSTNAME", ""), lifecycle=lifecycle)
    install_signal_handlers(lifecycle)
    await run_until_shutdown(
        dispatcher, [Scheduler("sched", store, queue, clock, cfg)], lifecycle, workers=cfg.workers,
        drain_deadline_s=float(os.getenv("DRAIN_DEADLINE_S", "100")),
        run_scheduler=os.getenv("RUN_SCHEDULER", "true") == "true")


if __name__ == "__main__":
    asyncio.run(serve())
