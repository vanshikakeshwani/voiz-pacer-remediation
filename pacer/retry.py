"""Retry policy for unanswered / failed calls."""
from datetime import datetime, timedelta

from .config import PacerConfig

# "timeout" (hung INVITE, never got a final carrier response) counts as an attempt and retries after
# the normal backoff. "error" (outcome unknown) is NOT retryable: the dispatcher quarantines it (CP2).
RETRYABLE = {"no_answer", "busy", "failed", "callback", "timeout"}
TERMINAL = {"ptp", "refused"}


def next_attempt_at(now: datetime, attempts_so_far: int, cfg: PacerConfig) -> datetime:
    """Linear backoff: 30m, 60m, 90m ..."""
    return now + timedelta(minutes=cfg.retry_base_minutes * max(attempts_so_far, 1))
