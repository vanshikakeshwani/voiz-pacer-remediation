"""Regression tests: worker lifecycle and channel-slot accounting (Checkpoint 1).

Incident link: a hung INVITE made asyncio.wait_for raise TimeoutError, which escaped
Dispatcher.handle(); the slot was never released and the borrower stayed in_progress.
After ~40 hangs every slot was gone and dialing stopped (INC-2411 "throughput cliff").

Determinism: a manual clock (`ManualClock`) only moves when the code under test sleeps,
and a scripted vendor (`ScriptedVendor`) replaces randomness. A "hang" is an await that
never completes, so the only thing that ends it is the dispatcher's own timeout.
"""
import asyncio
from datetime import datetime, timedelta

import pytest

from pacer.clock import IST, SimClock
from pacer.config import PacerConfig
from pacer.dispatcher import Dispatcher
from pacer.scheduler import QueueItem
from pacer.slots import SlotPool
from pacer.store import Store
from pacer.telephony import CallResult, MockTelephony, RateLimited, TelephonyError

T0 = datetime(2026, 11, 24, 10, 0, tzinfo=IST)
SPEED = 10_000.0          # dial_timeout 600 sim-s -> 60 ms real
WAIT_S = 5.0              # generous real-time bound for "eventually" checks


class ManualClock(SimClock):
    """now() advances only by the simulated time the code sleeps; sleeps yield to the loop."""

    def __init__(self, start=T0, speed=SPEED):
        super().__init__(start, speed)
        self._now = start

    def now(self):
        return self._now

    async def sleep(self, sim_seconds):
        self._now += timedelta(seconds=max(sim_seconds, 0))
        await asyncio.sleep(0)


class ScriptedVendor:
    """Same dial() contract as pacer.telephony.MockTelephony, behaviour scripted per call."""

    def __init__(self, script):
        self.script = list(script)
        self.calls = []

    async def dial(self, borrower_id, phone):
        self.calls.append(borrower_id)
        step = self.script.pop(0) if self.script else "no_answer"
        if step == "hang":
            await asyncio.Event().wait()           # carrier never answers
        if step == "429":
            raise RateLimited("429 Too Many Requests")
        if step == "503":
            raise TelephonyError("503 carrier unavailable")
        if step == "boom":
            raise RuntimeError("unexpected client bug after the request was sent")
        return CallResult(step, 30.0)


def make(script, capacity=2, borrowers=1, clock=None, vendor=None):
    clock = clock or ManualClock()
    store = Store(clock)
    store.seed([{"id": i, "lender_id": "TEST", "name": "Test Borrower", "phone": "0000000000",
                 "amount_due": 1, "next_attempt_at": T0.isoformat()} for i in range(1, borrowers + 1)])
    queue = asyncio.Queue()
    vendor = vendor or ScriptedVendor(script)
    slots = SlotPool(capacity)
    d = Dispatcher(store, queue, vendor, slots, clock, PacerConfig(max_concurrency=capacity))
    return d, store, queue, vendor, slots


def row(store, bid=1):
    return next(r for r in store.snapshot() if r["id"] == bid)


def attempts(store, bid=1):
    return [a for a in store.attempts_snapshot() if a["borrower_id"] == bid]


async def eventually(cond, timeout=WAIT_S):
    async def poll():
        while not cond():
            await asyncio.sleep(0.005)
    try:
        await asyncio.wait_for(poll(), timeout)
        return True
    except asyncio.TimeoutError:
        return False


async def run_workers(d, n, until):
    stop = asyncio.Event()
    tasks = [asyncio.create_task(d.worker(i, stop)) for i in range(n)]
    ok = await eventually(until)
    stop.set()
    for t in tasks:
        t.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)
    return ok


# --------------------------------------------------------------------------- timeouts

def test_hung_call_times_out_without_escaping_handle():
    async def go():
        d, store, *_ = make(["hang"])
        await d.handle(QueueItem(1, T0))          # original: TimeoutError propagates
    asyncio.run(go())


def test_slot_recovered_after_timed_out_call():
    async def go():
        d, store, queue, vendor, slots = make(["hang"], capacity=2)
        try:
            await d.handle(QueueItem(1, T0))
        except asyncio.TimeoutError:
            pass
        assert slots.free == 2, "timed-out call must give its channel back"
    asyncio.run(go())


def test_borrower_state_after_timeout_is_retryable_not_stuck():
    async def go():
        d, store, *_ = make(["hang"])
        try:
            await d.handle(QueueItem(1, T0))
        except asyncio.TimeoutError:
            pass
        r = row(store)
        assert r["status"] == "pending", "must not be stranded in_progress"
        assert r["last_outcome"] == "timeout"
        assert r["attempts"] == 1, "placed-but-hung call counts as an attempt (policy assumption)"
        assert r["next_attempt_at"] > T0.isoformat(), "retry goes through normal backoff, not immediately"
    asyncio.run(go())


def test_attempt_row_finalised_after_timeout():
    async def go():
        d, store, *_ = make(["hang"])
        try:
            await d.handle(QueueItem(1, T0))
        except asyncio.TimeoutError:
            pass
        (a,) = attempts(store)
        assert a["ended_at"] is not None
        assert a["outcome"] == "timeout"
    asyncio.run(go())


