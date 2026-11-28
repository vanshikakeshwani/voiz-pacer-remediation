"""Shared trunk budget: licensed channels + rolling-window call-start rate, coordinated in the database.

Why the database: every pacer task (ECS pod) already shares it, and the limits belong to the trunk,
not to a process. Two tables:

  trunk_channel_leases(id, trunk_id, holder, state, acquired_at, released_at)
      state: active   -> a call may be using the channel
             unknown  -> the call's fate is unknown (cancelled mid-dial / unexpected error); still
                         counted as busy until reconciled against vendor CDRs (never auto-reclaimed)
             released -> free
  trunk_starts(id, trunk_id, started_at, lease_id)          -- one row per call start we allowed

Each check-and-take is one short write transaction (SQLite: BEGIN IMMEDIATE = database write lock).
No transaction is held while waiting or while talking to the vendor. Waiting is event-driven for
releases in this process plus a bounded poll for releases by other processes; rate waits sleep
exactly until the oldest start leaves the window (no busy loop).

Rate margin: the vendor counts a start at ITS time, after the API round-trip, and still counts a start
exactly 60 s old (telephony.py pops only when age > 60 s). If our record time precedes the vendor's by a
delay that varies by at most J seconds, limiting starts within any (60 + J)-second window (inclusive)
keeps the vendor's 60-second count within the limit. Default window 65 s => J up to 5 s (measured API
RTT here: ~0.15 s nominal, ~1-2 sim-s calibrated harness). Cost: 30/65 s = 27.7 starts/min (-7.7 %),
which is not the binding constraint at 40 channels (~19 starts/min needed).

PostgreSQL (production) equivalent:
  * same tables; take `pg_advisory_xact_lock(hashtext(trunk_id))` instead of BEGIN IMMEDIATE (or 40 slot
    rows claimed with SELECT ... FOR UPDATE SKIP LOCKED);
  * use the database clock (`clock_timestamp()`) for started_at so pod clock skew does not matter;
  * holder = task ARN + heartbeat column; a reaper moves leases of dead tasks to `unknown` (not `released`)
    so a possibly-live carrier leg is reconciled before its channel is reused.
SQLite + coroutine tests demonstrate the protocol; they do not prove multi-pod behaviour on AWS.
"""
import asyncio
from collections import deque
from datetime import datetime, timedelta
from typing import List, Optional

from .clock import IST, SimClock

DB_ROUNDTRIP_S = 0.02

SCHEMA = """
CREATE TABLE IF NOT EXISTS trunk_channel_leases (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    trunk_id    TEXT NOT NULL,
    holder      TEXT NOT NULL,
    state       TEXT NOT NULL,
    acquired_at TEXT NOT NULL,
    released_at TEXT
);
CREATE INDEX IF NOT EXISTS ix_leases_busy ON trunk_channel_leases (trunk_id, state);
CREATE TABLE IF NOT EXISTS trunk_starts (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    trunk_id   TEXT NOT NULL,
    started_at TEXT NOT NULL,
    lease_id   INTEGER
);
CREATE INDEX IF NOT EXISTS ix_starts ON trunk_starts (trunk_id, started_at);
"""


def _ts(dt: datetime) -> str:
    return dt.astimezone(IST).isoformat()


