"""Raising alerts (spec 5.3, events FR-10.6)."""

import sqlite3
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest

from homesentinel.db.connection import open_read_only, open_read_write
from homesentinel.db.migrate import migrate
from homesentinel.db.repos.alerts import RaisedAlert, raise_alert
from homesentinel.db.writer import Writer
from homesentinel.ids import IdPrefix, is_id
from homesentinel.timeutil import ManualClock


@pytest.fixture
def path(tmp_path: Path) -> Path:
    path = tmp_path / "hs.db"
    with closing(open_read_write(path)) as conn:
        migrate(conn, tmp_path / "backups")
    return path


@pytest.fixture
def writer(path: Path) -> Iterator[Writer]:
    writer = Writer(path)
    writer.start()
    yield writer
    writer.drain()


@pytest.fixture
def clock() -> ManualClock:
    return ManualClock(1000)


def _raise(writer: Writer, clock: ManualClock, **fields: Any) -> RaisedAlert:
    values: dict[str, Any] = {
        "type": "integration_failure",
        "severity": "warning",
        "dedupe_key": "integration_failure:deco",
        "title": "Deco is failing",
    }
    return writer.submit(raise_alert(**(values | fields), clock=clock)).result()


def _rows(path: Path) -> list[dict[str, Any]]:
    with closing(open_read_only(path)) as conn:
        return [dict(row) for row in conn.execute("SELECT * FROM alerts ORDER BY rowid")]


def test_the_first_raise_inserts_an_open_alert(
    path: Path, writer: Writer, clock: ManualClock
) -> None:
    raised = _raise(
        writer,
        clock,
        detail="timeout",
        subject_kind="integration",
        subject_id="deco",
        device_id="dev_x",
    )
    assert is_id(raised.alert_id, IdPrefix.ALERT)
    assert (raised.created, raised.occurrences) == (True, 1)
    assert _rows(path) == [
        {
            "alert_id": raised.alert_id,
            "type": "integration_failure",
            "severity": "warning",
            "status": "open",
            "dedupe_key": "integration_failure:deco",
            "subject_kind": "integration",
            "subject_id": "deco",
            "device_id": "dev_x",
            "title": "Deco is failing",
            "detail": "timeout",
            "raised_event_id": None,
            "first_raised_at": 1000,
            "last_raised_at": 1000,
            "occurrences": 1,
            "seen_at": None,
            "acknowledged_at": None,
            "snoozed_until": None,
            "dismissed_at": None,
            "resolved_at": None,
            "updated_at": 1000,
        }
    ]


@pytest.mark.parametrize("status", ["open", "acknowledged", "snoozed"])
def test_ten_raises_keep_one_active_alert(
    path: Path, writer: Writer, clock: ManualClock, status: str
) -> None:
    first = _raise(writer, clock, detail="first")
    with closing(open_read_write(path)) as conn:
        conn.execute("UPDATE alerts SET status = ?, seen_at = 1500", (status,))
    for n in range(2, 11):
        clock.set(n * 1000)
        again = _raise(writer, clock, detail=f"failure {n}")
        assert again == RaisedAlert(alert_id=first.alert_id, created=False, occurrences=n)
    [row] = _rows(path)
    assert (row["occurrences"], row["status"], row["seen_at"]) == (10, status, 1500)
    assert (row["first_raised_at"], row["last_raised_at"], row["updated_at"]) == (
        1000,
        10_000,
        10_000,
    )
    assert row["detail"] == "failure 10"


def test_another_key_gets_its_own_alert(path: Path, writer: Writer, clock: ManualClock) -> None:
    _raise(writer, clock)
    assert _raise(writer, clock, dedupe_key="integration_failure:router").created
    assert len(_rows(path)) == 2


@pytest.mark.parametrize("status", ["dismissed", "resolved"])
def test_a_closed_alert_does_not_take_the_recurrence(
    path: Path, writer: Writer, clock: ManualClock, status: str
) -> None:
    _raise(writer, clock)
    with closing(open_read_write(path)) as conn:
        conn.execute("UPDATE alerts SET status = ?", (status,))
    assert _raise(writer, clock).created
    assert [(row["status"], row["occurrences"]) for row in _rows(path)] == [
        (status, 1),
        ("open", 1),
    ]


@pytest.mark.parametrize("field", ["type", "severity"])
def test_a_value_outside_the_schema_is_refused(
    path: Path, writer: Writer, clock: ManualClock, field: str
) -> None:
    with pytest.raises(sqlite3.IntegrityError):
        _raise(writer, clock, **{field: "nonsense"})
    assert _rows(path) == []