def test_real_mock_vendor_hang_matches_vendor_cdr():
    """Vendor truth vs pacer belief, using the unmodified vendor with hang_rate=1."""
    async def go():
        clock = SimClock(T0, speed=SPEED)      # real-time clock: the vendor's 3600 s sleep really blocks
        tel = MockTelephony(clock, seed=1, hang_rate=1.0)
        d, store, queue, vendor, slots = make([], capacity=1, clock=clock, vendor=tel)
        try:
            await d.handle(QueueItem(1, T0))
        except asyncio.TimeoutError:
            pass
        assert [c.outcome for c in tel.cdrs] == ["hung"]
        assert attempts(store)[0]["outcome"] == "timeout"
        assert slots.free == 1
    asyncio.run(go())


def test_successive_timeouts_do_not_permanently_lose_capacity():
    async def go():
        # 2 channels, 5 hangs in a row, then a normal call that must still get a channel
        d, store, queue, vendor, slots = make(["hang"] * 5 + ["no_answer"], capacity=2, borrowers=6)
        for bid in range(1, 7):
            queue.put_nowait(QueueItem(bid, T0))
        done = await run_workers(d, 2, until=lambda: len(vendor.calls) == 6 and slots.free == 2)
        assert done, f"only {len(vendor.calls)}/6 dials, free slots {slots.free}/2"
        assert all(r["status"] != "in_progress" for r in store.snapshot())
    asyncio.run(go())


# --------------------------------------------------------------------------- other failures

@pytest.mark.parametrize("step", ["no_answer", "503", "429", "hang", "boom"])
def test_every_outcome_path_returns_the_slot(step):
    async def go():
        d, store, queue, vendor, slots = make([step], capacity=1)
        try:
            await d.handle(QueueItem(1, T0))
        except Exception:
            pass
        assert slots.free == 1 and slots.in_use == 0
    asyncio.run(go())


def test_unexpected_exception_during_dial_is_uncertain_not_blindly_retried():
    async def go():
        d, store, queue, vendor, slots = make(["boom"], capacity=1)
        try:
            await d.handle(QueueItem(1, T0))
        except Exception:
            pass
        r = row(store)
        # CP2 policy (stricter than CP1's "retry after backoff"): a delay does not prove the uncertain
        # call ended, so the borrower is quarantined for reconciliation and never auto-redialed.
        assert r["status"] == "quarantined" and r["last_outcome"] == "error"
        assert r["attempts"] == 1, "vendor may have placed the call: count it"
        assert queue.empty(), "must not be re-queued"
        (a,) = attempts(store)
        assert a["outcome"] == "error" and a["ended_at"] is not None
    asyncio.run(go())


def test_failure_before_dial_releases_slot_and_borrower_without_calling_vendor():
    async def go():
        d, store, queue, vendor, slots = make(["no_answer"], capacity=1)

        # CP3: the call-history row is written inside the atomic claim transaction, so the injected
        # "db write failed" moves there (it used to patch the separate insert_attempt() call).
        real = store.db

        class BrokenHistoryInsert:
            def __getattr__(self, n):
                return getattr(real, n)

            def execute(self, sql, *a):
                if sql.lstrip().upper().startswith("INSERT INTO CALL_ATTEMPTS"):
                    raise RuntimeError("db write failed")
                return real.execute(sql, *a)
        store.db = BrokenHistoryInsert()
        try:
            await d.handle(QueueItem(1, T0))
        except Exception:
            pass
        store.db = real
        assert vendor.calls == []
        assert slots.free == 1
        assert row(store)["status"] == "pending", "a call that was never placed must not strand the borrower"
        assert row(store)["attempts"] == 0, "the reserved attempt is rolled back with the claim (CP3)"
    asyncio.run(go())


def test_worker_survives_exception_and_keeps_processing():
    async def go():
        d, store, queue, vendor, slots = make(["boom", "no_answer"], capacity=1, borrowers=2)
        queue.put_nowait(QueueItem(1, T0))
        queue.put_nowait(QueueItem(2, T0))
        done = await run_workers(d, 1, until=lambda: len(vendor.calls) == 2 and slots.free == 1)
        assert done, f"single worker stalled after an exception: {len(vendor.calls)}/2 dials"
    asyncio.run(go())


def test_cancelled_worker_returns_its_slot():
    async def go():
        d, store, queue, vendor, slots = make(["hang"], capacity=1)
        queue.put_nowait(QueueItem(1, T0))
        stop = asyncio.Event()
        task = asyncio.create_task(d.worker(0, stop))
        assert await eventually(lambda: slots.in_use == 1)
        task.cancel()                              # shutdown / sim end while a call is in flight
        await asyncio.gather(task, return_exceptions=True)
        assert slots.free == 1 and slots.in_use == 0
    asyncio.run(go())


# --------------------------------------------------------------------------- SlotPool

def test_double_release_is_rejected_and_never_over_frees():
    async def go():
        pool = SlotPool(2)
        await pool.acquire()
        pool.release()
        with pytest.raises(RuntimeError):
            pool.release()
        assert pool.in_use == 0 and pool.free == 2
    asyncio.run(go())


def test_cancelled_acquire_does_not_consume_a_slot():
    async def go():
        pool = SlotPool(1)
        await pool.acquire()
        waiter = asyncio.create_task(pool.acquire())
        await asyncio.sleep(0.01)
        waiter.cancel()
        await asyncio.gather(waiter, return_exceptions=True)
        pool.release()
        await asyncio.wait_for(pool.acquire(), 1.0)  # capacity fully recoverable
        assert pool.in_use == 1
    asyncio.run(go())
