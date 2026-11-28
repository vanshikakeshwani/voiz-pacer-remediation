"""Dispatcher: workers pull borrowers off the queue and place calls.

A queue item is only a hint ("borrower N may be due"). Whether a call happens is decided at dispatch:

  1. compliance pre-check
  2. local worker slot (SlotPool: this process's in-flight limit, not the licence)
  3. compliance re-check
  4. shared trunk CHANNEL lease (TrunkBudget: licensed channels across all pods) - may wait
  5. atomic DB claim: eligibility + attempt reservation + call_attempts row + fencing token + lease
  6. shared trunk START token (rolling-window rate) - may wait
  7. final compliance gate immediately before contacting the vendor
  8. dial, classify, release channel, record under the fencing token

Calls that were NOT placed (vendor 429, compliance deferral, cancellation before dialing) refund the
reserved attempt in the same transaction that finalises the call_attempts row. A 429 retries only after
a bounded, jittered, growing backoff via the scheduler - never an immediate re-queue.

Channel release: on a known outcome the channel is released exactly once. If the call's fate is unknown
(cancelled mid-dial, unexpected exception) the channel stays counted as busy (`unknown`) until vendor
CDRs are reconciled; a possibly-live carrier leg is never silently reused.

Logs carry only opaque ids (borrower id, attempt id, token) and operational fields - no PII.
"""
import asyncio
import os
import random
from datetime import timedelta
from typing import Optional

from .budget import TrunkBudget
from .clock import SimClock
from .compliance import can_start_call, next_window_start
from .config import PacerConfig
from .logging_utils import get_logger
from .retry import RETRYABLE, next_attempt_at
from .scheduler import QueueItem
from .slots import SlotPool
from .store import Borrower, Store
from .telephony import MockTelephony, RateLimited, TelephonyError

log = get_logger("pacer.dispatcher")


