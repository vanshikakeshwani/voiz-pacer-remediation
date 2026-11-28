"""Logging: PII-free, key=value events, stdout for CloudWatch, optional file for the simulator harness.

Policy: application code logs only opaque identifiers (internal borrower id, attempt id, claim token)
and operational fields. Names, phone numbers, amounts due, credentials and vendor payloads are never
passed to the logger. As defence in depth, a redaction filter scrubs phone-number-like digit runs from
every message and formatted traceback (exception messages can carry data we did not choose to log).
Names and amounts cannot be detected reliably by pattern, so the primary control is not logging them.
"""
import logging
import os
import re
import sys
from typing import Optional

# Indian mobile numbers with optional +91 / 0 prefix and common separators.
_PHONE = re.compile(r"(?<!\d)(?:\+?91[\s-]?|0)?[6-9](?:[\s-]?\d){9}(?!\d)")
_FORMAT = "%(levelname)s %(name)s %(message)s"


def redact(text: str) -> str:
    return _PHONE.sub("[REDACTED]", text)


class RedactFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        if getattr(record, "_redacted", False):
            return True
        record.msg = redact(record.getMessage())
        record.args = None
        if record.exc_info and not record.exc_text:
            record.exc_text = logging.Formatter().formatException(record.exc_info)
        if record.exc_text:
            record.exc_text = redact(record.exc_text)
        record._redacted = True
        return True


_FILTER = RedactFilter()


def get_logger(name: str) -> logging.Logger:
    """Module logger with redaction applied at the source (covers any handler, incl. test capture)."""
    log = logging.getLogger(name)
    if _FILTER not in log.filters:
        log.addFilter(_FILTER)
    return log


def setup_logging(path: Optional[str] = "logs/pacer.log", stdout: bool = False) -> logging.Logger:
    """Configure the 'pacer' logger.

    path   : file the simulator harness reads (truncated per run, as before); None to disable.
    stdout : one event per line on stdout, collected by the awslogs driver in ECS.
    """
    logger = logging.getLogger("pacer")
    logger.handlers.clear()
    logger.setLevel(logging.INFO)
    handlers = []
    if path:
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        handlers.append(logging.FileHandler(path, mode="w"))
    if stdout:
        handlers.append(logging.StreamHandler(sys.stdout))
    for h in handlers:
        h.setFormatter(logging.Formatter(_FORMAT))
        h.addFilter(_FILTER)                 # also covers loggers created without get_logger()
        logger.addHandler(h)
    logger.propagate = False
    return logger
