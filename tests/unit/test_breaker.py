"""The rules of the breaker, the backoff and the request budget (spec 4.2 to 4.4)."""

from random import Random

import pytest

from homesentinel.adapters.backoff import backoff_delay_ms
from homesentinel.adapters.base import BreakerState
from homesentinel.adapters.breaker import Breaker
from homesentinel.adapters.budget import WINDOW_MS, RequestBudget

CLOSED = Breaker()
LOCKED = CLOSED.locked()


def _fail(breaker: Breaker, failures: int, now: int = 0) -> Breaker:
    return breaker.failed(now, failures=failures, threshold=5, open_s=300)


def test_opens_at_the_threshold() -> None:
    assert _fail(CLOSED, 4) == CLOSED
    assert _fail(CLOSED, 5, now=1000) == Breaker(BreakerState.OPEN, 301_000, 300)


def test_an_open_breaker_admits_a_trial_only_when_due() -> None:
    opened = _fail(CLOSED, 5)
    assert opened.at(299_999) is opened
    assert opened.at(300_000).state is BreakerState.HALF_OPEN


def test_a_failed_trial_doubles_the_open_time_up_to_an_hour() -> None:
    breaker = _fail(CLOSED, 5)
    durations = []
    now = 0
    for failures in range(6, 12):
        assert breaker.open_until_at is not None
        now = breaker.open_until_at
        breaker = _fail(breaker.at(now), failures, now)
        durations.append(breaker.open_duration_s)
        assert breaker.open_until_at == now + (breaker.open_duration_s or 0) * 1000
    assert durations == [600, 1200, 2400, 3600, 3600, 3600]


def test_an_open_time_above_an_hour_is_kept() -> None:
    opened = CLOSED.failed(0, failures=1, threshold=1, open_s=7200)
    assert opened.open_duration_s == 7200
    trial = opened.at(7_200_000)
    assert trial.failed(0, failures=2, threshold=1, open_s=7200).open_duration_s == 7200


def test_a_successful_trial_closes_and_forgets_the_open_time() -> None:
    assert _fail(CLOSED, 5).at(300_000).succeeded() == CLOSED


def test_only_a_trial_closes_an_open_breaker() -> None:
    opened = _fail(CLOSED, 5)
    assert opened.succeeded() is opened
    assert _fail(opened, 6, now=5) is opened


def test_locked_never_opens_on_its_own() -> None:
    assert LOCKED.state is BreakerState.LOCKED
    assert LOCKED.at(10**15) is LOCKED
    assert LOCKED.succeeded() is LOCKED
    assert _fail(LOCKED, 100) is LOCKED


@pytest.mark.at("AT-MESH-37", "AT-PLAT-62")
def test_backoff_stays_between_the_minimum_and_the_doubling_ceiling() -> None:
    random = Random(1)  # noqa: S311
    for failures in range(1, 200):
        ceiling = min(1800, 30 * 2 ** (failures - 1))
        for _ in range(20):
            delay = backoff_delay_ms(failures, base_s=30, max_s=1800, random=random)
            assert 30_000 <= delay <= ceiling * 1000


def test_backoff_jitter_covers_the_range() -> None:
    random = Random(1)  # noqa: S311
    delays = [backoff_delay_ms(5, base_s=5, max_s=900, random=random) for _ in range(500)]
    assert min(delays) == 5000
    assert max(delays) > 75_000


def test_backoff_never_exceeds_a_maximum_below_the_base() -> None:
    assert backoff_delay_ms(3, base_s=60, max_s=10, random=Random(1)) == 10_000  # noqa: S311


@pytest.mark.parametrize(
    ("hint", "expected"),
    [(None, 5000), (2, 5000), (90, 90_000), (-1, 5000), (float("inf"), 5000), (float("nan"), 5000)],
)
def test_a_server_hint_can_only_lengthen_the_backoff(hint: float | None, expected: int) -> None:
    random = Random(1)  # noqa: S311
    assert backoff_delay_ms(1, base_s=5, max_s=900, random=random, hint_s=hint) == expected


def test_the_request_budget_slides() -> None:
    budget = RequestBudget()
    assert budget.take(0, limit=2)
    assert budget.take(1000, limit=2)
    assert not budget.take(WINDOW_MS - 1, limit=2)
    assert budget.used(WINDOW_MS - 1) == 2
    assert budget.take(WINDOW_MS, limit=2)
    assert not budget.take(WINDOW_MS, limit=2)


def test_a_budget_of_zero_refuses_everything() -> None:
    assert not RequestBudget().take(0, limit=0)