class TrunkBudget:
    def __init__(self, db, clock: SimClock, trunk_id: str = "trunk-1", channels: int = 40,
                 starts_limit: int = 30, window_s: float = 65.0, poll_s: float = 15.0):
        self.db = db
        self.clock = clock
        self.trunk_id = trunk_id
        self.channels = channels
        self.starts_limit = starts_limit
        self.window_s = window_s
        self.poll_s = poll_s                   # fallback re-check for releases made by other processes
        self._waiters: deque = deque()         # FIFO of local waiters; one release wakes ONE waiter
        self.db.executescript(SCHEMA)

    # ---- transactions -------------------------------------------------------
    def _txn(self, fn):
        if self.db.in_transaction:             # shared connection already inside a transaction: nest
            self.db.execute("SAVEPOINT trunk_budget")
            try:
                out = fn()
                self.db.execute("RELEASE SAVEPOINT trunk_budget")
                return out
            except BaseException:
                self.db.execute("ROLLBACK TO SAVEPOINT trunk_budget")
                self.db.execute("RELEASE SAVEPOINT trunk_budget")
                raise
        self.db.execute("BEGIN IMMEDIATE")
        try:
            out = fn()
            self.db.commit()
            return out
        except BaseException:
            self.db.rollback()
            raise

    # ---- channels -----------------------------------------------------------
    def channels_in_use(self) -> int:
        return self.db.execute(
            "SELECT COUNT(*) FROM trunk_channel_leases WHERE trunk_id = ? AND state IN ('active', 'unknown')",
            (self.trunk_id,)).fetchone()[0]

    def try_acquire_channel(self, holder: str) -> Optional[int]:
        def take():
            if self.channels_in_use() >= self.channels:
                return None
            cur = self.db.execute(
                "INSERT INTO trunk_channel_leases (trunk_id, holder, state, acquired_at) VALUES (?, ?, 'active', ?)",
                (self.trunk_id, holder, _ts(self.clock.now())))
            return cur.lastrowid
        return self._txn(take)

    def _wake_one(self) -> None:
        while self._waiters:
            f = self._waiters.popleft()
            if not f.done():
                f.set_result(True)
                return

    def wake_all(self) -> None:
        """Wake every local channel waiter (e.g. on drain) so it re-checks its gates."""
        while self._waiters:
            f = self._waiters.popleft()
            if not f.done():
                f.set_result(True)

    async def acquire_channel(self, holder: str) -> int:
        """Wait for a free licensed channel. FIFO, one wake-up per release (no thundering herd)."""
        loop = asyncio.get_running_loop()
        while True:
            fut = loop.create_future()
            self._waiters.append(fut)          # register before trying: a release in between is not lost
            lease, leaving = None, False
            try:
                await self.clock.sleep(DB_ROUNDTRIP_S)
                lease = self.try_acquire_channel(holder)
                if lease is not None:
                    leaving = True
                    return lease
                try:
                    await asyncio.wait_for(fut, timeout=self.poll_s / self.clock.speed)
                except asyncio.TimeoutError:
                    pass                       # fallback poll: releases by other processes
            except BaseException:
                leaving = True
                raise
            finally:
                if fut in self._waiters:
                    self._waiters.remove(fut)
                elif leaving and fut.done() and not fut.cancelled():
                    self._wake_one()           # we were woken but are leaving: pass the wake-up on

    def _set_state(self, lease_id: int, new: str, old: str) -> bool:
        def upd():
            return self.db.execute(
                "UPDATE trunk_channel_leases SET state = ?, released_at = ? WHERE id = ? AND state = ?",
                (new, _ts(self.clock.now()) if new == "released" else None, lease_id, old)).rowcount == 1
        ok = self._txn(upd)
        if ok and new == "released":
            self._wake_one()
        return ok

    def release_channel(self, lease_id: int) -> bool:
        """Synchronous on purpose (safe inside `finally` during cancellation). True exactly once."""
        return self._set_state(lease_id, "released", "active")

    def hold_for_reconciliation(self, lease_id: int) -> bool:
        return self._set_state(lease_id, "unknown", "active")

    def unknown_leases(self) -> List[int]:
        return [r[0] for r in self.db.execute(
            "SELECT id FROM trunk_channel_leases WHERE trunk_id = ? AND state = 'unknown'", (self.trunk_id,))]

    def reconcile_release(self, lease_id: int) -> bool:
        """Operator/reconciler action once vendor CDRs show the call has ended."""
        return self._set_state(lease_id, "released", "unknown")

    # ---- call-start rate -----------------------------------------------------
    def starts_in_window(self) -> int:
        since = _ts(self.clock.now() - timedelta(seconds=self.window_s))
        return self.db.execute("SELECT COUNT(*) FROM trunk_starts WHERE trunk_id = ? AND started_at >= ?",
                               (self.trunk_id, since)).fetchone()[0]

    def start_times(self) -> List[datetime]:
        return [datetime.fromisoformat(r[0]) for r in self.db.execute(
            "SELECT started_at FROM trunk_starts WHERE trunk_id = ? ORDER BY started_at", (self.trunk_id,))]

    def try_take_start(self, lease_id: Optional[int] = None) -> float:
        """Record a start and return 0, or return the seconds to wait before the next start is allowed."""
        def take():
            now = self.clock.now()
            since = _ts(now - timedelta(seconds=self.window_s))      # inclusive: matches the vendor's rule
            rows = self.db.execute(
                "SELECT started_at FROM trunk_starts WHERE trunk_id = ? AND started_at >= ?"
                " ORDER BY started_at LIMIT ?", (self.trunk_id, since, self.starts_limit)).fetchall()
            if len(rows) < self.starts_limit:
                self.db.execute("INSERT INTO trunk_starts (trunk_id, started_at, lease_id) VALUES (?, ?, ?)",
                                (self.trunk_id, _ts(now), lease_id))
                self.db.execute("DELETE FROM trunk_starts WHERE trunk_id = ? AND started_at < ?",
                                (self.trunk_id, _ts(now - timedelta(days=1))))   # keep 1 day for audit
                return 0.0
            oldest = datetime.fromisoformat(rows[0][0])
            return max((oldest + timedelta(seconds=self.window_s) - now).total_seconds(), 0.0) + 0.001
        return self._txn(take)

    async def take_start(self, lease_id: Optional[int] = None) -> None:
        while True:
            await self.clock.sleep(DB_ROUNDTRIP_S)
            wait = self.try_take_start(lease_id)
            if wait == 0:
                return
            await self.clock.sleep(wait)
