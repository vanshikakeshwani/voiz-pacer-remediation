"""Shared deterministic test doubles (not a test module)."""
import asyncio
from datetime import datetime, timedelta

from pacer.clock import IST, SimClock
from pacer.config import PacerConfig
from pacer.dispatcher import Dispatcher
from pacer.slots import SlotPool
from pacer.store import Store
from pacer.telephony import CallResult, RateLimited, TelephonyError

T0 = datetime(2026, 11, 24, 10, 0, tzinfo=IST)
SPEED = 10_000.0          # dial_timeout 600 sim-s -> 60 ms real


def ist(h, m=0, s=0, day=24):
    return datetime(2026, 11, day, h, m, s, tzinfo=IST)


class ManualClock(SimClock):
    """now() moves only when code under test sleeps (or the test calls set()).

    real_sleep=True makes sleeps also take real time (s / speed) so a test can observe or cancel a waiter.
    """

    def __init__(self, start=T0, speed=SPEED, real_sleep=False):
        super().__init__(start, speed)
        self._now = start
        self.real_sleep = real_sleep

    def now(self):
        return self._now

    def set(self, dt):
        self._now = dt

    async def sleep(self, sim_seconds):
        s = max(sim_seconds, 0)
        await asyncio.sleep(s / self.speed if self.real_sleep else 0)
        self._now += timedelta(seconds=s)


class ScriptedVendor:
    """Same dial() contract as MockTelephony; one scripted step per call."""

    def __init__(self, script):
        self.script = list(script)
        self.calls = []

    async def dial(self, borrower_id, phone):
        self.calls.append(borrower_id)
        step = self.script.pop(0) if self.script else "no_answer"
        if step == "hang":
            await asyncio.Event().wait()
        if step == "slow":                      # a call that takes ~0.2 s of real time, then ends normally
            await asyncio.sleep(0.2)
            step = "no_answer"
        if step == "429":
            raise RateLimited("429 Too Many Requests")
        if step == "503":
            raise TelephonyError("503 carrier unavailable")
        if step == "boom":
            raise RuntimeError("unexpected client bug after the request was sent")
        if step == "boom_pii":
            raise RuntimeError(f"callee {phone} rejected by carrier")
        return CallResult(step, 30.0)


def make(script=(), capacity=2, borrowers=1, clock=None, vendor=None, next_at=None,
         name="Test Borrower", phone="0000000000", amount=1, **cfg):
    clock = clock or ManualClock()
    store = Store(clock)
    store.seed([{"id": i, "lender_id": "TEST", "name": name, "phone": phone,
                 "amount_due": amount, "next_attempt_at": (next_at or clock.now()).isoformat()}
                for i in range(1, borrowers + 1)])
    queue = asyncio.Queue()
    vendor = vendor or ScriptedVendor(script)
    slots = SlotPool(capacity)
    d = Dispatcher(store, queue, vendor, slots, clock, PacerConfig(max_concurrency=capacity, **cfg))
    return d, store, queue, vendor, slots


def row(store, bid=1):
    return next(r for r in store.snapshot() if r["id"] == bid)


def attempts(store, bid=1):
    return [a for a in store.attempts_snapshot() if a["borrower_id"] == bid]


async def eventually(cond, timeout=5.0):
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
