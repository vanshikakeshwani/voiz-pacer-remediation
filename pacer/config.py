"""Runtime configuration for the VOIZ campaign pacer.

Values mirror the production config for Lender A's collections campaign
(lender name anonymised). Override via sim/run_campaign.py CLI flags.
"""
from dataclasses import dataclass, field
from datetime import time


@dataclass
class PacerConfig:
    # --- capacity ---
    max_concurrency: int = 40          # calls this process may have in flight (local SlotPool); NOT the licence
    workers: int = 40                  # dispatcher coroutines
    # shared trunk budget (all pods together): licensed channels and vendor start rate
    trunk_channels: int = 40           # SIP channels licensed on the trunk
    trunk_starts_limit: int = 30       # vendor: 30 starts per rolling 60 s
    trunk_rate_window_s: float = 65.0  # 60 s + 5 s margin for vendor API-latency jitter (see budget.py)
    trunk_id: str = "trunk-1"

    # --- vendor rejections (429) ---
    reject_backoff_base_s: int = 60    # 60, 120, 240 ... s, capped, with 50-100 % jitter
    reject_backoff_max_s: int = 900
    scheduler_replicas: int = 2        # HA: two pacer pods run the scheduler loop

    # --- scheduler ---
    scheduler_tick_s: int = 60         # sim seconds between scheduler ticks
    batch_size: int = 200              # borrowers fetched per tick
    queue_high_watermark: int = 300    # stop enqueueing above this backlog

    enqueue_lease_s: int = 1200        # scheduler won't re-enqueue a borrower for this long (lost-message recovery)

    # --- dialing ---
    dial_timeout_s: int = 600          # hard cap on a single call (setup + conversation)
    claim_lease_margin_s: int = 300    # claim lease = dial_timeout_s + margin; expired claims are quarantined

    # --- compliance (RBI Fair Practices Code / recovery-agent norms) ---
    window_start: time = time(8, 0)    # call initiation allowed in [window_start, window_end) IST
    window_end: time = time(19, 0)
    dial_guard_s: int = 60             # last dial at window_end - guard: covers vendor API latency + clock skew
    max_attempts_per_day: int = 3

    # --- retry ---
    retry_base_minutes: int = 30

    lender_id: str = "LENDER_A"
    extra: dict = field(default_factory=dict)
