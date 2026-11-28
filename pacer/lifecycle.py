"""Service lifecycle: RUNNING -> DRAINING -> STOPPED, ECS task scale-in protection, health status file.

Shutdown (SIGTERM from ECS on deploy / scale-in, or SIGINT):
  * DRAINING immediately: schedulers stop, workers stop taking queue items, and every dispatch gate
    refuses to start a call (a worker that was waiting for a channel or a start token gives the claim
    back without using an attempt).
  * Calls already in progress continue; their outcomes are recorded normally.
  * When all workers are idle, or `drain_deadline_s` passes, the service stops. Calls still running at
    the deadline are cancelled: their claims are QUARANTINED (outcome unknown, never auto-redialed) and
    their trunk channels stay `unknown` until vendor CDRs are reconciled.

Why SIGTERM handling alone is not enough: Fargate's stopTimeout is at most 120 s and a call can last
600 s. ECS task scale-in protection stops ECS from choosing a busy task for scale-in or for replacement
during a deployment, so routine stops wait until the task is idle. It does NOT cover OOM kills, host or
AZ failure, Spot interruption, manual StopTask, or protection expiry; those rely on the quarantine +
reconciliation path. See TaskProtection for the deployment procedure.
"""
import asyncio
import json
import os
import signal
import time
import urllib.request
from typing import Callable, Optional

from .logging_utils import get_logger

log = get_logger("pacer.lifecycle")

RUNNING, DRAINING, STOPPED = "RUNNING", "DRAINING", "STOPPED"


class TaskProtection:
    """ECS task scale-in protection via the ECS agent endpoint (`$ECS_AGENT_URI/task-protection/v1/state`).

    Enabled before the first concurrent call starts, kept while any call is active (reference count),
    cleared once when the task becomes idle. Re-asserted on new calls if older than `refresh_s` so it
    outlives a 10-minute call (`ExpiresInMinutes` = 15). Failures are logged and exposed, never fatal.

    Deployment procedure (operational, not automated here): ECS will not replace a protected task, so a
    deployment must first make old tasks stop taking new work. Send them SIGTERM-equivalent drain
    (e.g. a drain flag the tasks poll, or `aws ecs update-service` + `stop-task` only after protection is
    cleared): a DRAINING task starts no calls, so its protection clears when the last call ends and ECS
    can then stop it. Without that step a continuously busy task would hold a deployment until protection
    expires. The task role needs `ecs:UpdateTaskProtection` on its own task (CP5 Terraform).
    """

    def __init__(self, transport: Optional[Callable[[bool, int], None]] = None,
                 expires_minutes: int = 15, refresh_s: float = 300.0, wall: Callable[[], float] = time.time,
                 required: bool = False):
        self.transport = transport
        # required=True (production): if protection cannot be enabled, refuse to START new calls (active calls
        # are unaffected) and surface the error in health/alarms. False: log and continue (availability first).
        self.required = required
        self.expires_minutes = expires_minutes
        self.refresh_s = refresh_s
        self.wall = wall
        self.enabled = False
        self.last_error: Optional[str] = None
        self._set_at = 0.0
        self._active = 0
        self._lock = asyncio.Lock()
        self._tasks = set()

    @classmethod
    def from_env(cls) -> "TaskProtection":
        uri = os.getenv("ECS_AGENT_URI")
        required = os.getenv("REQUIRE_TASK_PROTECTION", "false").lower() == "true"
        return cls(_http_transport(uri) if uri else None, required=required)

    async def set(self, enabled: bool) -> None:
        try:
            if self.transport:
                await asyncio.to_thread(self.transport, enabled, self.expires_minutes)
            self.enabled, self._set_at, self.last_error = enabled, self.wall(), None
            log.info("event=task_protection enabled=%s", enabled)
        except Exception as e:                       # availability over protection: log and continue
            self.last_error = type(e).__name__
            log.warning("event=task_protection_error enabled=%s err=%s", enabled, type(e).__name__)

    async def hold(self) -> bool:
        """Register an active call; returns False if protection is required but could not be enabled."""
        self._active += 1
        async with self._lock:
            if self._active > 0 and (not self.enabled or self.wall() - self._set_at > self.refresh_s):
                await self.set(True)
        return self.enabled or not self.required

    def release(self) -> None:
        self._active -= 1
        if self._active == 0:
            t = asyncio.get_running_loop().create_task(self._clear_if_idle())
            self._tasks.add(t)
            t.add_done_callback(self._tasks.discard)

    async def _clear_if_idle(self) -> None:
        async with self._lock:
            if self._active == 0 and self.enabled:
                await self.set(False)


def _http_transport(uri: str) -> Callable[[bool, int], None]:
    url = uri.rstrip("/") + "/task-protection/v1/state"

    def send(enabled: bool, expires_minutes: int) -> None:
        body = {"ProtectionEnabled": enabled}
        if enabled:
            body["ExpiresInMinutes"] = expires_minutes
        req = urllib.request.Request(url, data=json.dumps(body).encode(), method="PUT",
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=5) as resp:
            if resp.status >= 300:
                raise RuntimeError(f"task protection HTTP {resp.status}")
    return send


