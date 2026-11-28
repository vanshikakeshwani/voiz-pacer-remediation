"""Borrower + call-attempt store.

Production uses Postgres (RDS). The simulator uses SQLite in-memory with an
artificial await on every call to model network round-trips to the DB.
Timestamps are stored as ISO-8601 strings normalised to IST, so string order = time order.

Claiming (Checkpoint 2): the database row is the single source of truth for "who may call this
borrower now". A claim is ONE conditional UPDATE: it succeeds for exactly one caller and, in the
same statement, reserves the attempt (attempts + 1), bumps a fencing token and sets a lease.
Every later write about that call is conditioned on the token, so a stale worker cannot overwrite
a newer owner's state. SQLite runs each statement atomically; in Postgres the same UPDATE ...
WHERE status = 'pending' ... RETURNING is atomic under READ COMMITTED (the WHERE is re-checked on
the locked row), so the guarantee carries over to several pods. A process-local lock is not used.

Statuses: pending | in_progress (claimed) | done (terminal) | quarantined (outcome unknown:
needs reconciliation against vendor CDRs before any new call; never auto-redialed).
"""
import sqlite3
from dataclasses import dataclass
from datetime import datetime
from typing import List, Optional

from .clock import IST, SimClock

DB_ROUNDTRIP_S = 0.02  # sim seconds per query (~20 ms)

SCHEMA = """
CREATE TABLE borrowers (
    id              INTEGER PRIMARY KEY,
    lender_id       TEXT NOT NULL,
    name            TEXT NOT NULL,
    phone           TEXT NOT NULL,
    amount_due      INTEGER NOT NULL,
    status          TEXT NOT NULL DEFAULT 'pending',   -- pending | in_progress | done | quarantined
    attempts        INTEGER NOT NULL DEFAULT 0,
    next_attempt_at TEXT NOT NULL,
    last_outcome    TEXT,
    claim_owner     TEXT,                              -- worker that holds the claim
    claim_token     INTEGER NOT NULL DEFAULT 0,        -- fencing token, +1 per claim
    claim_until     TEXT,                              -- claim lease expiry
    enqueued_until  TEXT,                              -- scheduler enqueue lease (dedup)
    reject_streak   INTEGER NOT NULL DEFAULT 0         -- consecutive vendor 429s (backoff)
);
CREATE TABLE call_attempts (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    borrower_id INTEGER NOT NULL,
    attempt_no  INTEGER NOT NULL,
    started_at  TEXT NOT NULL,
    ended_at    TEXT,
    outcome     TEXT
);
"""

_CLEAR_CLAIM = "claim_owner = NULL, claim_until = NULL, enqueued_until = NULL"
_OWNED = "id = ? AND claim_token = ? AND status = 'in_progress'"


def _ts(dt: datetime) -> str:
    return dt.astimezone(IST).isoformat()


@dataclass
class Borrower:
    id: int
    lender_id: str
    name: str
    phone: str
    amount_due: int
    status: str
    attempts: int
    next_attempt_at: str
    last_outcome: Optional[str]
    claim_owner: Optional[str] = None
    claim_token: int = 0
    claim_until: Optional[str] = None
    enqueued_until: Optional[str] = None
    reject_streak: int = 0
    attempt_id: Optional[int] = None      # not a column: the call_attempts row created by claim()


# call_attempts outcomes that mean "no call was placed": they do not count as an attempt
NOT_PLACED = ("rate_limited", "compliance_deferred", "cancelled_before_dial", "not_dialed", "shutdown_before_dial",
              "protection_unavailable")


