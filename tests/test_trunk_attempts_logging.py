"""Regression tests: shared trunk budget, 429 attempt integrity, PII-free logs (Checkpoint 3).

Incident links: the 429 storm, "3/3 attempts used with 0-1 rings", 6 ECS tasks each believing
they owned the 40-channel trunk, and borrower names / phones / amounts in the log export.
"""
import asyncio
import logging
import sqlite3
from datetime import timedelta

import pytest

try:
    from pacer.budget import TrunkBudget
except ImportError:          # not implemented yet (pre-fix run)
    TrunkBudget = None
from pacer.scheduler import QueueItem
from pacer_testkit import T0, ManualClock, attempts, eventually, ist, make, row

NAME, PHONE, AMOUNT = "Asha Verma", "9876543210", 73519      # synthetic


def refunded(a):
    return a["outcome"] in ("rate_limited", "compliance_deferred", "cancelled_before_dial")


# --------------------------------------------------------------------------- channels

def test_concurrent_workers_never_exceed_trunk_channels():
    async def go():
        # 6 local worker slots, but only 2 licensed channels
        d, store, queue, vendor, slots = make(["hang"] * 6, capacity=6, borrowers=6, trunk_channels=2)
        tasks = [asyncio.create_task(d.handle(QueueItem(b, T0))) for b in range(1, 7)]
        assert await eventually(lambda: len(vendor.calls) == 2)
        await asyncio.sleep(0.03)                       # others must still be waiting
        assert len(vendor.calls) == 2
        assert d.budget.channels_in_use() == 2
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
    asyncio.run(go())


def test_two_budget_instances_share_one_database(tmp_path):
    path = str(tmp_path / "trunk.db")
    clock = ManualClock()
    a = TrunkBudget(sqlite3.connect(path, timeout=5), clock, channels=3, starts_limit=30, window_s=60)
    b = TrunkBudget(sqlite3.connect(path, timeout=5), clock, channels=3, starts_limit=30, window_s=60)
    grants = [x.try_acquire_channel("pod-a" if x is a else "pod-b") for x in (a, b, a, b, a)]
    assert sum(g is not None for g in grants) == 3
    assert a.channels_in_use() == b.channels_in_use() == 3
    first = next(g for g in grants if g is not None)
    assert a.release_channel(first) is True
    assert a.release_channel(first) is False           # exactly once
    assert b.try_acquire_channel("pod-b") is not None
    assert b.try_acquire_channel("pod-b") is None


# --------------------------------------------------------------------------- rolling window

def test_rolling_window_boundary_matches_vendor_rule():
    clock = ManualClock()
    tb = TrunkBudget(sqlite3.connect(":memory:"), clock, channels=10, starts_limit=3, window_s=60)
    for s in (0, 1, 2):
        clock.set(T0 + timedelta(seconds=s))
        assert tb.try_take_start() == 0
    clock.set(T0 + timedelta(seconds=59))
    assert tb.try_take_start() > 0
    clock.set(T0 + timedelta(seconds=60))             # vendor still counts a start exactly 60 s old
    assert tb.try_take_start() > 0
    clock.set(T0 + timedelta(seconds=60, microseconds=1000))
    assert tb.try_take_start() == 0


def test_burst_is_spread_out_never_more_than_limit_per_window():
    async def go():
        clock = ManualClock()
        tb = TrunkBudget(sqlite3.connect(":memory:"), clock, channels=50, starts_limit=3, window_s=60)
        await asyncio.gather(*(tb.take_start() for _ in range(10)))
        times = sorted(tb.start_times())
        assert len(times) == 10
        for i, t in enumerate(times):
            in_window = [u for u in times[: i + 1] if (t - u).total_seconds() <= 60]
            assert len(in_window) <= 3
    asyncio.run(go())


# --------------------------------------------------------------------------- 429 / attempts

def test_429_places_no_call_and_consumes_no_attempt():
    async def go():
        d, store, queue, vendor, slots = make(["429"])
        await d.handle(QueueItem(1, T0))
        r = row(store)
        assert r["attempts"] == 0 and r["status"] == "pending" and r["last_outcome"] == "rate_limited"
        assert r["next_attempt_at"] >= (T0 + timedelta(seconds=30)).isoformat(), "backoff, not immediate"
        assert queue.empty(), "no immediate re-enqueue"
        (a,) = attempts(store)
        assert a["outcome"] == "rate_limited" and a["ended_at"] is not None
    asyncio.run(go())


def test_repeated_429s_back_off_with_bounded_delay_and_keep_attempts():
    async def go():
        d, store, queue, vendor, slots = make(["429"] * 6 + ["no_answer"])
        delays = []
        for _ in range(7):
            before = d.clock.now()
            await d.handle(QueueItem(1, before))
            r = row(store)
            if r["last_outcome"] != "rate_limited":
                break
            assert r["attempts"] == 0
            nxt = d.clock.now().fromisoformat(r["next_attempt_at"])
            delays.append((nxt - before).total_seconds())
            d.clock.set(nxt)
        assert row(store)["attempts"] == 1 and row(store)["last_outcome"] == "no_answer"
        assert all(30 <= x <= 900 for x in delays), delays
        assert delays[-1] > delays[0]
    asyncio.run(go())


