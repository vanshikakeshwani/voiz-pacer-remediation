"""Scheduler: finds borrowers who are due and pushes them onto the dial queue.

Runs as N replicas (one per pacer pod) for high availability.
"""
import asyncio
from dataclasses import dataclass
from datetime import datetime, timedelta

from .clock import SimClock
from .compliance import can_start_call
from .config import PacerConfig
from .logging_utils import get_logger
from .store import Store

log = get_logger("pacer.scheduler")


@dataclass
class QueueItem:
    borrower_id: int
    enqueued_at: datetime


class Scheduler:
    def __init__(self, name: str, store: Store, queue: asyncio.Queue, clock: SimClock, cfg: PacerConfig):
        self.name = name
        self.store = store
        self.queue = queue
        self.clock = clock
        self.cfg = cfg

    async def tick(self) -> int:
        now = self.clock.now()
        expired = await self.store.quarantine_expired_claims(now)
        if expired:
            log.warning("event=claims_quarantined scheduler=%s count=%d reason=lease_expired", self.name, expired)
        if not can_start_call(now, self.cfg):
            return 0
        if self.queue.qsize() >= self.cfg.queue_high_watermark:
            return 0
        # Enqueue lease: replicas get disjoint batches and items still in the queue are not re-added.
        # Correctness does not depend on this (the dispatcher's claim does); it removes queue waste.
        lease = now + timedelta(seconds=self.cfg.enqueue_lease_s)
        due = await self.store.reserve_due(now, self.cfg.max_attempts_per_day, self.cfg.batch_size, lease)
        for bid in due:
            await self.queue.put(QueueItem(bid, now))
        if due:
            log.info("event=enqueued scheduler=%s count=%d queue=%d", self.name, len(due), self.queue.qsize())
        return len(due)

    async def run(self, stop: asyncio.Event, lifecycle=None) -> None:
        while not stop.is_set():
            try:
                await self.tick()
            except Exception:
                log.exception("event=scheduler_error scheduler=%s", self.name)
            if lifecycle is not None:
                lifecycle.beat("scheduler")
            try:                                  # wake immediately on drain instead of finishing the tick sleep
                await asyncio.wait_for(stop.wait(), timeout=self.cfg.scheduler_tick_s / self.clock.speed)
            except asyncio.TimeoutError:
                pass
