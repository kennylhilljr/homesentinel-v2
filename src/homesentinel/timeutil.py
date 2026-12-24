"""Millisecond timestamps, RFC 3339 text and an injectable clock."""

import re
import time
from datetime import UTC, datetime, timedelta
from typing import Protocol

_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
_MILLISECOND = timedelta(milliseconds=1)
_RFC3339 = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(\.[0-9]+)?(Z|[+-][0-9]{2}:[0-9]{2})"
)


class Clock(Protocol):
    """Source of the current time, passed in so that tests can control it."""

    def now_ms(self) -> int:
        """Return milliseconds since the Unix epoch (UTC)."""
        ...


class SystemClock:
    """The real clock."""

    def now_ms(self) -> int:
        return time.time_ns() // 1_000_000


class ManualClock:
    """A clock that moves only when told to."""

    def __init__(self, now_ms: int = 0) -> None:
        self._now_ms = now_ms

    def now_ms(self) -> int:
        return self._now_ms

    def set(self, now_ms: int) -> None:
        self._now_ms = now_ms

    def advance(self, ms: int) -> None:
        self._now_ms += ms


SYSTEM_CLOCK = SystemClock()


def to_rfc3339(ms: int) -> str:
    """Render epoch milliseconds in UTC, for example ``2026-10-18T14:03:00.000Z``."""
    moment = _EPOCH + ms * _MILLISECOND
    return moment.replace(tzinfo=None).isoformat(timespec="milliseconds") + "Z"


def from_rfc3339(text: str) -> int:
    """Parse an RFC 3339 timestamp to epoch milliseconds, dropping any finer precision.

    Raises ``ValueError`` for anything else, including a timestamp without a UTC offset.
    """
    normalized = text.upper()
    if not _RFC3339.fullmatch(normalized):
        raise ValueError(f"not an RFC 3339 timestamp: {text!r}")
    return (datetime.fromisoformat(normalized) - _EPOCH) // _MILLISECOND
