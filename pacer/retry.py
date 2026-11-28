"""Retry policy for unanswered / failed calls."""
from datetime import datetime, timedelta

from .config import PacerConfig

# "timeout" (hung INVITE) and "error" (outcome unknown after dialing) are treated as placed-but-
# unresolved: they count as an attempt and retry only after the normal backoff.
RETRYABLE = {"no_answer", "busy", "failed", "callback", "timeout", "error"}
TERMINAL = {"ptp", "refused"}


def next_attempt_at(now: datetime, attempts_so_far: int, cfg: PacerConfig) -> datetime:
    """Linear backoff: 30m, 60m, 90m ..."""
    return now + timedelta(minutes=cfg.retry_base_minutes * max(attempts_so_far, 1))