class Dispatcher:
    def __init__(self, store: Store, queue: asyncio.Queue, telephony: MockTelephony,
                 slots: SlotPool, clock: SimClock, cfg: PacerConfig, owner: str = "",
                 budget: Optional[TrunkBudget] = None, rng: Optional[random.Random] = None, lifecycle=None):
        self.store = store
        self.queue = queue
        self.tel = telephony
        self.slots = slots
        self.clock = clock
        self.cfg = cfg
        self.owner = owner or f"pacer-{os.getpid()}"
        self.budget = budget or TrunkBudget(store.db, clock, trunk_id=cfg.trunk_id, channels=cfg.trunk_channels,
                                            starts_limit=cfg.trunk_starts_limit, window_s=cfg.trunk_rate_window_s)
        self.rng = rng or random.Random()
        self.lifecycle = lifecycle            # pacer.lifecycle.Lifecycle; None = always accepting (simulator)

    def _may_start(self, now) -> bool:
        """Compliance window AND not draining. Checked at every gate, so a draining task starts no call."""
        return (self.lifecycle is None or self.lifecycle.accepting) and can_start_call(now, self.cfg)

    async def handle(self, item: QueueItem) -> None:
        bid = item.borrower_id
        if not self._may_start(self.clock.now()):
            log.info("event=skip borrower=%s reason=outside_window_or_draining", bid)
            return  # borrower stays pending; the scheduler re-enqueues it in the next window

        result = None
        async with self.slots.held():
            if not self._may_start(self.clock.now()):
                log.info("event=skip borrower=%s reason=gate_after_slot_wait", bid)
                return
            lease = await self.budget.acquire_channel(self.owner)
            state = {"dialing": False, "unknown": False}
            try:
                result = await self._claim_and_dial(bid, lease, state)
            except asyncio.CancelledError:
                state["unknown"] = state["dialing"]
                raise
            finally:
                if state["unknown"]:
                    self.budget.hold_for_reconciliation(lease)
                    log.warning("event=channel_held_for_reconciliation borrower=%s lease=%s", bid, lease)
                else:
                    self.budget.release_channel(lease)
        if result:
            await self._record(*result)

    async def _claim_and_dial(self, bid: int, lease: int, state: dict):
        now = self.clock.now()
        if not self._may_start(now):
            log.info("event=skip borrower=%s reason=gate_after_channel_wait", bid)
            return None
        claim_until = now + timedelta(seconds=self.cfg.trunk_rate_window_s + self.cfg.dial_timeout_s
                                      + self.cfg.claim_lease_margin_s)
        b = await self.store.claim(bid, self.owner, now, self.cfg.max_attempts_per_day, claim_until)
        if b is None:
            log.info("event=claim_rejected borrower=%s reason=not_claimable", bid)
            return None
        log.info("event=claim_accepted borrower=%s attempt_id=%s attempt_no=%s token=%s",
                 b.id, b.attempt_id, b.attempts, b.claim_token)

        try:
            await self.budget.take_start(lease)
        except asyncio.CancelledError:
            self.store.release_claim_now(b.id, b.claim_token, self.clock.now(), "cancelled_before_dial",
                                         b.attempt_id)
            raise

        if not await self._final_gate(b):
            return None
        if self.lifecycle is not None:
            protected = await self.lifecycle.call_started()   # ECS task protection on BEFORE the vendor is contacted
            if not protected:                                  # required but unavailable: start no new call
                self.lifecycle.call_finished()
                await self.store.release_claim(b.id, b.claim_token, self.clock.now() + timedelta(minutes=5),
                                               "protection_unavailable", b.attempt_id)
                log.error("event=protection_required_failed borrower=%s attempt_id=%s", b.id, b.attempt_id)
                return None
            if not await self._final_gate(b):            # drain may have begun while protection was being set
                self.lifecycle.call_finished()
                return None

        state["dialing"] = True
        log.info("event=call_started borrower=%s attempt_id=%s channels_in_use=%s starts_in_window=%s",
                 b.id, b.attempt_id, self.budget.channels_in_use(), self.budget.starts_in_window())
        try:
            outcome = await self._dial(b)
        finally:
            if self.lifecycle is not None:
                self.lifecycle.call_finished()
        state["dialing"] = False
        state["unknown"] = outcome == "error"
        return b, outcome

    async def _final_gate(self, b: Borrower) -> bool:
        """Immediately before the vendor: window and drain. A refused call gives its attempt back."""
        now = self.clock.now()
        if self.lifecycle is not None and not self.lifecycle.accepting:
            await self.store.release_claim(b.id, b.claim_token, now, "shutdown_before_dial", b.attempt_id)
            log.info("event=shutdown_before_dial borrower=%s attempt_id=%s", b.id, b.attempt_id)
            return False
        if not can_start_call(now, self.cfg):
            await self.store.release_claim(b.id, b.claim_token, next_window_start(now, self.cfg),
                                           "compliance_deferred", b.attempt_id)
            log.info("event=compliance_deferred borrower=%s attempt_id=%s", b.id, b.attempt_id)
            return False
        return True

    async def _dial(self, b: Borrower) -> str:
        try:
            result = await asyncio.wait_for(
                self.tel.dial(b.id, b.phone),
                timeout=self.cfg.dial_timeout_s / self.clock.speed,
            )
            return result.outcome
        except RateLimited:
            return "rate_limited"
        except TelephonyError as e:
            log.warning("event=call_failed borrower=%s attempt_id=%s err=%s", b.id, b.attempt_id, type(e).__name__)
            return "failed"
        except asyncio.TimeoutError:
            # wait_for cancels the vendor coroutine. In the mock that ends the simulated call; with a
            # real carrier the leg may still be up and needs a vendor hang-up/CDR reconciliation.
            log.warning("event=call_timeout borrower=%s attempt_id=%s after_s=%s",
                        b.id, b.attempt_id, self.cfg.dial_timeout_s)
            return "timeout"
        except Exception:
            log.exception("event=call_unknown borrower=%s attempt_id=%s (dial outcome unknown)", b.id, b.attempt_id)
            return "error"

    def _reject_backoff(self, streak: int) -> timedelta:
        base = min(self.cfg.reject_backoff_base_s * (2 ** streak), self.cfg.reject_backoff_max_s)
        return timedelta(seconds=base * self.rng.uniform(0.5, 1.0))

    async def _record(self, b: Borrower, outcome: str) -> None:
        now = self.clock.now()
        if outcome == "rate_limited":            # vendor: NOT placed -> refund, back off, no re-queue
            ok = await self.store.release_claim(b.id, b.claim_token, now + self._reject_backoff(b.reject_streak),
                                                "rate_limited", b.attempt_id, rejected=True)
            log.warning("event=vendor_rejected borrower=%s attempt_id=%s code=429 streak=%s",
                        b.id, b.attempt_id, b.reject_streak + 1)
        elif outcome == "error":
            ok = await self.store.quarantine(b.id, b.claim_token, outcome, b.attempt_id)
            log.warning("event=quarantined borrower=%s attempt_id=%s reason=unknown_outcome", b.id, b.attempt_id)
        else:
            retry = outcome in RETRYABLE and b.attempts < self.cfg.max_attempts_per_day
            at = next_attempt_at(now, b.attempts, self.cfg) if retry else None
            ok = await self.store.complete_claim(b.id, b.claim_token, outcome, at, b.attempt_id)
            log.info("event=call_outcome borrower=%s attempt_id=%s outcome=%s next=%s",
                     b.id, b.attempt_id, outcome, "retry" if retry else "closed")
        if not ok:
            log.warning("event=stale_claim borrower=%s token=%s outcome=%s", b.id, b.claim_token, outcome)

    async def worker(self, wid: int, stop: asyncio.Event) -> None:
        while not stop.is_set():
            try:
                item = await asyncio.wait_for(self.queue.get(), timeout=1.0)
            except asyncio.TimeoutError:
                if self.lifecycle is not None:
                    self.lifecycle.beat("worker")
                continue
            if self.lifecycle is not None:
                self.lifecycle.beat("worker")
            if stop.is_set():                     # drained while waiting: leave the item for another task
                self.queue.put_nowait(item)
                break
            try:
                await self.handle(item)
            except Exception:
                log.exception("event=worker_error worker=%d borrower=%s (unhandled error)", wid, item.borrower_id)
