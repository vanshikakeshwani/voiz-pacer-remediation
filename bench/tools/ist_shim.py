# Environment shim (NOT part of the repo): this Windows host has no IANA tz database
# and no 'tzdata' package. Asia/Kolkata is a fixed UTC+05:30 zone with no DST, so a
# fixed-offset tzinfo is behaviourally equivalent for this codebase.
import zoneinfo
from datetime import timezone, timedelta
_real = zoneinfo.ZoneInfo
class _ZI:
    def __new__(cls, key):
        if key == "Asia/Kolkata":
            return timezone(timedelta(hours=5, minutes=30), "IST")
        return _real(key)
zoneinfo.ZoneInfo = _ZI