class Store:
    def __init__(self, clock: SimClock):
        self.clock = clock
        self.db = sqlite3.connect(":memory:")
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)

    async def _rt(self):
        await self.clock.sleep(DB_ROUNDTRIP_S)

    def _write(self, sql: str, args: tuple) -> int:
        cur = self.db.execute(sql, args)
        self.db.commit()
        return cur.rowcount

    def _owned_txn(self, borrower_sql: str, args: tuple, attempt_id: Optional[int], outcome: str) -> bool:
        """Fenced borrower update + matching call_attempts update, committed together or not at all."""
        try:
            if self.db.execute(borrower_sql, args).rowcount != 1:
                self.db.commit()                   # matched nothing: no change to commit
                return False                       # stale token / already finished: no-op (idempotent)
            if attempt_id is not None:
                self.db.execute("UPDATE call_attempts SET ended_at = ?, outcome = ? WHERE id = ?",
                                (_ts(self.clock.now()), outcome, attempt_id))
            self.db.commit()
            return True
        except BaseException:
            self.db.rollback()
            raise

    # ---- seeding -------------------------------------------------------
    def seed(self, rows: List[dict]) -> None:
        self.db.executemany(
            "INSERT INTO borrowers (id, lender_id, name, phone, amount_due, next_attempt_at)"
            " VALUES (:id, :lender_id, :name, :phone, :amount_due, :next_attempt_at)",
            rows,
        )
        self.db.commit()

    # ---- reads ---------------------------------------------------------
    async def get(self, borrower_id: int) -> Borrower:
        await self._rt()
        row = self.db.execute("SELECT * FROM borrowers WHERE id = ?", (borrower_id,)).fetchone()
        return Borrower(**dict(row))

    async def fetch_due(self, now: datetime, max_attempts: int, limit: int) -> List[Borrower]:
        await self._rt()
        rows = self.db.execute(
            "SELECT * FROM borrowers WHERE status = 'pending' AND next_attempt_at <= ?"
            " AND attempts < ? ORDER BY next_attempt_at, id LIMIT ?",
            (_ts(now), max_attempts, limit),
        ).fetchall()
        return [Borrower(**dict(r)) for r in rows]

    # ---- scheduler: enqueue lease ---------------------------------------
    async def reserve_due(self, now: datetime, max_attempts: int, limit: int, lease_until: datetime) -> List[int]:
        """Atomically pick due borrowers not already enqueued and lease them for enqueueing.

        Concurrent schedulers get disjoint sets. If a queue message is lost the lease simply
        expires and the borrower is picked again. (Postgres: subquery with FOR UPDATE SKIP LOCKED.)
        """
        await self._rt()
        n = _ts(now)
        rows = self.db.execute(
            "UPDATE borrowers SET enqueued_until = ? WHERE id IN ("
            " SELECT id FROM borrowers WHERE status = 'pending' AND next_attempt_at <= ? AND attempts < ?"
            " AND (enqueued_until IS NULL OR enqueued_until <= ?) ORDER BY next_attempt_at, id LIMIT ?)"
            " RETURNING id",
            (_ts(lease_until), n, max_attempts, n, limit),
        ).fetchall()
        self.db.commit()
        return sorted(r[0] for r in rows)

    # ---- dispatcher: claim lifecycle ---------------------------------------
    async def claim(self, borrower_id: int, owner: str, now: datetime, max_attempts: int,
                    lease_until: datetime) -> Optional[Borrower]:
        """Claim the borrower, reserve one attempt and create its call_attempts row, in ONE transaction.

        Returns None if not eligible right now. Eligible = pending (not claimed, not terminal, not
        quarantined), retry time reached, under the cap. The returned Borrower carries `attempt_id`.
        """
        await self._rt()
        try:
            rows = self.db.execute(
                "UPDATE borrowers SET status = 'in_progress', attempts = attempts + 1,"
                " claim_owner = ?, claim_token = claim_token + 1, claim_until = ?, enqueued_until = NULL"
                " WHERE id = ? AND status = 'pending' AND next_attempt_at <= ? AND attempts < ?"
                " RETURNING *",
                (owner, _ts(lease_until), borrower_id, _ts(now), max_attempts),
            ).fetchall()
            if not rows:
                self.db.commit()                   # matched nothing: no change to commit
                return None
            b = Borrower(**dict(rows[0]))
            b.attempt_id = self.db.execute(
                "INSERT INTO call_attempts (borrower_id, attempt_no, started_at) VALUES (?, ?, ?)",
                (b.id, b.attempts, _ts(now))).lastrowid
            self.db.commit()
            return b
        except BaseException:
            self.db.rollback()
            raise

    async def complete_claim(self, borrower_id: int, token: int, outcome: str,
                             retry_at: Optional[datetime], attempt_id: Optional[int] = None) -> bool:
        """Finish an owned claim for a PLACED call: pending at retry_at, or terminal 'done' if None."""
        await self._rt()
        if retry_at is None:
            sql = (f"UPDATE borrowers SET status = 'done', last_outcome = ?, reject_streak = 0, {_CLEAR_CLAIM}"
                   f" WHERE {_OWNED}")
            args = (outcome, borrower_id, token)
        else:
            sql = (f"UPDATE borrowers SET status = 'pending', next_attempt_at = ?, last_outcome = ?,"
                   f" reject_streak = 0, {_CLEAR_CLAIM} WHERE {_OWNED}")
            args = (_ts(retry_at), outcome, borrower_id, token)
        return self._owned_txn(sql, args, attempt_id, outcome)

    def release_claim_now(self, borrower_id: int, token: int, retry_at: datetime, reason: str,
                          attempt_id: Optional[int] = None, rejected: bool = False) -> bool:
        """Give back a claim for a call that was NOT placed and refund the reserved attempt.

        Fenced by the claim token and idempotent (a replay or stale token changes nothing). Synchronous so
        it can run in cleanup during cancellation. `rejected` counts a vendor 429 for backoff.
        """
        return self._owned_txn(
            f"UPDATE borrowers SET status = 'pending', attempts = attempts - 1, next_attempt_at = ?,"
            f" last_outcome = ?, reject_streak = reject_streak + ?, {_CLEAR_CLAIM} WHERE {_OWNED}",
            (_ts(retry_at), reason, 1 if rejected else 0, borrower_id, token), attempt_id, reason)

    async def release_claim(self, borrower_id: int, token: int, retry_at: datetime, reason: str,
                            attempt_id: Optional[int] = None, rejected: bool = False) -> bool:
        await self._rt()
        return self.release_claim_now(borrower_id, token, retry_at, reason, attempt_id, rejected)

    async def quarantine(self, borrower_id: int, token: int, outcome: str, attempt_id: Optional[int] = None) -> bool:
        """Outcome unknown (the vendor may have placed the call): park for reconciliation, never auto-redial."""
        await self._rt()
        return self._owned_txn(
            f"UPDATE borrowers SET status = 'quarantined', last_outcome = ?, claim_until = NULL WHERE {_OWNED}",
            (outcome, borrower_id, token), attempt_id, outcome)

    def quarantine_owned_now(self, owner: str, reason: str) -> int:
        """Shutdown deadline: quarantine every claim this process still holds (calls interrupted mid-flight)."""
        return self._write(
            "UPDATE borrowers SET status = 'quarantined', last_outcome = ?, claim_until = NULL"
            " WHERE status = 'in_progress' AND claim_owner = ?", (reason, owner))

    async def quarantine_expired_claims(self, now: datetime) -> int:
        """Claims whose lease ran out (worker crashed / was killed mid-call) -> quarantined."""
        await self._rt()
        return self._write(
            "UPDATE borrowers SET status = 'quarantined', last_outcome = 'claim_expired', claim_until = NULL"
            " WHERE status = 'in_progress' AND claim_until IS NOT NULL AND claim_until < ?",
            (_ts(now),))

    # ---- attempts audit ---------------------------------------------------
    async def insert_attempt(self, borrower_id: int, attempt_no: int, started_at: datetime) -> int:
        await self._rt()
        cur = self.db.execute(
            "INSERT INTO call_attempts (borrower_id, attempt_no, started_at) VALUES (?, ?, ?)",
            (borrower_id, attempt_no, _ts(started_at)),
        )
        self.db.commit()
        return cur.lastrowid

    async def finish_attempt(self, attempt_id: int, ended_at: datetime, outcome: str) -> None:
        await self._rt()
        self._write("UPDATE call_attempts SET ended_at = ?, outcome = ? WHERE id = ?",
                    (_ts(ended_at), outcome, attempt_id))

    # ---- legacy unfenced writes (kept for compatibility; the dispatcher no longer uses them) ----
    async def mark_in_progress(self, borrower_id: int) -> None:
        await self._rt()
        self._write("UPDATE borrowers SET status = 'in_progress' WHERE id = ?", (borrower_id,))

    async def increment_attempts(self, borrower_id: int) -> int:
        await self._rt()
        self._write("UPDATE borrowers SET attempts = attempts + 1 WHERE id = ?", (borrower_id,))
        return self.db.execute("SELECT attempts FROM borrowers WHERE id = ?", (borrower_id,)).fetchone()[0]

    async def schedule_retry(self, borrower_id: int, at: datetime, outcome: str) -> None:
        await self._rt()
        self._write("UPDATE borrowers SET status = 'pending', next_attempt_at = ?, last_outcome = ? WHERE id = ?",
                    (_ts(at), outcome, borrower_id))

    async def close(self, borrower_id: int, outcome: str) -> None:
        await self._rt()
        self._write("UPDATE borrowers SET status = 'done', last_outcome = ? WHERE id = ?", (outcome, borrower_id))

    # ---- reporting (sync, used by sim only) ----------------------------
    def snapshot(self) -> List[dict]:
        return [dict(r) for r in self.db.execute("SELECT * FROM borrowers").fetchall()]

    def attempts_snapshot(self) -> List[dict]:
        return [dict(r) for r in self.db.execute("SELECT * FROM call_attempts").fetchall()]
