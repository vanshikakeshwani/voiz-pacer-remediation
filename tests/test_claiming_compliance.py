"""Regression tests: atomic claiming, duplicate prevention and calling-window compliance (Checkpoint 2).

Incident links: borrowers called twice within minutes / again right after a PTP; attempts above the
cap; calls at 19:20 and 19:41. Vendor CDRs (ScriptedVendor.calls) are the ground truth.
"""
import asyncio
from datetime import datetime, timedelta, timezone

import pytest

from pacer.compliance import within_calling_window
from pacer.config import PacerConfig
from pacer.scheduler import QueueItem, Scheduler
from pacer_testkit import T0, ManualClock, attempts, eventually, ist, make, row, run_workers

cfg = PacerConfig()


# --------------------------------------------------------------------------- duplicates / stale items

def test_concurrent_handles_of_same_borrower_dial_once():
    async def go():
        d, store, queue, vendor, slots = make(capacity=2)
        await asyncio.gather(d.handle(QueueItem(1, T0)), d.handle(QueueItem(1, T0)))
        assert vendor.calls == [1]
        assert row(store)["attempts"] == 1
    asyncio.run(go())


def test_store_claim_has_exactly_one_winner():
    async def go():
        d, store, *_ = make()
        now = T0
        wins = await asyncio.gather(*[store.claim(1, f"w{i}", now, 3, now + timedelta(minutes=15))
                                      for i in range(5)])
        assert sum(w is not None for w in wins) == 1
        r = row(store)
        assert r["status"] == "in_progress" and r["attempts"] == 1
    asyncio.run(go())


def test_duplicate_items_processed_sequentially_dial_once():
    async def go():
        d, store, queue, vendor, slots = make(["no_answer", "no_answer"])
        await d.handle(QueueItem(1, T0))
        await d.handle(QueueItem(1, T0))          # stale copy (second scheduler / redelivery)
        assert vendor.calls == [1]
    asyncio.run(go())


def test_stale_item_after_ptp_never_redials_or_reopens():
    async def go():
        d, store, queue, vendor, slots = make(["ptp", "no_answer"])
        await d.handle(QueueItem(1, T0))
        await d.handle(QueueItem(1, T0))
        assert vendor.calls == [1]
        r = row(store)
        assert r["status"] == "done" and r["last_outcome"] == "ptp"
    asyncio.run(go())


def test_stale_item_after_borrower_became_ineligible():
    async def go():
        d, store, queue, vendor, slots = make(["refused", "no_answer"])
        await d.handle(QueueItem(1, T0))          # refused -> terminal
        store.db.execute("UPDATE borrowers SET status='quarantined' WHERE id=1")
        await d.handle(QueueItem(1, T0))
        assert vendor.calls == [1]
    asyncio.run(go())


def test_retry_time_not_reached_is_not_dialed():
    async def go():
        d, store, queue, vendor, slots = make(next_at=T0 + timedelta(minutes=30))
        await d.handle(QueueItem(1, T0))
        assert vendor.calls == []
        assert row(store)["attempts"] == 0
    asyncio.run(go())


def test_attempt_cap_enforced_at_dispatch():
    async def go():
        d, store, queue, vendor, slots = make()
        store.db.execute("UPDATE borrowers SET attempts=3 WHERE id=1")
        await d.handle(QueueItem(1, T0))
        assert vendor.calls == []
        assert row(store)["attempts"] == 3
    asyncio.run(go())


def test_multiple_scheduler_replicas_enqueue_each_borrower_once():
    async def go():
        d, store, queue, vendor, slots = make(borrowers=50)
        clock = d.clock
        reps = [Scheduler(f"s{i}", store, queue, clock, d.cfg) for i in range(3)]
        await asyncio.gather(*(s.tick() for s in reps))
        await asyncio.gather(*(s.tick() for s in reps))   # second round: still in queue
        ids = [queue.get_nowait().borrower_id for _ in range(queue.qsize())]
        assert sorted(ids) == list(range(1, 51))
    asyncio.run(go())


def test_scheduler_reenqueues_after_lost_message_lease_expires():
    async def go():
        d, store, queue, vendor, slots = make(borrowers=1)
        s = Scheduler("s", store, queue, d.clock, d.cfg)
        assert await s.tick() == 1
        queue.get_nowait()                         # message lost
        assert await s.tick() == 0                 # still leased
        d.clock.set(T0 + timedelta(seconds=d.cfg.enqueue_lease_s + 1))
        assert await s.tick() == 1                 # recovered, not stranded
    asyncio.run(go())


def test_end_to_end_workers_dial_each_borrower_once_with_duplicates_in_queue():
    async def go():
        d, store, queue, vendor, slots = make(["no_answer"] * 20, capacity=3, borrowers=10)
        for _ in range(3):
            for bid in range(1, 11):
                queue.put_nowait(QueueItem(bid, T0))
        await run_workers(d, 3, until=lambda: queue.empty() and slots.in_use == 0 and len(vendor.calls) >= 10)
        await asyncio.sleep(0.05)
        assert sorted(vendor.calls) == list(range(1, 11))
    asyncio.run(go())


# --------------------------------------------------------------------------- claim ownership / recovery

