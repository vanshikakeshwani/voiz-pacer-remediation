"""Regression tests: graceful shutdown, ECS task protection, health checks (Checkpoint 4).

Incident links: "30+ calls were cut off mid-conversation at ~18:00" (scale-in SIGTERM ignored by PID 1,
SIGKILL after stopTimeout=30) and "health checks were green the whole day" (`exit 0`).
"""
import asyncio
import json
import time

import pytest

from pacer.scheduler import QueueItem, Scheduler
from pacer_testkit import T0, eventually, make, row

try:
    from pacer.lifecycle import DRAINING, RUNNING, STOPPED, Lifecycle, TaskProtection, run_until_shutdown
    from pacer import health
except ImportError:          # not implemented yet (pre-fix run)
    Lifecycle = TaskProtection = run_until_shutdown = health = None
    RUNNING = DRAINING = STOPPED = None


class FakeAgent:
    """Records ECS agent task-protection calls instead of doing HTTP."""

    def __init__(self, events=None):
        self.calls = []
        self.events = events if events is not None else []

    def __call__(self, enabled, expires_minutes):
        self.calls.append(enabled)
        self.events.append(("protect", enabled))


def service(script, items=(), capacity=2, deadline_s=5.0, **cfg):
    cfg.setdefault("dial_timeout_s", 10_000)     # 1 s real at test speed: longer than a "slow" (0.2 s) call
    d, store, queue, vendor, slots = make(script, capacity=capacity, borrowers=max(len(items), 1), **cfg)
    events = []
    agent = FakeAgent(events)
    orig = vendor.dial

    async def dial(bid, phone):
        events.append(("dial", bid))
        return await orig(bid, phone)
    vendor.dial = dial
    lc = Lifecycle(clock=d.clock, protection=TaskProtection(agent))
    d.lifecycle = lc
    sched = Scheduler("s", store, queue, d.clock, d.cfg)
    for bid in items:
        queue.put_nowait(QueueItem(bid, T0))
    task = asyncio.create_task(run_until_shutdown(d, [sched], lc, workers=capacity, drain_deadline_s=deadline_s,
                                                  run_scheduler=False))
    return d, store, queue, vendor, lc, agent, events, task


# --------------------------------------------------------------------------- shutdown

def test_shutdown_with_no_active_calls_stops_promptly():
    async def go():
        d, store, queue, vendor, lc, agent, events, task = service([])
        await asyncio.sleep(0.05)
        assert lc.state == RUNNING
        lc.request_shutdown("SIGTERM")
        await asyncio.wait_for(task, 3)
        assert lc.state == STOPPED and vendor.calls == []
    asyncio.run(go())


def test_active_call_completes_during_drain_and_outcome_is_persisted():
    async def go():
        d, store, queue, vendor, lc, agent, events, task = service(["slow"], items=[1])
        assert await eventually(lambda: vendor.calls == [1])
        lc.request_shutdown("SIGTERM")
        assert lc.state == DRAINING
        await asyncio.wait_for(task, 3)
        r = row(store)
        assert r["status"] == "pending" and r["last_outcome"] == "no_answer" and r["attempts"] == 1
        assert d.budget.channels_in_use() == 0
        assert lc.state == STOPPED
    asyncio.run(go())


def test_no_new_calls_after_draining_begins():
    async def go():
        d, store, queue, vendor, lc, agent, events, task = service(["slow"] * 5, items=[1, 2, 3, 4, 5], capacity=1)
        assert await eventually(lambda: vendor.calls == [1])
        lc.request_shutdown("SIGTERM")
        await asyncio.wait_for(task, 3)
        assert vendor.calls == [1]
        assert all(row(store, b)["attempts"] == 0 and row(store, b)["status"] == "pending" for b in (2, 3, 4, 5))
    asyncio.run(go())


def test_worker_waiting_for_capacity_does_not_dial_after_drain_starts():
    async def go():
        d, store, queue, vendor, lc, agent, events, task = service(["slow", "slow"], items=[1, 2], capacity=2,
                                                                   trunk_channels=1)
        assert await eventually(lambda: vendor.calls == [1])
        await asyncio.sleep(0.02)                       # worker 2 is now waiting for the only channel
        lc.request_shutdown("SIGTERM")
        await asyncio.wait_for(task, 3)
        assert vendor.calls == [1]
        assert row(store, 2)["attempts"] == 0 and row(store, 2)["status"] == "pending"
        assert d.budget.channels_in_use() == 0
    asyncio.run(go())


def test_drain_deadline_quarantines_uncertain_call_and_keeps_channel():
    async def go():
        d, store, queue, vendor, lc, agent, events, task = service(["hang"], items=[1], deadline_s=0.1,
                                                                   dial_timeout_s=10_000)
        assert await eventually(lambda: vendor.calls == [1])
        lc.request_shutdown("SIGTERM")
        await asyncio.wait_for(task, 3)
        assert lc.state == STOPPED
        assert row(store)["status"] == "quarantined"            # outcome unknown: never auto-redialed
        assert d.budget.channels_in_use() == 1 and len(d.budget.unknown_leases()) == 1
        await d.handle(QueueItem(1, d.clock.now()))             # a stale item later must not redial
        assert vendor.calls == [1]
    asyncio.run(go())


def test_repeated_shutdown_requests_are_idempotent():
    async def go():
        d, store, queue, vendor, lc, agent, events, task = service([])
        await asyncio.sleep(0.02)
        lc.request_shutdown("SIGTERM")
        lc.request_shutdown("SIGTERM")
        lc.request_shutdown("SIGINT")
        await asyncio.wait_for(task, 3)
        assert lc.state == STOPPED and lc.shutdown_reason == "SIGTERM"
    asyncio.run(go())


