"""Alerts (spec 5.3). The lifecycle, events and notifications arrive with M1-08."""

import sqlite3
from dataclasses import dataclass

from homesentinel.db.writer import WriteOp, WriteResult
from homesentinel.ids import IdPrefix, new_id
from homesentinel.timeutil import SYSTEM_CLOCK, Clock


@dataclass(frozen=True)
class RaisedAlert:
    """The active alert after a raise."""

    alert_id: str
    created: bool  # False when an active alert with the same key took the recurrence
    occurrences: int


def raise_alert(
    *,
    type: str,
    severity: str,
    dedupe_key: str,
    title: str,
    detail: str = "",
    subject_kind: str | None = None,
    subject_id: str | None = None,
    device_id: str | None = None,
    clock: Clock = SYSTEM_CLOCK,
) -> WriteOp[RaisedAlert]:
    """Return an op that opens an alert, or counts a recurrence on the active one.

    ``dedupe_key`` is ``<type>:<subject>``, for example ``integration_failure:deco``. A recurrence
    replaces ``detail``, the latest evidence (events FR-10.6), and leaves the status, severity,
    title and seen flag alone. ``title`` and ``detail`` must not contain secrets.
    """

    def op(conn: sqlite3.Connection) -> WriteResult[RaisedAlert]:
        now = clock.now_ms()
        new_alert_id = new_id(IdPrefix.ALERT, clock)
        # The conflict target is the partial unique index ux_alerts_active_dedupe.
        [(alert_id, occurrences)] = conn.execute(
            "INSERT INTO alerts (alert_id, type, severity, status, dedupe_key, subject_kind,"
            " subject_id, device_id, title, detail, first_raised_at, last_raised_at, updated_at)"
            " VALUES (?, ?, ?, 'open', ?, ?, ?, ?, ?, ?, ?, ?, ?)"
            " ON CONFLICT (dedupe_key) WHERE status IN ('open','acknowledged','snoozed')"
            " DO UPDATE SET occurrences = occurrences + 1, detail = excluded.detail,"
            " last_raised_at = excluded.last_raised_at, updated_at = excluded.updated_at"
            " RETURNING alert_id, occurrences",
            (
                new_alert_id,
                type,
                severity,
                dedupe_key,
                subject_kind,
                subject_id,
                device_id,
                title,
                detail,
                now,
                now,
                now,
            ),
        ).fetchall()
        return WriteResult(RaisedAlert(alert_id, alert_id == new_alert_id, occurrences))

    return op
