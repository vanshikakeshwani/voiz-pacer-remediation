"""Targeted reproductions against the ORIGINAL pacer code (read-only use of repo modules).

Run from the repo root:  python <scratch>/shim/repro.py
Each scenario prints vendor-truth (CDRs) next to pacer-belief (DB).
"""
import asyncio
import logging
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import ist_shim  # noqa: F401
sys.path.insert(0, os.getcwd())

from datetime import datetime  # noqa: E402

from pacer.clock import IST, SimClock  # noqa: E402
from pacer.config import PacerConfig  # noqa: E402
from pacer.dispatcher import Dispatcher  # noqa: E402
from pacer.scheduler import QueueItem, Scheduler  # noqa: E402
from pacer.slots import SlotPool  # noqa: E402
from pacer.store import Store  # noqa: E402
from pacer.telephony import MockTelephony, RateLimited  # noqa: E402

logging.getLogger("pacer").addHandler(logging.NullHandler())
logging.getLogger("pacer").propagate = False


def seed(store, n, start):
    store.seed([{"id": i, "lender_id": "L", "name": "Test User", "phone": "0000000000",
                 "amount_due": 1, "next_attempt_at": start.isoformat()} for i in range(1, n + 1)])


def world(start, hang_rate=0.0, cap=40, seed_=7):
    clock = SimClock(start, speed=1200)
    store = Store(clock)
    q = asyncio.Queue()
    tel = MockTelephony(clock, seed=seed_, hang_rate=hang_rate)
    slots = SlotPool(cap)
    cfg = PacerConfig(max_concurrency=cap)
    return clock, store, q, tel, slots, cfg, Dispatcher(store, q, tel, slots, clock, cfg)


async def s1_duplicate_items():
    # Same borrower enqueued twice (what 2 scheduler replicas do), processed sequentially.
    clock, store, q, tel, slots, cfg, d = world(datetime(2026, 11, 24, 10, 0, tzinfo=IST))
    seed(store, 1, clock.now())
    await d.handle(QueueItem(1, clock.now()))
    await d.handle(QueueItem(1, clock.now()))
    b = store.snapshot()[0]
    print(f"S1 stale duplicate item: vendor CDRs={len(tel.cdrs)} outcomes={[c.outcome for c in tel.cdrs]} "
          f"db.status={b['status']} db.attempts={b['attempts']}")


async def s2_concurrent_duplicate():
    clock, store, q, tel, slots, cfg, d = world(datetime(2026, 11, 24, 10, 0, tzinfo=IST))
    seed(store, 1, clock.now())
    await asyncio.gather(d.handle(QueueItem(1, clock.now())), d.handle(QueueItem(1, clock.now())))
    print(f"S2 concurrent duplicate items: vendor CDRs={len(tel.cdrs)}")


async def s3_two_schedulers():
    clock, store, q, tel, slots, cfg, d = world(datetime(2026, 11, 24, 10, 0, tzinfo=IST))
    seed(store, 50, clock.now())
    a = Scheduler("a", store, q, clock, cfg)
    b = Scheduler("b", store, q, clock, cfg)
    await asyncio.gather(a.tick(), b.tick())
    ids = []
    while not q.empty():
        ids.append(q.get_nowait().borrower_id)
    print(f"S3 two scheduler ticks on 50 due borrowers: queue items={len(ids)} unique={len(set(ids))}")


async def s4_hang_leaks_slot():
    clock, store, q, tel, slots, cfg, d = world(datetime(2026, 11, 24, 10, 0, tzinfo=IST), hang_rate=1.0, cap=2)
    seed(store, 1, clock.now())
    exc = None
    try:
        await d.handle(QueueItem(1, clock.now()))
    except BaseException as e:  # worker() would catch and log this
        exc = type(e).__name__
    b = store.snapshot()[0]
    att = store.attempts_snapshot()[0]
    print(f"S4 hung call: exception={exc} slots.free={slots.free}/2 db.status={b['status']} "
          f"attempt.outcome={att['outcome']} attempt.ended_at={att['ended_at']} vendor={tel.cdrs[0].outcome}")


async def s5_rate_limit_burns_attempts():
    clock, store, q, tel, slots, cfg, d = world(datetime(2026, 11, 24, 10, 0, tzinfo=IST))
    seed(store, 1, clock.now())
    from datetime import timedelta
    # trunk saturated: 30 starts stamped in the near future so they stay inside the rolling window
    tel._starts.extend([clock.now() + timedelta(hours=1)] * 30)
    for _ in range(3):
        await d.handle(QueueItem(1, clock.now()))
    b = store.snapshot()[0]
    print(f"S5 three 429s: vendor CDRs={len(tel.cdrs)} vendor_429s={tel.rate_limited} db.attempts={b['attempts']} "
          f"requeued_items={q.qsize()} eligible_by_scheduler={b['attempts'] < cfg.max_attempts_per_day}")


async def s6_out_of_window_dispatch():
    # Item enqueued at 18:59, dispatched at 21:00 (backlog). Dispatcher has no window check.
    clock, store, q, tel, slots, cfg, d = world(datetime(2026, 11, 24, 21, 0, tzinfo=IST))
    seed(store, 1, clock.now())
    await d.handle(QueueItem(1, datetime(2026, 11, 24, 18, 59, tzinfo=IST)))
    print(f"S6 stale item dispatched at 21:00: vendor CDRs={len(tel.cdrs)} "
          f"started={[c.started_at.strftime('%H:%M') for c in tel.cdrs]}")


async def s7_ptp_then_redial():
    # Find a seed whose first call is a PTP, then process a stale duplicate.
    for sd in range(1, 200):
        clock, store, q, tel, slots, cfg, d = world(datetime(2026, 11, 24, 10, 0, tzinfo=IST), seed_=sd)
        seed(store, 1, clock.now())
        await d.handle(QueueItem(1, clock.now()))
        if tel.cdrs[0].outcome == "ptp":
            await d.handle(QueueItem(1, clock.now()))
            print(f"S7 (telephony seed {sd}) PTP then stale item: vendor outcomes={[c.outcome for c in tel.cdrs]}")
            return


async def main():
    for s in (s1_duplicate_items, s2_concurrent_duplicate, s3_two_schedulers, s4_hang_leaks_slot,
              s5_rate_limit_burns_attempts, s6_out_of_window_dispatch, s7_ptp_then_redial):
        await s()


asyncio.run(main())
