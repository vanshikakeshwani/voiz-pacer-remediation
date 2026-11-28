"""Scheduler: finds borrowers who are due and pushes them onto the dial queue.

Runs as N replicas (one per pacer pod) for high availability.
"""
import asyncio
import logging
from dataclasses import dataclass
from datetime import datetime, timedelta

from .clock import SimClock
from .compliance import can_start_call
from .config import PacerConfig
from .store import Store

log = logging.getLogger("pacer.scheduler")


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
            log.warning("%s quarantined %d expired claims (outcome unknown, needs reconciliation)",
                        self.name, expired)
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
            log.info("%s enqueued %d borrowers (queue=%d)", self.name, len(due), self.queue.qsize())
        return len(due)

    async def run(self, stop: asyncio.Event) -> None:
        while not stop.is_set():
            try:
                await self.tick()
            except Exception:
                log.exception("%s tick failed", self.name)
            await self.clock.sleep(self.cfg.scheduler_tick_s)
