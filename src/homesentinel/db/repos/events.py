"""Reading stored events: the listing of spec 6.5 and the replay of spec 6.7.

The writer inserts the rows. Rows with ``imported = 1`` can be listed but are never replayed.
"""

import json
import sqlite3
from dataclasses import dataclass

from homesentinel.db.writer import CommittedEvent

REPLAY_WINDOW_MS = 24 * 3600 * 1000
REPLAY_WINDOW_EVENTS = 10_000

_COLUMNS = (
    "id, type, occurred_at, severity, subject_kind, subject_id, device_id, payload_json,"
    " evidence_json"
)


@dataclass(frozen=True, kw_only=True)
class EventFilter:
    """The filters of ``GET /events``; None means any."""

    type: str | None = None  # exact, or a prefix that ends in `*`
    device_id: str | None = None
    subject_kind: str | None = None
    subject_id: str | None = None
    since: int | None = None  # ms, inclusive
    until: int | None = None  # ms, exclusive
    after_id: int | None = None


def _event(row: sqlite3.Row) -> CommittedEvent:
    evidence = row["evidence_json"]
    return CommittedEvent(
        id=row["id"],
        type=row["type"],
        occurred_at=row["occurred_at"],
        severity=row["severity"],
        subject_kind=row["subject_kind"],
        subject_id=row["subject_id"],
        device_id=row["device_id"],
        payload=json.loads(row["payload_json"]),
        evidence=None if evidence is None else json.loads(evidence),
    )


def list_events(
    conn: sqlite3.Connection,
    wanted: EventFilter,
    *,
    before: tuple[int, int] | None = None,
    limit: int,
) -> list[CommittedEvent]:
    """Return events, the latest first. ``before`` is the time and id of the last one seen."""
    where: list[str] = []
    values: list[str | int] = []

    def require(condition: str, *given: str | int) -> None:
        where.append(condition)
        values.extend(given)

    if wanted.type is not None and wanted.type.endswith("*"):
        if prefix := wanted.type[:-1]:
            # A range, so that the index on the type serves it.
            require("type >= ? AND type < ?", prefix, prefix[:-1] + chr(ord(prefix[-1]) + 1))
    elif wanted.type is not None:
        require("type = ?", wanted.type)
    for column, value in (
        ("device_id = ?", wanted.device_id),
        ("subject_kind = ?", wanted.subject_kind),
        ("subject_id = ?", wanted.subject_id),
        ("occurred_at >= ?", wanted.since),
        ("occurred_at < ?", wanted.until),
        ("id > ?", wanted.after_id),
    ):
        if value is not None:
            require(column, value)
    if before is not None:
        require("(occurred_at, id) < (?, ?)", *before)
    clause = f" WHERE {' AND '.join(where)}" if where else ""
    rows = conn.execute(
        # Only fixed text is joined; every value is a parameter.
        f"SELECT {_COLUMNS} FROM events{clause} ORDER BY occurred_at DESC, id DESC LIMIT ?",  # noqa: S608
        (*values, limit),
    ).fetchall()
    return [_event(row) for row in rows]


def replay_window(conn: sqlite3.Connection, now_ms: int) -> tuple[int, int] | None:
    """Return the oldest and the newest id of the replay window, or None if nothing is stored.

    The window holds the last 24 hours or the latest 10,000 events, whichever reaches back further.
    """
    newest = conn.execute("SELECT MAX(id) FROM events WHERE imported = 0").fetchone()[0]
    if newest is None:
        return None
    by_age = conn.execute(
        "SELECT MIN(id) FROM events WHERE imported = 0 AND occurred_at >= ?",
        (now_ms - REPLAY_WINDOW_MS,),
    ).fetchone()[0]
    by_count = conn.execute(
        "SELECT MIN(id) FROM (SELECT id FROM events WHERE imported = 0 ORDER BY id DESC LIMIT ?)",
        (REPLAY_WINDOW_EVENTS,),
    ).fetchone()[0]
    return min(by_count, newest if by_age is None else by_age), newest


def replay(conn: sqlite3.Connection, after_id: int, limit: int) -> list[CommittedEvent]:
    """Return the next stored events after an id, in id order."""
    rows = conn.execute(
        f"SELECT {_COLUMNS} FROM events WHERE id > ? AND imported = 0 ORDER BY id LIMIT ?",  # noqa: S608
        (after_id, limit),
    ).fetchall()
    return [_event(row) for row in rows]
