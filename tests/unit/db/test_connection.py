"""PRAGMAs, the read-only connection and the read pool (spec 3.3)."""

import sqlite3
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path

import pytest

from homesentinel.db.connection import (
    READ_POOL_SIZE,
    ReadPool,
    open_read_only,
    open_read_write,
)


def _pragma(conn: sqlite3.Connection, name: str) -> object:
    return conn.execute(f"PRAGMA {name}").fetchone()[0]


@pytest.fixture
def path(tmp_path: Path) -> Path:
    # A space, "?", "#" and "%" must survive the trip through the file: URI.
    folder = tmp_path / "a b?c#d%20"
    folder.mkdir()
    database = folder / "hs.db"
    with closing(open_read_write(database)) as conn:
        conn.execute("CREATE TABLE t (n INTEGER)")
        conn.execute("INSERT INTO t VALUES (1)")
    return database


def test_read_write_pragmas(path: Path) -> None:
    with closing(open_read_write(path)) as conn:
        assert _pragma(conn, "journal_mode") == "wal"
        assert _pragma(conn, "synchronous") == 2  # FULL
        assert _pragma(conn, "foreign_keys") == 1
        assert _pragma(conn, "busy_timeout") == 5000
        assert _pragma(conn, "wal_autocheckpoint") == 1000
        assert _pragma(conn, "temp_store") == 2  # MEMORY
        assert conn.isolation_level is None


def test_read_only_connection_reads_and_refuses_writes(path: Path) -> None:
    with closing(open_read_only(path)) as conn:
        assert _pragma(conn, "query_only") == 1
        assert _pragma(conn, "foreign_keys") == 1
        assert _pragma(conn, "busy_timeout") == 5000
        assert conn.execute("SELECT n FROM t").fetchone()["n"] == 1
        with pytest.raises(sqlite3.OperationalError):
            conn.execute("INSERT INTO t VALUES (2)")
        # mode=ro holds even if a caller turns query_only off.
        conn.execute("PRAGMA query_only=OFF")
        with pytest.raises(sqlite3.OperationalError):
            conn.execute("INSERT INTO t VALUES (2)")


def test_read_only_connection_never_creates_a_database(tmp_path: Path) -> None:
    with pytest.raises(sqlite3.OperationalError):
        open_read_only(tmp_path / "absent.db")
    assert not (tmp_path / "absent.db").exists()


def test_pool_has_four_connections_and_waits_for_a_free_one(path: Path) -> None:
    assert READ_POOL_SIZE == 4
    pool = ReadPool(path, timeout_s=0.05)
    borrowed = [pool.connection() for _ in range(READ_POOL_SIZE)]
    connections = [context.__enter__() for context in borrowed]
    assert len({id(conn) for conn in connections}) == READ_POOL_SIZE
    with pytest.raises(TimeoutError), pool.connection():
        pass
    borrowed[0].__exit__(None, None, None)
    with pool.connection() as conn:
        assert conn is connections[0]
    for context in borrowed[1:]:
        context.__exit__(None, None, None)
    pool.close()


def test_pool_ends_a_transaction_that_a_borrower_left_open(path: Path) -> None:
    pool = ReadPool(path, size=1)
    with pytest.raises(RuntimeError), pool.connection() as conn:
        conn.execute("BEGIN")
        conn.execute("SELECT n FROM t").fetchall()
        raise RuntimeError("boom")
    with pool.connection() as conn:
        assert not conn.in_transaction
    pool.close()


def test_closing_the_pool_closes_idle_and_borrowed_connections(path: Path) -> None:
    pool = ReadPool(path, size=2)
    with pool.connection() as borrowed:
        pool.close()
        assert borrowed.execute("SELECT n FROM t").fetchone()[0] == 1
    with pytest.raises(sqlite3.ProgrammingError):
        borrowed.execute("SELECT 1")
    with pytest.raises(RuntimeError, match="closed"), pool.connection():
        pass


def test_closing_the_pool_wakes_a_waiting_borrower(path: Path) -> None:
    pool = ReadPool(path, size=1)

    def borrow() -> None:
        with pool.connection():
            pass

    with ThreadPoolExecutor(1) as threads, pool.connection():
        waiting = threads.submit(borrow)
        time.sleep(0.05)
        pool.close()
        with pytest.raises(RuntimeError, match="closed"):
            waiting.result(1)


def test_closing_the_pool_while_others_borrow_from_it(path: Path) -> None:
    def borrow(pool: ReadPool, start: threading.Barrier) -> None:
        start.wait(5)
        try:
            while True:
                with pool.connection() as conn:
                    conn.execute("SELECT 1").fetchone()
        except RuntimeError as error:
            assert "closed" in str(error)

    interval = sys.getswitchinterval()
    sys.setswitchinterval(1e-6)  # switch threads often, to reach the narrow windows
    try:
        with ThreadPoolExecutor(8) as threads:
            for _ in range(50):
                pool = ReadPool(path, size=2)
                start = threading.Barrier(9)
                borrowers = [threads.submit(borrow, pool, start) for _ in range(8)]
                start.wait(5)
                pool.close()
                for borrower in borrowers:
                    borrower.result(10)
    finally:
        sys.setswitchinterval(interval)
