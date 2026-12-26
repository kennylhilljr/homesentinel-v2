"""Exponential backoff with jitter (spec 4.3)."""

import math
from typing import Protocol

_MAX_DOUBLINGS = 32  # far beyond any maximum, and still a small number


class RandomSource(Protocol):
    """The part of ``random.Random`` that the backoff needs."""

    def uniform(self, a: float, b: float, /) -> float: ...


def minimum_backoff_ms(base_s: int, max_s: int) -> int:
    """Return the shortest time between a failure and the next attempt (NFR-5.61)."""
    return min(base_s, max_s) * 1000


def backoff_delay_ms(
    failures: int, *, base_s: int, max_s: int, random: RandomSource, hint_s: float | None = None
) -> int:
    """Return the delay after the n-th consecutive failure, n being at least 1.

    ``hint_s`` is the wait that a vendor asked for. It can only make the delay longer.
    """
    ceiling_s = min(max_s, base_s * 2 ** min(failures - 1, _MAX_DOUBLINGS))
    delay = max(minimum_backoff_ms(base_s, max_s), int(random.uniform(0, ceiling_s) * 1000))
    if hint_s is not None and math.isfinite(hint_s):
        delay = max(delay, math.ceil(hint_s * 1000))
    return delay
