"""The ``job_runs`` table: one row for each run of a scheduled job (spec 3.4)."""

import sqlite3

from homesentinel.db.writer import WriteOp, WriteResult

# Details of runs that the process did not let finish. Such a run does not cover its slot, so a
# daily, weekly or monthly job runs again at the next start.
CANCELLED = "cancelled at shutdown"
INTERRUPTED = "interrupted by the end of the process"


def start_run(job: str, started_at: int) -> WriteOp[int]:
    """Return an op that opens a ``running`` row and returns its id."""

    def op(conn: sqlite3.Connection) -> WriteResult[int]:
        cursor = conn.execute(
            "INSERT INTO job_runs (job, started_at, status) VALUES (?, ?, 'running')",
            (job, started_at),
        )
        assert cursor.lastrowid is not None  # noqa: S101  (set by every successful INSERT)
        return WriteResult(cursor.lastrowid)

    return op


def finish_run(run_id: int, status: str, finished_at: int, detail: str | None) -> WriteOp[None]:
    """Return an op that records how a run ended."""

    def op(conn: sqlite3.Connection) -> WriteResult[None]:
        conn.execute(
            "UPDATE job_runs SET status = ?, finished_at = ?, detail = ? WHERE id = ?",
            (status, finished_at, detail, run_id),
        )
        return WriteResult(None)

    return op


def close_interrupted(now: int) -> WriteOp[None]:
    """Return an op that fails the rows that an earlier process left ``running``."""

    def op(conn: sqlite3.Connection) -> WriteResult[None]:
        conn.execute(
            "UPDATE job_runs SET status = 'failed', finished_at = ?, detail = ?"
            " WHERE status = 'running'",
            (now, INTERRUPTED),
        )
        return WriteResult(None)

    return op


def last_covering_run(conn: sqlite3.Connection, job: str) -> int | None:
    """Return the start of the latest run that counts for the catch-up rule."""
    row = conn.execute(
        "SELECT MAX(started_at) FROM job_runs WHERE job = ?"
        " AND (detail IS NULL OR detail NOT IN (?, ?))",
        (job, CANCELLED, INTERRUPTED),
    ).fetchone()
    return None if row[0] is None else int(row[0])
