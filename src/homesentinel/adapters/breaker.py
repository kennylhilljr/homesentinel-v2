"""The circuit breaker as a value: every event returns the next breaker (spec 4.4)."""

from dataclasses import dataclass, replace

from homesentinel.adapters.base import BreakerState

MAX_OPEN_S = 3600


@dataclass(frozen=True)
class Breaker:
    state: BreakerState = BreakerState.CLOSED
    open_until_at: int | None = None  # ms
    open_duration_s: int | None = None  # doubles with every failed trial

    def at(self, now_ms: int) -> "Breaker":
        """Return the breaker at this time: an open one becomes half open when it is due."""
        due = self.open_until_at is None or now_ms >= self.open_until_at
        if self.state is BreakerState.OPEN and due:
            return replace(self, state=BreakerState.HALF_OPEN)
        return self

    def succeeded(self) -> "Breaker":
        """A call succeeded. This closes a half-open breaker, and no other."""
        return Breaker() if self.state is BreakerState.HALF_OPEN else self

    def failed(self, now_ms: int, *, failures: int, threshold: int, open_s: int) -> "Breaker":
        """A call failed, as the n-th in a row (``failures``)."""
        if self.state is BreakerState.HALF_OPEN:
            duration_s = min((self.open_duration_s or open_s) * 2, max(MAX_OPEN_S, open_s))
        elif self.state is BreakerState.CLOSED and failures >= threshold:
            duration_s = open_s
        else:
            return self
        return Breaker(BreakerState.OPEN, now_ms + duration_s * 1000, duration_s)

    def locked(self) -> "Breaker":
        """Stop everything until a reset, which starts again with ``Breaker()``."""
        return Breaker(BreakerState.LOCKED)
