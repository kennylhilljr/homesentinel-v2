"""SQLite connections and their PRAGMAs (spec 3.3).

Every connection is in autocommit mode (``isolation_level=None``), so a transaction exists only
where the code says ``BEGIN``, and returns ``sqlite3.Row`` rows.
"""

import sqlite3
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

READ_POOL_SIZE = 4
_BUSY_TIMEOUT_MS = 5000


def open_read_write(path: Path) -> sqlite3.Connection:
    """Open the database for writing, creating it if absent.

    In the service only the writer thread calls this (ADR 0006). The connection may be used only
    by the thread that opened it.
    """
    conn = sqlite3.connect(path, isolation_level=None)
    try:
        conn.row_factory = sqlite3.Row
        conn.execute(f"PRAGMA busy_timeout={_BUSY_TIMEOUT_MS}")
        mode = conn.execute("PRAGMA journal_mode=WAL").fetchone()[0]
        if mode != "wal":
            raise sqlite3.OperationalError(f"the database cannot use WAL mode, got {mode!r}")
        conn.execute("PRAGMA synchronous=FULL")
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA wal_autocheckpoint=1000")
        conn.execute("PRAGMA temp_store=MEMORY")
    except BaseException:
        conn.close()
        raise
    return conn


def open_read_only(path: Path) -> sqlite3.Connection:
    """Open one read-only connection to an existing database.

    The CLI uses this when the service is not running. The connection may move between threads,
    but only one thread may use it at a time.
    """
    # as_uri() escapes the characters that would otherwise end the path of a URI.
    uri = f"{path.absolute().as_uri()}?mode=ro"
    conn = sqlite3.connect(uri, uri=True, isolation_level=None, check_same_thread=False)
    try:
        conn.row_factory = sqlite3.Row
        conn.execute(f"PRAGMA busy_timeout={_BUSY_TIMEOUT_MS}")
        conn.execute("PRAGMA query_only=ON")
        conn.execute("PRAGMA foreign_keys=ON")
    except BaseException:
        conn.close()
        raise
    return conn


class ReadPool:
    """A fixed set of read-only connections, lent to one thread at a time.

    Borrowing blocks, so async code borrows from a worker thread.
    """

    def __init__(self, path: Path, size: int = READ_POOL_SIZE, timeout_s: float = 5.0) -> None:
        self._timeout_s = timeout_s
        # Guards both fields below; notified when a connection comes back and on close.
        self._changed = threading.Condition()
        self._closed = False
        self._idle: list[sqlite3.Connection] = []
        try:
            for _ in range(size):
                self._idle.append(open_read_only(path))
        except BaseException:
            self.close()
            raise

    @contextmanager
    def connection(self) -> Iterator[sqlite3.Connection]:
        """Lend a connection. Raises ``TimeoutError`` if none comes free in time."""
        with self._changed:
            if not self._changed.wait_for(lambda: self._closed or self._idle, self._timeout_s):
                raise TimeoutError("no read connection came free")
            if self._closed:
                raise RuntimeError("the read pool is closed")
            conn = self._idle.pop()
        try:
            yield conn
        finally:
            self._give_back(conn)

    def close(self) -> None:
        """Close the idle connections now and each lent one when it comes back."""
        with self._changed:
            self._closed = True
            while self._idle:
                self._idle.pop().close()
            self._changed.notify_all()

    def _give_back(self, conn: sqlite3.Connection) -> None:
        # An open transaction would pin an old snapshot and stop the WAL from being reset.
        if conn.in_transaction:
            conn.rollback()
        with self._changed:
            if self._closed:
                conn.close()
            else:
                self._idle.append(conn)
                self._changed.notify()
