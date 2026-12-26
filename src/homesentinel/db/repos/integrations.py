"""Integration health, its log and the login ledger (spec 4.2, 4.4 and 5.3)."""

import asyncio
import sqlite3

from homesentinel.adapters.base import BreakerState, HealthState
from homesentinel.adapters.breaker import Breaker
from homesentinel.adapters.runner import HealthRecord, LoginOutcome
from homesentinel.db.connection import ReadPool
from homesentinel.db.repos.alerts import RaisedAlert, raise_alert
from homesentinel.db.writer import PendingEvent, WriteOp, Writer, WriteResult
from homesentinel.timeutil import SYSTEM_CLOCK, Clock

_BAD = (HealthState.FAILING, HealthState.AUTH_FAILED)


def save_health(record: HealthRecord, clock: Clock = SYSTEM_CLOCK) -> WriteOp[None]:
    """Return an op that stores the record and reports what changed since the stored one.

    A change of the state or the breaker is logged and gives ``integration.health_changed``.
    Entering ``locked`` raises an alert. ``capabilities_json`` is left alone.
    """

    def op(conn: sqlite3.Connection) -> WriteResult[None]:
        now = clock.now_ms()
        # The stored row, not the memory of the caller: a lost write is made up for by the next.
        old = conn.execute(
            "SELECT state, breaker FROM integration_health WHERE integration = ?",
            (record.integration,),
        ).fetchone()
        before = tuple(old) if old else (HealthState.UNKNOWN.value, BreakerState.CLOSED.value)
        breaker = record.breaker
        after = (record.state.value, breaker.state.value)
        conn.execute(
            "INSERT INTO integration_health (integration, enabled, state, breaker, open_until_at,"
            " open_duration_s, next_attempt_at, consecutive_failures, consecutive_auth_failures,"
            " last_success_at, last_failure_at, last_error_code, last_error, updated_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
            " ON CONFLICT (integration) DO UPDATE SET enabled = excluded.enabled,"
            " state = excluded.state, breaker = excluded.breaker,"
            " open_until_at = excluded.open_until_at, open_duration_s = excluded.open_duration_s,"
            " next_attempt_at = excluded.next_attempt_at,"
            " consecutive_failures = excluded.consecutive_failures,"
            " consecutive_auth_failures = excluded.consecutive_auth_failures,"
            " last_success_at = excluded.last_success_at,"
            " last_failure_at = excluded.last_failure_at,"
            " last_error_code = excluded.last_error_code, last_error = excluded.last_error,"
            " updated_at = excluded.updated_at",
            (
                record.integration,
                int(record.enabled),
                *after,
                breaker.open_until_at,
                breaker.open_duration_s,
                record.next_attempt_at,
                record.consecutive_failures,
                record.consecutive_auth_failures,
                record.last_success_at,
                record.last_failure_at,
                record.last_error_code,
                record.last_error,
                now,
            ),
        )
        if before == after:
            return WriteResult(None)
        conn.execute(
            "INSERT INTO integration_health_log (integration, from_state, to_state, from_breaker,"
            " to_breaker, reason, at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                record.integration,
                before[0],
                after[0],
                before[1],
                after[1],
                record.last_error_code,
                now,
            ),
        )
        entered_bad = record.state in _BAD and before[0] != after[0]
        event = PendingEvent(
            type="integration.health_changed",
            occurred_at=now,
            severity="warning" if entered_bad else "info",
            subject_kind="integration",
            subject_id=record.integration,
            payload={
                "integration": record.integration,
                "from_state": before[0],
                "to_state": after[0],
                "from_breaker": before[1],
                "to_breaker": after[1],
                "error_code": record.last_error_code,
            },
        )
        events = [event]
        if breaker.state is BreakerState.LOCKED and before[1] != after[1]:
            events += _raise_lock_alert(record, clock)(conn).events
        return WriteResult(None, events)

    return op


