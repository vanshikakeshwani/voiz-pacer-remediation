"""Dispatcher: workers pull borrowers off the queue and place calls.

A queue item is only a hint ("borrower N may be due"). Whether a call happens is decided by the
database claim at dispatch time, so duplicate, stale or redelivered items are harmless.

Lifecycle of one item:
  1. compliance pre-check (cheap; avoids taking a channel for an item that cannot be dialed)
  2. take a channel slot (released exactly once: SlotPool.held)
  3. re-check compliance (we may have waited for the slot across the cutoff)
  4. atomic claim in the DB: eligible + reserves the attempt + fencing token + lease
  5. final compliance gate immediately before contacting the vendor; if it fails the claim is
     released and the attempt refunded (a call prevented by compliance consumes no attempt)
  6. dial, classify the outcome, give the channel back, record the outcome under the fencing token

Outcome classes:
  * confirmed rejection : RateLimited (429 = not placed). Unchanged for now (still counts; CP3).
  * placed, known result: vendor outcome, or "failed" (503 placed-but-failed) -> retry / close
  * hung INVITE         : "timeout" -> retry after backoff (vendor docs: no final response from the
                          carrier, i.e. never connected). Production must also send a vendor hang-up.
  * unknown             : "error" (unexpected exception after the request may have reached the
                          vendor) -> QUARANTINED, never auto-redialed; needs CDR reconciliation.
"""
import asyncio
import logging
import os
from datetime import timedelta

from .clock import SimClock
from .compliance import can_start_call, next_window_start
from .config import PacerConfig
from .retry import RETRYABLE, next_attempt_at
from .scheduler import QueueItem
from .slots import SlotPool
from .store import Borrower, Store
from .telephony import MockTelephony, RateLimited, TelephonyError

log = logging.getLogger("pacer.dispatcher")


class Dispatcher:
    def __init__(self, store: Store, queue: asyncio.Queue, telephony: MockTelephony,
                 slots: SlotPool, clock: SimClock, cfg: PacerConfig, owner: str = ""):
        self.store = store
        self.queue = queue
        self.tel = telephony
        self.slots = slots
        self.clock = clock
        self.cfg = cfg
        self.owner = owner or f"pacer-{os.getpid()}"

    async def handle(self, item: QueueItem) -> None:
        if not can_start_call(self.clock.now(), self.cfg):
            log.info("skip borrower=%s reason=outside_window", item.borrower_id)
            return  # borrower stays pending; the scheduler re-enqueues it in the next window

        async with self.slots.held():
            now = self.clock.now()
            if not can_start_call(now, self.cfg):
                log.info("skip borrower=%s reason=outside_window_after_slot_wait", item.borrower_id)
                return
            lease = now + timedelta(seconds=self.cfg.dial_timeout_s + self.cfg.claim_lease_margin_s)
            b = await self.store.claim(item.borrower_id, self.owner, now, self.cfg.max_attempts_per_day, lease)
            if b is None:
                log.info("skip borrower=%s reason=not_claimable", item.borrower_id)
                return  # stale/duplicate item: already claimed, done, quarantined, not due or at cap

            try:
                attempt_id = await self.store.insert_attempt(b.id, b.attempts, self.clock.now())
            except Exception:
                await self.store.release_claim(b.id, b.claim_token, now + timedelta(
                    minutes=self.cfg.retry_base_minutes), "not_dialed")
                raise

            now = self.clock.now()
            if not can_start_call(now, self.cfg):          # final gate, right before the vendor
                await self.store.finish_attempt(attempt_id, now, "compliance_deferred")
                await self.store.release_claim(b.id, b.claim_token, next_window_start(now, self.cfg),
                                               "compliance_deferred")
                log.info("skip borrower=%s reason=outside_window_at_dial", b.id)
                return

            log.info("dialing borrower=%s name=%s phone=%s due=INR %s attempt=%d",
                     b.id, b.name, b.phone, b.amount_due, b.attempts)
            outcome = await self._dial(b, attempt_id)
        # channel is free again before the bookkeeping round-trips
        await self._record(b, attempt_id, outcome)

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

    async def _record(self, b: Borrower, attempt_id: int, outcome: str) -> None:
        now = self.clock.now()
        await self.store.finish_attempt(attempt_id, now, outcome)
        if outcome == "rate_limited":
            ok = await self.store.complete_claim(b.id, b.claim_token, outcome, now)
            if ok:
                await self.queue.put(QueueItem(b.id, now))
        elif outcome == "error":
            ok = await self.store.quarantine(b.id, b.claim_token, outcome)
        else:
            retry = outcome in RETRYABLE and b.attempts < self.cfg.max_attempts_per_day
            at = next_attempt_at(now, b.attempts, self.cfg) if retry else None
            ok = await self.store.complete_claim(b.id, b.claim_token, outcome, at)
            if outcome not in ("failed", "timeout"):
                log.info("call ended borrower=%s phone=%s outcome=%s", b.id, b.phone, outcome)
        if not ok:
            log.warning("stale claim: result not written borrower=%s token=%s outcome=%s",
                        b.id, b.claim_token, outcome)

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
