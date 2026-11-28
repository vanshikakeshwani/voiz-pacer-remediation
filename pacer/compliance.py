"""Compliance rules for outbound collections calls.

Policy (assumption, to be confirmed by the lender's compliance team): the RBI 08:00-19:00 rule
governs call *initiation*. A call may start at any instant in [08:00, 19:00) IST and may finish after
19:00. This matches how sim/report.py audits CDRs (by start time).

All checks convert to IST explicitly, so they do not depend on the host's local timezone.
Naive datetimes are rejected rather than guessed.
"""
from datetime import datetime, timedelta

from .clock import IST
from .config import PacerConfig


def _ist(now: datetime) -> datetime:
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("compliance checks need a timezone-aware datetime")
    return now.astimezone(IST)


def _window(local: datetime, cfg: PacerConfig):
    start = local.replace(hour=cfg.window_start.hour, minute=cfg.window_start.minute, second=0, microsecond=0)
    end = local.replace(hour=cfg.window_end.hour, minute=cfg.window_end.minute, second=0, microsecond=0)
    return start, end


def within_calling_window(now: datetime, cfg: PacerConfig) -> bool:
    """True iff `now` lies in [window_start, window_end) IST (end exclusive, minutes respected)."""
    local = _ist(now)
    start, end = _window(local, cfg)
    return start <= local < end


def can_start_call(now: datetime, cfg: PacerConfig) -> bool:
    """Dispatch-time gate: the vendor stamps the call start after its API round-trip, so the call must
    still be inside the window `dial_guard_s` from now."""
    local = _ist(now)
    start, end = _window(local, cfg)
    return start <= local and local + timedelta(seconds=cfg.dial_guard_s) < end


def next_window_start(now: datetime, cfg: PacerConfig) -> datetime:
    """Earliest permitted start at or after `now` (today's opening if still ahead, else tomorrow's)."""
    local = _ist(now)
    start, _ = _window(local, cfg)
    return start if local < start else start + timedelta(days=1)


def attempts_remaining(attempts_today: int, cfg: PacerConfig) -> bool:
    return attempts_today < cfg.max_attempts_per_day