def test_attempt_refund_is_exactly_once_and_fenced():
    async def go():
        d, store, *_ = make()
        b = await store.claim(1, "w", T0, 3, T0 + timedelta(minutes=15))
        assert row(store)["attempts"] == 1
        assert await store.release_claim(1, b.claim_token - 1, T0, "rate_limited") is False   # stale token
        assert row(store)["attempts"] == 1
        assert await store.release_claim(1, b.claim_token, T0, "rate_limited") is True
        assert await store.release_claim(1, b.claim_token, T0, "rate_limited") is False       # replay
        assert row(store)["attempts"] == 0
    asyncio.run(go())


def test_attempt_counter_matches_call_history_on_every_path():
    async def go():
        steps = ["no_answer", "503", "429", "hang", "boom", "ptp"]
        d, store, queue, vendor, slots = make(steps, capacity=1, borrowers=len(steps))
        for bid in range(1, len(steps) + 1):
            await d.handle(QueueItem(bid, T0))
        for bid in range(1, len(steps) + 1):
            counted = [a for a in attempts(store, bid) if not refunded(a)]
            assert row(store, bid)["attempts"] == len(counted), (bid, attempts(store, bid))
    asyncio.run(go())


def test_claim_and_history_row_are_one_transaction():
    async def go():
        d, store, queue, vendor, slots = make()
        real = store.db

        class FailingInsert:
            def __getattr__(self, n):
                return getattr(real, n)

            def execute(self, sql, *a):
                if sql.lstrip().upper().startswith("INSERT INTO CALL_ATTEMPTS"):
                    raise sqlite3.OperationalError("disk I/O error")
                return real.execute(sql, *a)
        store.db = FailingInsert()
        with pytest.raises(sqlite3.OperationalError):
            await store.claim(1, "w", T0, 3, T0 + timedelta(minutes=15))
        store.db = real
        r = row(store)
        assert r["status"] == "pending" and r["attempts"] == 0 and attempts(store) == []
    asyncio.run(go())


# --------------------------------------------------------------------------- waiting for capacity

def test_cancel_while_waiting_for_rate_capacity_releases_everything():
    async def go():
        clock = ManualClock(real_sleep=True, speed=100.0)          # 60 s wait = 0.6 s real
        d, store, queue, vendor, slots = make(capacity=1, clock=clock, trunk_starts_limit=1,
                                              trunk_rate_window_s=60)
        d.budget.try_take_start()                                  # window already full
        task = asyncio.create_task(d.handle(QueueItem(1, T0)))
        assert await eventually(lambda: row(store)["status"] == "in_progress")
        await asyncio.sleep(0.05)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        assert vendor.calls == []
        r = row(store)
        assert r["status"] == "pending" and r["attempts"] == 0
        assert d.budget.channels_in_use() == 0 and slots.in_use == 0
    asyncio.run(go())


def test_waiting_for_rate_capacity_across_cutoff_defers_without_attempt():
    async def go():
        clock = ManualClock(ist(18, 58, 30))
        d, store, queue, vendor, slots = make(clock=clock, next_at=ist(18, 0), trunk_starts_limit=1,
                                              trunk_rate_window_s=60)
        clock.set(ist(18, 58, 20))
        d.budget.try_take_start()                                  # next token at 18:59:20 (+margin)
        clock.set(ist(18, 58, 30))
        await d.handle(QueueItem(1, clock.now()))
        assert vendor.calls == []
        r = row(store)
        assert r["attempts"] == 0 and r["status"] == "pending"
        assert d.budget.channels_in_use() == 0
    asyncio.run(go())


def test_cancel_during_dial_keeps_channel_for_reconciliation():
    async def go():
        d, store, queue, vendor, slots = make(["hang"], capacity=1)
        task = asyncio.create_task(d.handle(QueueItem(1, T0)))
        assert await eventually(lambda: len(vendor.calls) == 1)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        assert slots.in_use == 0                                   # local worker slot: free
        assert d.budget.channels_in_use() == 1                     # carrier leg may still be up
        (lease,) = d.budget.unknown_leases()
        assert d.budget.reconcile_release(lease) is True           # after CDR check
        assert d.budget.channels_in_use() == 0
    asyncio.run(go())


# --------------------------------------------------------------------------- logging

def test_logs_contain_no_borrower_pii_on_any_path(caplog):
    async def go():
        steps = ["no_answer", "503", "429", "hang", "boom_pii", "ptp", "callback"]
        d, store, queue, vendor, slots = make(steps, capacity=1, borrowers=len(steps),
                                              name=NAME, phone=PHONE, amount=AMOUNT)
        for bid in range(1, len(steps) + 1):
            await d.handle(QueueItem(bid, T0))
            await d.handle(QueueItem(bid, T0))                     # stale duplicate path too
    with caplog.at_level(logging.DEBUG, logger="pacer"):
        asyncio.run(go())
    text = caplog.text
    assert "dial outcome unknown" in text or "event=call_unknown" in text   # exception path was exercised
    for secret in (PHONE, PHONE[-7:], "Asha", "Verma", str(AMOUNT)):
        assert secret not in text, secret


def test_stdout_logging_for_cloudwatch(tmp_path, capsys):
    from pacer.logging_utils import setup_logging
    log = setup_logging(str(tmp_path / "p.log"), stdout=True)
    logging.getLogger("pacer.test").info("event=probe phone=%s", PHONE)
    for h in log.handlers:
        h.flush()
    out = capsys.readouterr().out
    assert "event=probe" in out and PHONE not in out
    assert PHONE not in (tmp_path / "p.log").read_text()
    log.handlers.clear()
    log.propagate = True
