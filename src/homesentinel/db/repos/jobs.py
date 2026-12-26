"""The ``job_runs`` table: one row for each run of a scheduled job (spec 3.4)."""

import sqlite3

from homesentinel.db.writer import WriteOp, WriteResult

# Details of runs that the process did not let finish. Such a run does not cover its slot, so a
# daily, weekly or monthly job runs again at the next start.
CANCELLED = "cancelled at shutdown"
INTERRUPTED = "interrupted by the end of the process"


class RunRecord:
    """The row of one run. Both ops run on the writer thread, in the order they are queued.

    ``finish`` may be queued before ``start`` has run, and writes the whole row if ``start``
    never did.
    """

    def __init__(self, job: str, started_at: int) -> None:
        self._job = job
        self._started_at = started_at
        self._row_id: int | None = None
        self._finished = False

    def start(self) -> WriteOp[None]:
        """Return an op that opens a ``running`` row."""

        def op(conn: sqlite3.Connection) -> WriteResult[None]:
            if not self._finished:
                self._row_id = conn.execute(
                    "INSERT INTO job_runs (job, started_at, status) VALUES (?, ?, 'running')",
                    (self._job, self._started_at),
                ).lastrowid
            return WriteResult(None)

        return op

    def finish(self, status: str, finished_at: int, detail: str | None) -> WriteOp[None]:
        """Return an op that records how the run ended."""

        def op(conn: sqlite3.Connection) -> WriteResult[None]:
            self._finished = True
            updated = conn.execute(
                "UPDATE job_runs SET status = ?, finished_at = ?, detail = ?"
                " WHERE id = ? AND job = ? AND started_at = ?",
                (status, finished_at, detail, self._row_id, self._job, self._started_at),
            ).rowcount
            if not updated:
                conn.execute(
                    "INSERT INTO job_runs (job, started_at, finished_at, status, detail)"
                    " VALUES (?, ?, ?, ?, ?)",
                    (self._job, self._started_at, finished_at, status, detail),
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
