"""Operational hooks used by the CP5 infrastructure: deploy drain trigger, required task protection,
dispatch-stall alarm event, protection error surfaced in health."""
import asyncio
import logging

from pacer import health
from pacer.lifecycle import STOPPED, Lifecycle, TaskProtection, run_until_shutdown
from pacer.scheduler import QueueItem, Scheduler
from pacer_testkit import T0, eventually, make, row


def boot(d, store, queue, lc, workers=2):
    return asyncio.create_task(run_until_shutdown(d, [Scheduler("s", store, queue, d.clock, d.cfg)], lc,
                                                  workers=workers, drain_deadline_s=3, run_scheduler=False))


def test_drain_file_triggers_drain_and_exit(tmp_path):
    async def go():
        d, store, queue, vendor, slots = make([])
        lc = Lifecycle(d.clock, TaskProtection(), drain_file=str(tmp_path / "drain"), status_interval_s=0.01)
        task = boot(d, store, queue, lc)
        await asyncio.sleep(0.05)
        (tmp_path / "drain").write_text("")
        await asyncio.wait_for(task, 3)
        assert lc.state == STOPPED and lc.shutdown_reason == "drain_file"
    asyncio.run(go())


def test_required_protection_failure_refuses_new_calls_without_using_attempts():
    async def go():
        def broken(enabled, minutes):
            raise OSError("agent unreachable")
        d, store, queue, vendor, slots = make(["no_answer"], dial_timeout_s=10_000)
        lc = Lifecycle(d.clock, TaskProtection(broken, required=True))
        d.lifecycle = lc
        await d.handle(QueueItem(1, T0))
        assert vendor.calls == []
        r = row(store)
        assert r["status"] == "pending" and r["attempts"] == 0 and r["last_outcome"] == "protection_unavailable"
        assert lc.protection.last_error == "OSError" and lc.active_calls == 0
    asyncio.run(go())


def test_optional_protection_failure_still_dials():
    async def go():
        def broken(enabled, minutes):
            raise OSError("agent unreachable")
        d, store, queue, vendor, slots = make(["no_answer"], dial_timeout_s=10_000)
        d.lifecycle = Lifecycle(d.clock, TaskProtection(broken, required=False))
        await d.handle(QueueItem(1, T0))
        assert vendor.calls == [1]
    asyncio.run(go())


def test_dispatch_stall_event_emitted_with_work_and_capacity(caplog):
    now = [1000.0]
    lc = Lifecycle(wall=lambda: now[0], stall_alert_s=300)
    s = {"in_window": True, "backlog": 5, "channels_free": 10}
    with caplog.at_level(logging.WARNING, logger="pacer"):
        now[0] += 200
        assert lc.check_stall(s) is False
        now[0] += 200
        assert lc.check_stall(s) is True
        assert lc.check_stall({**s, "backlog": 0}) is False          # no work: not a stall
        assert lc.check_stall({**s, "in_window": False}) is False    # window closed: expected
        assert lc.check_stall({**s, "channels_free": 0}) is False    # trunk full: busy, not stalled
    assert "event=dispatch_stall" in caplog.text


def test_health_degraded_when_protection_unavailable():
    now = 1_000_000.0
    s = {"state": "RUNNING", "written_at": now, "loop_heartbeat": now, "in_window": True, "backlog": 0,
         "active_calls": 0, "protection_error": "OSError"}
    assert health.evaluate(s, now)[:2] == (0, "degraded")
