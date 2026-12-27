"""The ``audit_log`` table: appending inside a write transaction, listing and verifying."""

import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass
from pathlib import Path

from homesentinel.db.connection import open_read_write
from homesentinel.db.writer import WriteOp, WriteResult
from homesentinel.domain.audit import (
    HASHED_FIELDS,
    ZERO_HASH,
    NewEntry,
    Verification,
    chain_hash,
    detail_json,
    verify_chain,
)
from homesentinel.runtime.lockfile import InstanceLock, lock_path
from homesentinel.secrets.redact import Redactor

RECENT = 100  # entries that startup step 7 checks

_COLUMNS = ", ".join((*HASHED_FIELDS, "hash"))


def append(conn: sqlite3.Connection, entry: NewEntry, redactor: Redactor) -> int:
    """Add an entry to the chain and return its ``seq``.

    The caller holds a write transaction, so a change and its entry can share one: call this
    inside the op that makes the change.
    """
    if not conn.in_transaction:
        raise RuntimeError("an audit entry is appended inside a write transaction")
    last_seq, last_hash = head(conn)
    row: dict[str, object] = {
        "seq": last_seq + 1,
        "at": entry.at,
        "actor_kind": str(entry.actor_kind),
        "actor_id": entry.actor_id,
        "category": str(entry.category),
        "action": entry.action,
        "target": None if entry.target is None else redactor.text(entry.target),
        "outcome": str(entry.outcome),
        "detail_json": detail_json(entry.detail, redactor),
        "prev_hash": last_hash,
    }
    row["hash"] = chain_hash(row)
    conn.execute(
        # Only fixed text is joined; every value is a parameter.
        f"INSERT INTO audit_log ({_COLUMNS}) VALUES ({', '.join('?' * len(row))})",  # noqa: S608
        tuple(row.values()),
    )
    return last_seq + 1


def append_op(entry: NewEntry, redactor: Redactor) -> WriteOp[int]:
    """Return an op for an entry that has no change to share its transaction with."""

    def op(conn: sqlite3.Connection) -> WriteResult[int]:
        return WriteResult(append(conn, entry, redactor))

    return op


def append_while_stopped(home: Path, entry: NewEntry, redactor: Redactor) -> int:
    """Append without the service, for the CLI (ADR 0006).

    It holds the instance lock meanwhile, so it raises ``AlreadyRunningError`` while the service
    runs. It never creates a database: without one it raises ``FileNotFoundError``.
    """
    path = home / "data" / "homesentinel.db"
    (home / "run").mkdir(mode=0o700, parents=True, exist_ok=True)
    lock = InstanceLock(lock_path(home))
    lock.acquire()
    try:
        if not path.is_file():
            raise FileNotFoundError(f"there is no database at {path}")
        with closing(open_read_write(path)) as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                seq = append(conn, entry, redactor)
                conn.execute("COMMIT")
            except BaseException:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise
        return seq
    finally:
        lock.release()


@contextmanager
def _tolerant(conn: sqlite3.Connection) -> Iterator[None]:
    """Read text that someone made invalid, so that its entry can be named and shown."""
    before = conn.text_factory
    conn.text_factory = lambda data: data.decode(errors="replace")
    try:
        yield
    finally:
        conn.text_factory = before


def head(conn: sqlite3.Connection) -> tuple[int, str]:
    """Return the ``seq`` and hash of the latest entry, or 0 and 64 zeros.

    The hash is always text: one that someone made invalid must stop neither the check that names
    its entry nor the entries after it.
    """
    with _tolerant(conn):
        last = conn.execute("SELECT seq, hash FROM audit_log ORDER BY seq DESC LIMIT 1").fetchone()
    if last is None:
        return 0, ZERO_HASH
    seq, found = last
    return seq, found.decode(errors="replace") if isinstance(found, bytes) else found


def verify(conn: sqlite3.Connection, from_seq: int = 1) -> Verification:
    """Check the chain from an entry to the latest one."""
    with _tolerant(conn):
        prev_hash = ZERO_HASH
        if from_seq > 1:
            before = conn.execute(
                "SELECT hash FROM audit_log WHERE seq = ?", (from_seq - 1,)
            ).fetchone()
            if before is None:
                missing = from_seq - 1 <= head(conn)[0]
                return Verification(0, from_seq - 1 if missing else None)
            prev_hash = before[0]
        # The whole table from the start, so that an entry numbered below 1 is found too.
        where = " WHERE seq >= ?" if from_seq > 1 else ""
        rows = conn.execute(
            f"SELECT {_COLUMNS} FROM audit_log{where} ORDER BY seq",  # noqa: S608
            (from_seq,) if where else (),
        )
        with closing(rows):
            return verify_chain(rows, first_seq=from_seq, prev_hash=prev_hash)


def verify_recent(conn: sqlite3.Connection, count: int = RECENT) -> Verification:
    """Check the latest entries (spec 3.2 step 7)."""
    return verify(conn, max(head(conn)[0] - count + 1, 1))


@dataclass(frozen=True, kw_only=True)
class AuditFilter:
    """The filters of ``GET /audit``; None means any."""

    category: str | None = None
    actor_kind: str | None = None
    since: int | None = None  # ms, inclusive
    until: int | None = None  # ms, exclusive


def list_entries(
    conn: sqlite3.Connection, wanted: AuditFilter, *, before: int | None = None, limit: int
) -> list[sqlite3.Row]:
    """Return entries, the latest first. ``before`` is the ``seq`` of the last one seen."""
    where: list[str] = []
    values: list[str | int] = []
    for condition, value in (
        ("category = ?", wanted.category),
        ("actor_kind = ?", wanted.actor_kind),
        ("at >= ?", wanted.since),
        ("at < ?", wanted.until),
        ("seq < ?", before),
    ):
        if value is not None:
            where.append(condition)
            values.append(value)
    clause = f" WHERE {' AND '.join(where)}" if where else ""
    with _tolerant(conn):
        return conn.execute(
            f"SELECT {_COLUMNS} FROM audit_log{clause} ORDER BY seq DESC LIMIT ?",  # noqa: S608
            (*values, limit),
        ).fetchall()
