import time

import pytest

from homesentinel.timeutil import SYSTEM_CLOCK, ManualClock, from_rfc3339, to_rfc3339


@pytest.mark.parametrize(
    ("ms", "text"),
    [
        (0, "1970-01-01T00:00:00.000Z"),
        (-1, "1969-12-31T23:59:59.999Z"),
        (1_792_332_180_000, "2026-10-18T14:03:00.000Z"),
        (1_792_332_180_007, "2026-10-18T14:03:00.007Z"),
        (253_402_300_799_999, "9999-12-31T23:59:59.999Z"),
    ],
)
def test_rfc3339_round_trip(ms: int, text: str) -> None:
    assert to_rfc3339(ms) == text
    assert from_rfc3339(text) == ms


@pytest.mark.parametrize(
    "text",
    [
        "2026-10-18T14:03:00Z",
        "2026-10-18t14:03:00z",
        "2026-10-18T16:03:00+02:00",
        "2026-10-18T08:33:00.0-05:30",
        "2026-10-18T14:03:00.000999999Z",
    ],
)
def test_other_rfc3339_forms_are_read(text: str) -> None:
    assert from_rfc3339(text) == 1_792_332_180_000


@pytest.mark.parametrize(
    "text",
    [
        "",
        "2026-10-18",
        "2026-10-18T14:03:00",  # no offset
        "2026-10-18 14:03:00Z",
        "20261018T140300Z",
        "2026-13-18T14:03:00Z",
        "2026-10-18T14:03:00Z\n",
    ],
)
def test_anything_else_is_refused(text: str) -> None:
    with pytest.raises(ValueError):
        from_rfc3339(text)


def test_manual_clock_moves_only_when_told() -> None:
    clock = ManualClock(5)
    assert clock.now_ms() == clock.now_ms() == 5
    clock.advance(10)
    assert clock.now_ms() == 15
    clock.set(3)
    assert clock.now_ms() == 3


def test_system_clock_returns_epoch_milliseconds() -> None:
    before = time.time_ns() // 1_000_000
    assert before <= SYSTEM_CLOCK.now_ms() <= time.time_ns() // 1_000_000
