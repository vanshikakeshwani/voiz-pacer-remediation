"""Dispatcher: workers pull borrowers off the queue and place calls.

Lifecycle of one item (Checkpoint 1):
  1. take a channel slot      -> released exactly once (SlotPool.held), even on error/cancel
  2. begin the attempt in DB  -> if this fails the vendor was never contacted: borrower back to pending
  3. dial (bounded by dial_timeout_s) and classify the outcome; nothing escapes except cancellation
  4. give the channel back, then record the outcome and schedule retry/close

Outcome classes:
  * confirmed rejection : RateLimited (vendor docs: a 429 is NOT placed)
  * placed, known result: CallResult.outcome, or "failed" (503: placed but failed)
  * placed, uncertain   : "timeout" (hung INVITE; vendor CDR exists) and "error" (unexpected
                          exception after the request may have reached the vendor). Both count as
                          an attempt and go through the normal retry backoff, never an immediate redial.

Known gaps handled by later checkpoints: no atomic claim (duplicates), no dial-time compliance
gate, 429 still burns an attempt, PII in log lines.
"""
import asyncio
import logging

from .clock import SimClock
from .config import PacerConfig
from .retry import RETRYABLE, next_attempt_at
from .scheduler import QueueItem
from .slots import SlotPool
from .store import Borrower, Store
from .telephony import MockTelephony, RateLimited, TelephonyError

log = logging.getLogger("pacer.dispatcher")


class Dispatcher:
    def __init__(self, store: Store, queue: asyncio.Queue, telephony: MockTelephony,
                 slots: SlotPool, clock: SimClock, cfg: PacerConfig):
        self.store = store
        self.queue = queue
        self.tel = telephony
        self.slots = slots
        self.clock = clock
        self.cfg = cfg

    async def handle(self, item: QueueItem) -> None:
        b = await self.store.get(item.borrower_id)
        if b.status == "in_progress":
            return  # another worker already has this borrower

        async with self.slots.held():
            try:
                attempt_no, attempt_id = await self._begin_attempt(b)
            except Exception:
                await self._release_undialed(b.id)
                raise
            outcome = await self._dial(b, attempt_id)
        # channel is free again before the bookkeeping round-trips (as in the original)
        await self._record(b, attempt_no, attempt_id, outcome)

    async def _begin_attempt(self, b: Borrower):
        await self.store.mark_in_progress(b.id)
        attempt_no = await self.store.increment_attempts(b.id)
        attempt_id = await self.store.insert_attempt(b.id, attempt_no, self.clock.now())
        log.info("dialing borrower=%s name=%s phone=%s due=INR %s attempt=%d",
                 b.id, b.name, b.phone, b.amount_due, attempt_no)
        return attempt_no, attempt_id

    async def _release_undialed(self, borrower_id: int) -> None:
        """The vendor was never called: put the borrower back instead of stranding it in_progress.

        attempts may already have been incremented (over-count, the compliance-safe direction);
        exact attempt accounting is a later checkpoint.
        """
        at = next_attempt_at(self.clock.now(), 1, self.cfg)
        await self.store.schedule_retry(borrower_id, at, "not_dialed")

    async def _dial(self, b: Borrower, attempt_id: int) -> str:
        try:
            result = await asyncio.wait_for(
                self.tel.dial(b.id, b.phone),
                timeout=self.cfg.dial_timeout_s / self.clock.speed,
            )
            return result.outcome
        except RateLimited:
            return "rate_limited"
        except TelephonyError as e:
            log.warning("dial failed borrower=%s phone=%s err=%s", b.id, b.phone, e)
            return "failed"
        except asyncio.TimeoutError:
            # wait_for cancels the vendor coroutine. In the mock that ends the simulated call; with a
            # real carrier the leg may still be up and needs a vendor hang-up/CDR reconciliation.
            log.warning("call timed out borrower=%s attempt_id=%s after %ss",
                        b.id, attempt_id, self.cfg.dial_timeout_s)
            return "timeout"
        except Exception:
            log.exception("dial outcome unknown borrower=%s attempt_id=%s", b.id, attempt_id)
            return "error"

    async def _record(self, b: Borrower, attempt_no: int, attempt_id: int, outcome: str) -> None:
        now = self.clock.now()
        if outcome == "rate_limited":
            await self.store.finish_attempt(attempt_id, now, "rate_limited")
            await self.store.schedule_retry(b.id, now, "rate_limited")
            await self.queue.put(QueueItem(b.id, now))
            return
        await self.store.finish_attempt(attempt_id, now, outcome)
        await self._after_call(b.id, attempt_no, outcome)
        if outcome not in ("failed", "timeout", "error"):
            log.info("call ended borrower=%s phone=%s outcome=%s", b.id, b.phone, outcome)

    async def _after_call(self, borrower_id: int, attempt_no: int, outcome: str) -> None:
        if outcome in RETRYABLE and attempt_no < self.cfg.max_attempts_per_day:
            at = next_attempt_at(self.clock.now(), attempt_no, self.cfg)
            await self.store.schedule_retry(borrower_id, at, outcome)
        else:
            await self.store.close(borrower_id, outcome)

    async def worker(self, wid: int, stop: asyncio.Event) -> None:
        while not stop.is_set():
            try:
                item = await asyncio.wait_for(self.queue.get(), timeout=1.0)
            except asyncio.TimeoutError:
                continue
            try:
                await self.handle(item)
            except Exception:
                log.exception("worker %d: unhandled error for borrower %s", wid, item.borrower_id)