def test_cancel_after_claim_is_quarantined_not_redialed():
    async def go():
        d, store, queue, vendor, slots = make(["hang", "no_answer"], capacity=1)
        task = asyncio.create_task(d.handle(QueueItem(1, T0)))
        assert await eventually(lambda: len(vendor.calls) == 1)
        task.cancel()                                     # worker killed mid-call: outcome unknown
        await asyncio.gather(task, return_exceptions=True)
        assert slots.in_use == 0
        assert row(store)["status"] == "in_progress"      # claim still owned until lease expiry
        d.clock.set(T0 + timedelta(hours=1))              # past dial_timeout + lease margin
        assert await store.quarantine_expired_claims(d.clock.now()) == 1
        assert row(store)["status"] == "quarantined"
        await d.handle(QueueItem(1, d.clock.now()))       # stale item must not redial
        assert vendor.calls == [1]
    asyncio.run(go())


def test_old_claim_owner_cannot_overwrite_newer_claim():
    async def go():
        d, store, *_ = make()
        old = await store.claim(1, "old", T0, 3, T0 + timedelta(minutes=15))
        store.db.execute("UPDATE borrowers SET status='pending', claim_until=NULL WHERE id=1")  # reconciled
        new = await store.claim(1, "new", T0, 3, T0 + timedelta(minutes=15))
        assert new.claim_token > old.claim_token
        assert await store.complete_claim(1, old.claim_token, "ptp", None) is False   # fenced out
        r = row(store)
        assert r["status"] == "in_progress" and r["claim_owner"] == "new"
    asyncio.run(go())


def test_unknown_outcome_after_dial_is_quarantined_not_retried():
    async def go():
        d, store, queue, vendor, slots = make(["boom", "no_answer"], capacity=1)
        await d.handle(QueueItem(1, T0))
        d.clock.set(T0 + timedelta(hours=2))
        await d.handle(QueueItem(1, d.clock.now()))
        assert vendor.calls == [1]
        assert row(store)["status"] == "quarantined"
    asyncio.run(go())


# --------------------------------------------------------------------------- calling window

@pytest.mark.parametrize("h,m,expected", [(7, 59, False), (8, 0, True), (18, 59, True), (19, 0, False),
                                          (19, 1, False), (19, 20, False), (19, 41, False)])
def test_window_boundaries_ist(h, m, expected):
    assert within_calling_window(ist(h, m), cfg) is expected


@pytest.mark.parametrize("utc_h,utc_m,expected", [(2, 29, False), (2, 30, True), (13, 29, True), (13, 30, False)])
def test_window_is_evaluated_in_ist_for_utc_timestamps(utc_h, utc_m, expected):
    t = datetime(2026, 11, 24, utc_h, utc_m, tzinfo=timezone.utc)     # 02:30Z = 08:00 IST, 13:30Z = 19:00 IST
    assert within_calling_window(t, cfg) is expected


def test_naive_timestamp_is_rejected():
    with pytest.raises(ValueError):
        within_calling_window(datetime(2026, 11, 24, 10, 0), cfg)


def test_item_queued_before_1900_dispatched_after_is_deferred_without_attempt():
    async def go():
        clock = ManualClock(ist(19, 1))
        d, store, queue, vendor, slots = make(clock=clock, next_at=ist(18, 0))
        await d.handle(QueueItem(1, ist(18, 59)))
        assert vendor.calls == []
        r = row(store)
        assert r["attempts"] == 0 and r["status"] == "pending"
    asyncio.run(go())


def test_worker_waiting_for_capacity_across_cutoff_does_not_dial():
    async def go():
        clock = ManualClock(ist(18, 58))
        d, store, queue, vendor, slots = make(capacity=1, clock=clock, next_at=ist(18, 0))
        await slots.acquire()                               # trunk full
        task = asyncio.create_task(d.handle(QueueItem(1, ist(18, 58))))
        await asyncio.sleep(0.01)
        clock.set(ist(19, 0, 30))                           # capacity frees up after the cutoff
        slots.release()
        await task
        assert vendor.calls == []
        r = row(store)
        assert r["attempts"] == 0 and r["status"] == "pending"
        # deferred until the next window: still blocked overnight, callable again from 08:00
        clock.set(ist(7, 59, day=25))
        await d.handle(QueueItem(1, clock.now()))
        assert vendor.calls == []
        clock.set(ist(8, 0, day=25))
        await d.handle(QueueItem(1, clock.now()))
        assert vendor.calls == [1] and row(store)["attempts"] == 1
    asyncio.run(go())


def test_dispatch_guard_blocks_call_that_vendor_would_stamp_after_1900():
    async def go():
        clock = ManualClock(ist(18, 59, 30))                # inside window, but within the API-latency guard
        d, store, queue, vendor, slots = make(clock=clock, next_at=ist(18, 0))
        await d.handle(QueueItem(1, clock.now()))
        assert vendor.calls == []
        assert row(store)["attempts"] == 0
    asyncio.run(go())


def test_scheduler_does_not_enqueue_outside_window():
    async def go():
        for t in (ist(7, 59), ist(19, 0), ist(19, 41)):
            clock = ManualClock(t)
            d, store, queue, vendor, slots = make(clock=clock, next_at=ist(7, 0))
            assert await Scheduler("s", store, queue, clock, d.cfg).tick() == 0
            assert queue.empty()
    asyncio.run(go())