class Lifecycle:
    def __init__(self, clock=None, protection: Optional[TaskProtection] = None, status_path: Optional[str] = None,
                 status_interval_s: float = 5.0, wall: Callable[[], float] = time.time,
                 drain_file: Optional[str] = None, stall_alert_s: float = 300.0):
        self.clock = clock
        self.protection = protection or TaskProtection()
        self.status_path = status_path
        self.status_interval_s = status_interval_s
        self.wall = wall
        self.state = RUNNING
        self.shutdown_reason: Optional[str] = None
        self.draining = asyncio.Event()
        self.active_calls = 0
        self.heartbeats = {"loop": wall(), "scheduler": None, "worker": None, "last_call_started": None}
        self.probe: Callable[[], dict] = dict
        self.drain_file = drain_file            # local drain hook; no production writer yet (ECS Exec is incompatible with a read-only root FS)
        self.stall_alert_s = stall_alert_s      # emit event=dispatch_stall after this long (alarm source)
        self.started_at = wall()

    @property
    def accepting(self) -> bool:
        return self.state == RUNNING

    def request_shutdown(self, reason: str = "requested") -> None:
        if self.state != RUNNING:
            return                                    # idempotent: repeated SIGTERM / SIGINT
        self.state, self.shutdown_reason = DRAINING, reason
        self.draining.set()
        log.warning("event=draining reason=%s active_calls=%d", reason, self.active_calls)

    def beat(self, name: str) -> None:
        self.heartbeats[name] = self.wall()

    async def call_started(self) -> bool:
        """Count an active call and hold task protection. False = protection required but unavailable."""
        self.active_calls += 1
        self.beat("last_call_started")
        return await self.protection.hold()

    def call_finished(self) -> None:
        self.active_calls -= 1
        self.protection.release()

    def status(self) -> dict:
        s = {"state": self.state, "written_at": self.wall(), "active_calls": self.active_calls,
             "loop_heartbeat": self.heartbeats["loop"], "scheduler_heartbeat": self.heartbeats["scheduler"],
             "worker_heartbeat": self.heartbeats["worker"], "last_call_started": self.heartbeats["last_call_started"],
             "protection_enabled": self.protection.enabled, "protection_error": self.protection.last_error,
             "shutdown_reason": self.shutdown_reason}
        s.update(self.probe())
        return s

    def write_status(self) -> None:
        if not self.status_path:
            return
        tmp = self.status_path + ".tmp"
        with open(tmp, "w") as f:
            json.dump(self.status(), f)
        os.replace(tmp, self.status_path)             # atomic: the health check never reads half a file

    def check_stall(self, s: dict) -> bool:
        """Eligible work + free channels + no call started for stall_alert_s -> log event=dispatch_stall."""
        if self.state != RUNNING or not (s.get("in_window") and s.get("backlog", 0) > 0 and s.get("channels_free", 0) > 0):
            return False
        last = self.heartbeats["last_call_started"] or self.started_at
        if self.wall() - last < self.stall_alert_s:
            return False
        log.warning("event=dispatch_stall seconds_since_last_call=%d backlog=%d channels_free=%d",
                    self.wall() - last, s.get("backlog", 0), s.get("channels_free", 0))
        return True

    async def monitor(self) -> None:
        last_stall_log = 0.0
        while self.state != STOPPED:
            self.beat("loop")
            if self.drain_file and self.state == RUNNING and os.path.exists(self.drain_file):
                self.request_shutdown("drain_file")
            try:
                s = self.status()
                if self.wall() - last_stall_log >= 60 and self.check_stall(s):
                    last_stall_log = self.wall()
                self.write_status()
            except OSError as e:
                log.warning("event=status_write_failed err=%s", type(e).__name__)
            await asyncio.sleep(self.status_interval_s)


def install_signal_handlers(lc: Lifecycle) -> None:
    """SIGTERM/SIGINT -> drain. Uses loop handlers on POSIX (containers), signal.signal on Windows."""
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            loop.add_signal_handler(sig, lc.request_shutdown, sig.name)
        except (NotImplementedError, RuntimeError, ValueError):
            signal.signal(sig, lambda s, _f: loop.call_soon_threadsafe(lc.request_shutdown, signal.Signals(s).name))


async def run_until_shutdown(dispatcher, schedulers, lc: Lifecycle, workers: int,
                             drain_deadline_s: float = 100.0, run_scheduler: bool = True) -> None:
    """Run workers (+ schedulers) until shutdown is requested, then drain within the deadline."""
    from .compliance import within_calling_window   # local import: avoid cycles

    d = dispatcher
    d.lifecycle = lc
    lc.probe = lambda: {
        "in_window": within_calling_window(d.clock.now(), d.cfg), "backlog": d.queue.qsize(),
        "channels_free": d.budget.channels - d.budget.channels_in_use(),
        "unknown_leases": len(d.budget.unknown_leases()), "dial_timeout_s": d.cfg.dial_timeout_s,
        "scheduler_tick_s": d.cfg.scheduler_tick_s, "scheduler_enabled": run_scheduler}
    stop = lc.draining
    work = [asyncio.create_task(d.worker(i, stop)) for i in range(workers)]
    if run_scheduler:
        work += [asyncio.create_task(s.run(stop, lc)) for s in schedulers]
    monitor = asyncio.create_task(lc.monitor())

    await stop.wait()
    d.budget.wake_all()                               # waiters re-check the gates and give up
    _, pending = await asyncio.wait(work, timeout=drain_deadline_s)
    if pending:
        log.warning("event=drain_deadline_exceeded workers_still_busy=%d", len(pending))
        for t in pending:
            t.cancel()
        await asyncio.gather(*pending, return_exceptions=True)
        n = d.store.quarantine_owned_now(d.owner, "interrupted_by_shutdown")
        log.warning("event=quarantined count=%d reason=interrupted_by_shutdown", n)
    lc.state = STOPPED
    if lc.protection.enabled and lc.active_calls == 0:
        await lc.protection.set(False)
    lc.write_status()
    monitor.cancel()
    await asyncio.gather(monitor, return_exceptions=True)
    log.warning("event=stopped reason=%s", lc.shutdown_reason)
