"""Budgets over a sliding hour (spec 4.2).

Logins are counted in the database, by the storage of the runner, so that a restart cannot reset
them. Requests are counted here, in memory.
"""

from collections import deque

WINDOW_MS = 3_600_000


class RequestBudget:
    """The outbound requests of one integration."""

    def __init__(self) -> None:
        self._sent: deque[int] = deque()

    def used(self, now_ms: int) -> int:
        """Return the number of requests in the hour that ends now."""
        while self._sent and self._sent[0] <= now_ms - WINDOW_MS:
            self._sent.popleft()
        return len(self._sent)

    def take(self, now_ms: int, *, limit: int) -> bool:
        """Count one request, or return False if the budget is used up."""
        if self.used(now_ms) >= limit:
            return False
        self._sent.append(now_ms)
        return True
