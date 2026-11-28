"""Concurrency slots: one slot == one SIP channel on the trunk.

Process-local only. In production several ECS tasks share one trunk, so this pool
cannot be the trunk-wide limit on its own (see PHASE1_INVESTIGATION.md §5.2).
"""
import asyncio
from contextlib import asynccontextmanager


class SlotPool:
    def __init__(self, capacity: int):
        self.capacity = capacity
        self.in_use = 0
        self._sem = asyncio.Semaphore(capacity)

    @property
    def free(self) -> int:
        return self.capacity - self.in_use

    async def acquire(self) -> None:
        # Semaphore.acquire is cancellation-safe: a cancelled waiter never takes a slot.
        await self._sem.acquire()
        self.in_use += 1

    def release(self) -> None:
        if self.in_use <= 0:
            raise RuntimeError("SlotPool.release() without a matching acquire()")
        self.in_use -= 1
        self._sem.release()

    @asynccontextmanager
    async def held(self):
        """Hold one slot for the body; released exactly once on return, error or cancellation."""
        await self.acquire()
        try:
            yield
        finally:
            self.release()