def _raise_lock_alert(record: HealthRecord, clock: Clock) -> WriteOp[RaisedAlert]:
    mismatch = record.last_error_code == "host_key_mismatch"
    kind = "host_key_mismatch" if mismatch else "integration_auth_locked"
    title = "the host key has changed" if mismatch else "logins are blocked"
    return raise_alert(
        type=kind,
        severity="critical",
        dedupe_key=f"{kind}:{record.integration}",
        title=f"{record.integration}: {title}",
        detail=record.last_error or "",
        subject_kind="integration",
        subject_id=record.integration,
        clock=clock,
    )


def reserve_login(
    integration: str, *, now_ms: int, window_ms: int, limit: int
) -> WriteOp[int | None]:
    """Return an op that adds an attempt to the ledger and gives its id, or None if over budget.

    Count and insert share a transaction. A refused login leaves no row, because it would use up
    the budget of the next hour without any login.
    """

    def op(conn: sqlite3.Connection) -> WriteResult[int | None]:
        if _count_logins(conn, integration, now_ms, window_ms) >= limit:
            return WriteResult(None)
        cursor = conn.execute(
            "INSERT INTO adapter_login_attempts (integration, attempted_at) VALUES (?, ?)",
            (integration, now_ms),
        )
        return WriteResult(cursor.lastrowid)

    return op


def finish_login(attempt_id: int, outcome: LoginOutcome) -> WriteOp[None]:
    def op(conn: sqlite3.Connection) -> WriteResult[None]:
        conn.execute(
            "UPDATE adapter_login_attempts SET outcome = ? WHERE id = ?", (outcome, attempt_id)
        )
        return WriteResult(None)

    return op


def _count_logins(conn: sqlite3.Connection, integration: str, now_ms: int, window_ms: int) -> int:
    # Without an upper bound, so that a clock that was set back frees no budget.
    [(count,)] = conn.execute(
        "SELECT COUNT(*) FROM adapter_login_attempts WHERE integration = ? AND attempted_at > ?",
        (integration, now_ms - window_ms),
    ).fetchall()
    return int(count)


class SqlIntegrationStorage:
    """The ``IntegrationStorage`` of the adapter runner."""

    def __init__(self, writer: Writer, pool: ReadPool, clock: Clock = SYSTEM_CLOCK) -> None:
        self._writer = writer
        self._pool = pool
        self._clock = clock

    async def load_health(self, integration: str) -> HealthRecord | None:
        return await asyncio.to_thread(self._load_health, integration)

    async def save_health(self, record: HealthRecord) -> None:
        await self._writer.write(save_health(record, self._clock), name="save_health")

    async def reserve_login(
        self, integration: str, *, now_ms: int, window_ms: int, limit: int
    ) -> int | None:
        op = reserve_login(integration, now_ms=now_ms, window_ms=window_ms, limit=limit)
        return await self._writer.write(op, name="reserve_login")

    async def finish_login(self, attempt_id: int, outcome: LoginOutcome) -> None:
        await self._writer.write(finish_login(attempt_id, outcome), name="finish_login")

    async def count_logins(self, integration: str, *, now_ms: int, window_ms: int) -> int:
        def read() -> int:
            with self._pool.connection() as conn:
                return _count_logins(conn, integration, now_ms, window_ms)

        return await asyncio.to_thread(read)

    def _load_health(self, integration: str) -> HealthRecord | None:
        with self._pool.connection() as conn:
            row = conn.execute(
                "SELECT * FROM integration_health WHERE integration = ?", (integration,)
            ).fetchone()
        if row is None:
            return None
        return HealthRecord(
            integration=integration,
            enabled=bool(row["enabled"]),
            state=HealthState(row["state"]),
            breaker=Breaker(
                BreakerState(row["breaker"]), row["open_until_at"], row["open_duration_s"]
            ),
            next_attempt_at=row["next_attempt_at"],
            consecutive_failures=row["consecutive_failures"],
            consecutive_auth_failures=row["consecutive_auth_failures"],
            last_success_at=row["last_success_at"],
            last_failure_at=row["last_failure_at"],
            last_error_code=row["last_error_code"],
            last_error=row["last_error"],
        )