# --------------------------------------------------------------------------- task protection

def test_protection_enabled_before_dial_and_held_while_any_call_active():
    async def go():
        d, store, queue, vendor, lc, agent, events, task = service(["slow", "hang"], items=[1, 2], capacity=2,
                                                                   dial_timeout_s=10_000, deadline_s=0.05)
        assert await eventually(lambda: len(vendor.calls) == 2)
        assert events[0] == ("protect", True), events            # protection before the first dial
        assert await eventually(lambda: row(store, 1)["last_outcome"] == "no_answer")
        await asyncio.sleep(0.05)
        assert agent.calls == [True], "call 1 finished but call 2 is active: protection must stay"
        lc.request_shutdown("SIGTERM")
        await asyncio.wait_for(task, 3)
    asyncio.run(go())


def test_protection_cleared_once_when_idle():
    async def go():
        d, store, queue, vendor, lc, agent, events, task = service(["slow", "slow"], items=[1, 2], capacity=2)
        assert await eventually(lambda: row(store, 1)["last_outcome"] == "no_answer"
                                and row(store, 2)["last_outcome"] == "no_answer")
        assert await eventually(lambda: agent.calls == [True, False])
        lc.request_shutdown("SIGTERM")
        await asyncio.wait_for(task, 3)
        assert agent.calls == [True, False]
    asyncio.run(go())


def test_protection_is_noop_without_ecs_agent(monkeypatch):
    monkeypatch.delenv("ECS_AGENT_URI", raising=False)
    tp = TaskProtection.from_env()
    asyncio.run(tp.set(True))                                   # no network, no error
    assert tp.enabled is True and tp.last_error is None


def test_protection_http_request_shape(monkeypatch):
    sent = {}

    class Resp:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def fake_urlopen(req, timeout):
        sent.update(url=req.full_url, method=req.get_method(), body=json.loads(req.data))
        return Resp()
    monkeypatch.setenv("ECS_AGENT_URI", "http://169.254.170.2/v4/abc")
    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
    asyncio.run(TaskProtection.from_env().set(True))
    assert sent == {"url": "http://169.254.170.2/v4/abc/task-protection/v1/state", "method": "PUT",
                    "body": {"ProtectionEnabled": True, "ExpiresInMinutes": 15}}


# --------------------------------------------------------------------------- health

def status(**kw):
    now = 1_000_000.0
    s = {"state": "RUNNING", "written_at": now, "loop_heartbeat": now, "scheduler_heartbeat": now,
         "worker_heartbeat": now, "last_call_started": now, "in_window": True, "backlog": 10,
         "channels_free": 5, "active_calls": 3, "unknown_leases": 0, "dial_timeout_s": 600,
         "scheduler_tick_s": 60}
    s.update(kw)
    return s, now


@pytest.mark.parametrize("kw,code,label", [
    ({}, 0, "healthy"),
    ({"loop_heartbeat": 1_000_000.0 - 120}, 1, "unhealthy"),                 # event loop frozen
    ({"written_at": 1_000_000.0 - 120}, 1, "unhealthy"),                     # process dead / not writing
    ({"scheduler_heartbeat": 1_000_000.0 - 600}, 1, "unhealthy"),            # scheduler loop stuck
    ({"worker_heartbeat": 1_000_000.0 - 2000}, 1, "unhealthy"),              # workers stuck beyond any call
    ({"state": "DRAINING", "scheduler_heartbeat": 1_000_000.0 - 600}, 0, "draining"),
    ({"in_window": False, "backlog": 0, "active_calls": 0, "last_call_started": 0}, 0, "idle"),
    ({"backlog": 0, "active_calls": 0, "last_call_started": 1_000_000.0 - 3600}, 0, "idle"),
    ({"active_calls": 0, "last_call_started": 1_000_000.0 - 1200}, 0, "degraded"),   # stall with work + capacity
    ({"unknown_leases": 2}, 0, "degraded"),
])
def test_health_evaluation(kw, code, label):
    s, now = status(**kw)
    got_code, got_label, reasons = health.evaluate(s, now)
    assert (got_code, got_label) == (code, label), reasons


def test_health_cli_reads_status_file(tmp_path):
    p = tmp_path / "health.json"
    s, _ = status(written_at=time.time(), loop_heartbeat=time.time(), scheduler_heartbeat=time.time(),
                  worker_heartbeat=time.time(), last_call_started=time.time())
    p.write_text(json.dumps(s))
    assert health.main(["--file", str(p)]) == 0
    assert health.main(["--file", str(tmp_path / "missing.json")]) == 1


def test_service_writes_status_file_with_safe_fields(tmp_path):
    async def go():
        d, store, queue, vendor, lc, agent, events, task = service(["slow"], items=[1])
        lc.status_path = str(tmp_path / "h.json")
        assert await eventually(lambda: (tmp_path / "h.json").exists(), timeout=5)
        lc.request_shutdown("SIGTERM")
        await asyncio.wait_for(task, 3)
        data = json.loads((tmp_path / "h.json").read_text())
        assert data["state"] == "STOPPED"
        assert {"loop_heartbeat", "scheduler_heartbeat", "worker_heartbeat", "unknown_leases"} <= set(data)
        assert "0000000000" not in (tmp_path / "h.json").read_text()
    asyncio.run(go())
