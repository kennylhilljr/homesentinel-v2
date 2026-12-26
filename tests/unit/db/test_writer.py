"""The single writer (spec 3.3, ADR 0006)."""

import asyncio
import json
import logging
import sqlite3
import threading
import time
from collections.abc import Callable, Iterator, Sequence
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest

from homesentinel.db.connection import ReadPool, open_read_only, open_read_write
from homesentinel.db.writer import (
    CommittedEvent,
    PendingEvent,
    Writer,
    WriterBusy,
    WriteResult,
    WriterStopped,
)

# The events table of spec 5.2; the full schema arrives in M0-06.
SCHEMA = (
    """
    CREATE TABLE events (
      id            INTEGER PRIMARY KEY AUTOINCREMENT,
      type          TEXT    NOT NULL,
      occurred_at   INTEGER NOT NULL,
      severity      TEXT    NOT NULL CHECK (severity IN ('info','notice','warning','critical')),
      subject_kind  TEXT,
      subject_id    TEXT,
      device_id     TEXT,
      payload_json  TEXT    NOT NULL,
      evidence_json TEXT,
      imported      INTEGER NOT NULL DEFAULT 0 CHECK (imported IN (0,1))
    )
    """,
    "CREATE TABLE item (n INTEGER NOT NULL)",
    "CREATE TABLE parent (id INTEGER PRIMARY KEY)",
    "CREATE TABLE child (parent_id INTEGER REFERENCES parent(id) DEFERRABLE INITIALLY DEFERRED)",
)


def _event(n: int = 0, **fields: Any) -> PendingEvent:
    return PendingEvent(
        type="system.started",
        occurred_at=1000 + n,
        severity="info",
        payload={"n": n},
        **fields,
    )


def _insert(n: int, *events: PendingEvent) -> Callable[[sqlite3.Connection], WriteResult[int]]:
    def op(conn: sqlite3.Connection) -> WriteResult[int]:
        conn.execute("INSERT INTO item VALUES (?)", (n,))
        return WriteResult(n, list(events))

    return op


class Gate:
    """An op that holds the writer thread until the test lets it go."""

    def __init__(self) -> None:
        self.entered = threading.Event()
        self.release = threading.Event()

    def __call__(self, conn: sqlite3.Connection) -> WriteResult[None]:
        conn.execute("INSERT INTO item VALUES (-1)")
        self.entered.set()
        assert self.release.wait(10)
        return WriteResult(None)


@pytest.fixture
def path(tmp_path: Path) -> Path:
    database = tmp_path / "hs.db"
    with closing(open_read_write(database)) as conn:
        for statement in SCHEMA:
            conn.execute(statement)
    return database


@pytest.fixture
def published() -> list[CommittedEvent]:
    return []


@pytest.fixture
def writer(path: Path, published: list[CommittedEvent]) -> Iterator[Writer]:
    writer = Writer(path, publish=published.extend)
    writer.start()
    yield writer
    writer.drain(5)


def _rows(path: Path, sql: str) -> list[tuple[Any, ...]]:
    with closing(open_read_only(path)) as conn:
        return [tuple(row) for row in conn.execute(sql)]


def _items(path: Path) -> list[int]:
    return [row[0] for row in _rows(path, "SELECT n FROM item ORDER BY rowid")]


def test_a_write_returns_its_value_and_commits(writer: Writer, path: Path) -> None:
    assert writer.submit(_insert(7)).result(5) == 7
    assert _items(path) == [7]


async def test_write_can_be_awaited(writer: Writer, path: Path) -> None:
    assert await writer.write(_insert(3)) == 3
    assert _items(path) == [3]


def test_each_op_runs_in_an_immediate_transaction(writer: Writer, path: Path) -> None:
    gate = Gate()
    future = writer.submit(gate)
    assert gate.entered.wait(5)
    with (
        closing(sqlite3.connect(path, timeout=0, isolation_level=None)) as other,
        pytest.raises(sqlite3.OperationalError, match="locked"),
    ):
        other.execute("BEGIN IMMEDIATE")
    gate.release.set()
    future.result(5)


def test_events_are_stored_and_published_with_ids_in_order(
    writer: Writer, path: Path, published: list[CommittedEvent]
) -> None:
    first = _event(1, subject_kind="device", subject_id="dev_x", device_id="dev_x")
    second = _event(2, evidence=[{"source": "fake"}])
    writer.submit(_insert(1, first, second)).result(5)
    writer.submit(_insert(2, _event(3))).result(5)

    assert [(event.id, event.payload["n"]) for event in published] == [(1, 1), (2, 2), (3, 3)]
    assert published[0].device_id == "dev_x"
    assert published[1].evidence == [{"source": "fake"}]
    assert _rows(path, "SELECT * FROM events WHERE id < 3") == [
        (1, "system.started", 1001, "info", "device", "dev_x", "dev_x", '{"n":1}', None, 0),
        (2, "system.started", 1002, "info", None, None, None, '{"n":2}', '[{"source":"fake"}]', 0),
    ]


def test_events_are_published_after_the_commit_and_before_the_result(path: Path) -> None:
    seen: list[tuple[int, bool]] = []
    future: Future[int]
    release = threading.Event()

    def publish(events: Sequence[CommittedEvent]) -> None:
        stored = _rows(path, "SELECT COUNT(*) FROM events")[0][0]
        seen.append((stored, future.done()))

    def op(conn: sqlite3.Connection) -> WriteResult[int]:
        assert release.wait(5)
        return WriteResult(0, [_event()])

    writer = Writer(path, publish=publish)
    writer.start()
    future = writer.submit(op)
    release.set()
    future.result(5)
    writer.drain(5)
    assert seen == [(1, False)]


@pytest.mark.at("AT-EVT-02")
def test_a_failing_commit_publishes_nothing(
    writer: Writer, path: Path, published: list[CommittedEvent]
) -> None:
    def op(conn: sqlite3.Connection) -> WriteResult[None]:
        # A deferred foreign key passes here and fails at COMMIT.
        conn.execute("INSERT INTO child VALUES (99)")
        return WriteResult(None, [_event()])

    with pytest.raises(sqlite3.IntegrityError):
        writer.submit(op).result(5)
    assert published == []
    assert _rows(path, "SELECT * FROM events") == []
    assert _rows(path, "SELECT * FROM child") == []
    assert writer.submit(_insert(1)).result(5) == 1


@pytest.mark.parametrize(
    "bad",
    [
        PendingEvent(type="system.started", occurred_at=0, severity="loud"),
        PendingEvent(type="system.started", occurred_at=0, severity="info", payload={"x": {1}}),
    ],
    ids=["refused by the table", "not JSON"],
)
def test_a_bad_event_rolls_back_the_whole_op(
    writer: Writer, path: Path, published: list[CommittedEvent], bad: PendingEvent
) -> None:
    with pytest.raises((sqlite3.IntegrityError, TypeError)):
        writer.submit(_insert(1, _event(), bad)).result(5)
    assert published == []
    assert _items(path) == []
    assert _rows(path, "SELECT * FROM events") == []


def test_an_op_that_raises_is_rolled_back(
    writer: Writer, path: Path, published: list[CommittedEvent]
) -> None:
    def op(conn: sqlite3.Connection) -> WriteResult[None]:
        conn.execute("INSERT INTO item VALUES (1)")
        raise LookupError("boom")

    with pytest.raises(LookupError):
        writer.submit(op).result(5)
    assert _items(path) == []
    assert published == []


def test_an_op_that_ends_the_transaction_itself_is_an_error(
    writer: Writer, published: list[CommittedEvent]
) -> None:
    def op(conn: sqlite3.Connection) -> WriteResult[None]:
        conn.execute("COMMIT")
        return WriteResult(None, [_event()])

    with pytest.raises(RuntimeError, match="transaction"):
        writer.submit(op).result(5)
    assert published == []


def test_a_failing_publish_callback_does_not_fail_the_write(
    path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    # The exception message may hold a secret, so no level may log it.
    caplog.set_level(logging.DEBUG)

    def publish(events: Sequence[CommittedEvent]) -> None:
        raise ValueError("subscriber broke")

    writer = Writer(path, publish=publish)
    writer.start()
    assert writer.submit(_insert(1, _event())).result(5) == 1
    assert writer.submit(_insert(2)).result(5) == 2
    writer.drain(5)
    assert "publish_failed" in caplog.text
    assert "subscriber broke" not in caplog.text


def test_the_redactor_covers_payload_and_evidence_stored_and_published(
    path: Path, published: list[CommittedEvent]
) -> None:
    def redact(value: Any) -> Any:
        return json.loads(json.dumps(value).replace("hunter2", "[REDACTED]"))

    writer = Writer(path, publish=published.extend, redact=redact)
    writer.start()
    event = PendingEvent(
        type="system.started",
        occurred_at=0,
        severity="info",
        payload={"a": "hunter2"},
        evidence=["hunter2"],
    )
    writer.submit(_insert(1, event)).result(5)
    writer.drain(5)
    assert _rows(path, "SELECT payload_json, evidence_json FROM events") == [
        ('{"a":"[REDACTED]"}', '["[REDACTED]"]')
    ]
    assert published[0].payload == {"a": "[REDACTED]"}
    assert published[0].evidence == ["[REDACTED]"]


@pytest.mark.at("AT-PLAT-40")
def test_twenty_parallel_writes_all_commit(
    writer: Writer, path: Path, published: list[CommittedEvent]
) -> None:
    barrier = threading.Barrier(20)
    pool = ReadPool(path)

    def one(n: int) -> int:
        barrier.wait(5)
        with pool.connection() as conn:
            conn.execute("SELECT COUNT(*) FROM item").fetchone()
        return writer.submit(_insert(n, _event(n))).result(10)

    with ThreadPoolExecutor(20) as threads:
        assert sorted(threads.map(one, range(20))) == list(range(20))
    pool.close()
    assert sorted(_items(path)) == list(range(20))
    assert [event.id for event in published] == list(range(1, 21))


async def test_a_full_queue_raises_writer_busy(path: Path) -> None:
    writer = Writer(path, queue_size=1, submit_timeout_s=0.05)
    writer.start()
    gate = Gate()
    writer.submit(gate)
    assert gate.entered.wait(5)
    waiting = writer.submit(_insert(1))
    assert writer.queue_depth == 1
    with pytest.raises(WriterBusy):
        writer.submit(_insert(2))
    with pytest.raises(WriterBusy):
        await writer.write(_insert(3))
    gate.release.set()
    assert waiting.result(5) == 1
    assert writer.drain(5)
    assert writer.queue_depth == 0
    assert _items(path) == [-1, 1]


async def test_waiting_for_queue_room_does_not_block_the_event_loop(path: Path) -> None:
    writer = Writer(path, queue_size=1)
    writer.start()
    gate = Gate()
    writer.submit(gate)
    assert gate.entered.wait(5)
    writer.submit(_insert(1))
    task = asyncio.create_task(writer.write(_insert(2)))
    await asyncio.sleep(0.05)
    assert not task.done()
    gate.release.set()
    assert await asyncio.wait_for(task, 5) == 2
    assert writer.drain(5)


async def test_a_cancelled_write_that_has_not_started_is_skipped(
    writer: Writer, path: Path
) -> None:
    gate = Gate()
    writer.submit(gate)
    assert gate.entered.wait(5)
    task = asyncio.create_task(writer.write(_insert(1)))
    await asyncio.sleep(0.01)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    gate.release.set()
    assert writer.submit(_insert(2)).result(5) == 2
    assert _items(path) == [-1, 2]


def test_the_default_limits_are_those_of_the_spec(path: Path) -> None:
    writer = Writer(path)
    assert (writer.queue_size, writer.submit_timeout_s, writer.slow_write_s) == (10_000, 5.0, 0.25)


def test_a_slow_op_is_logged_with_its_name(
    writer: Writer, caplog: pytest.LogCaptureFixture
) -> None:
    def slow_op(conn: sqlite3.Connection) -> WriteResult[None]:
        time.sleep(0.3)
        return WriteResult(None)

    with caplog.at_level(logging.WARNING):
        writer.submit(_insert(1)).result(5)
        assert "slow_write" not in caplog.text
        writer.submit(slow_op).result(5)
        writer.submit(slow_op, name="rollup.hourly").result(5)
        writer.drain(5)
    messages = [r.getMessage() for r in caplog.records if "slow_write" in r.getMessage()]
    assert len(messages) == 2
    assert "slow_op" in messages[0]
    assert "rollup.hourly" in messages[1]


@pytest.mark.at("AT-PLAT-41")
def test_drain_commits_everything_queued(writer: Writer, path: Path) -> None:
    futures = [writer.submit(_insert(n)) for n in range(50)]
    assert writer.drain(5)
    assert all(future.done() for future in futures)
    # The last connection to close leaves no write-ahead log behind. Read only after this check,
    # because a read-only connection creates the log again.
    assert not path.with_name("hs.db-wal").exists()
    assert _items(path) == list(range(50))
    with pytest.raises(WriterStopped):
        writer.submit(_insert(50))


@pytest.mark.at("AT-PLAT-41")
def test_committed_writes_survive_a_stop_during_a_batch(
    path: Path, published: list[CommittedEvent]
) -> None:
    writer = Writer(path, publish=published.extend)
    writer.start()
    done = [writer.submit(_insert(n, _event(n))) for n in range(3)]
    gate = Gate()
    running = writer.submit(gate)
    queued = [writer.submit(_insert(n, _event(n))) for n in range(3, 6)]
    assert gate.entered.wait(5)

    started = time.monotonic()
    assert not writer.drain(0.1)
    assert time.monotonic() - started < 2
    for future in queued:
        with pytest.raises(WriterStopped):
            future.result(0)
    assert [future.result(0) for future in done] == [0, 1, 2]
    assert _items(path) == [0, 1, 2]

    # The op in progress is not interrupted: it commits whole.
    gate.release.set()
    running.result(5)
    assert writer.drain(5) is False
    assert _items(path) == [0, 1, 2, -1]
    assert [event.payload["n"] for event in published] == [0, 1, 2]


def test_a_slow_starting_caller_does_not_stop_the_writer(
    path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    writer = Writer(path)
    opened = writer._opened.result

    def delayed() -> None:
        opened()
        time.sleep(0.3)  # far longer than the idle poll of the worker

    monkeypatch.setattr(writer._opened, "result", delayed)
    writer.start()
    assert writer.submit(_insert(1)).result(2) == 1
    assert writer.drain(5)


@pytest.mark.at("AT-PLAT-41")
def test_a_submit_that_waits_for_room_is_refused_when_the_writer_drains(path: Path) -> None:
    writer = Writer(path, queue_size=1)
    writer.start()
    gate = Gate()
    writer.submit(gate)
    assert gate.entered.wait(5)
    queued = writer.submit(_insert(1))
    outcome: Future[Future[int]] = Future()

    def submit() -> None:
        try:
            outcome.set_result(writer.submit(_insert(2)))
        except BaseException as error:
            outcome.set_exception(error)

    producer = threading.Thread(target=submit)
    producer.start()
    time.sleep(0.05)
    assert not outcome.done()

    assert not writer.drain(0.1)
    # Both are settled while the running op still holds the writer.
    with pytest.raises(WriterStopped):
        outcome.result(1)
    with pytest.raises(WriterStopped):
        queued.result(0)
    assert writer.queue_depth == 0
    gate.release.set()
    producer.join(5)
    writer.drain(5)
    assert _items(path) == [-1]


async def test_the_submit_timeout_does_not_depend_on_the_default_executor(path: Path) -> None:
    busy = threading.Event()
    executor = ThreadPoolExecutor(1)
    asyncio.get_running_loop().set_default_executor(executor)
    writer = Writer(path, queue_size=1, submit_timeout_s=0.3)
    writer.start()
    gate = Gate()
    writer.submit(gate)
    assert gate.entered.wait(5)
    writer.submit(_insert(1))
    blocker = executor.submit(busy.wait, 2)

    started = time.monotonic()
    results = await asyncio.gather(
        *(writer.write(_insert(n)) for n in range(2, 6)), return_exceptions=True
    )
    elapsed = time.monotonic() - started
    busy.set()
    blocker.result(5)

    assert [type(result) for result in results] == [WriterBusy] * 4
    assert 0.3 <= elapsed < 1
    gate.release.set()
    assert writer.drain(5)
    # A request that timed out is never applied later.
    assert _items(path) == [-1, 1]


def test_a_writer_that_cannot_open_the_database_fails_to_start(tmp_path: Path) -> None:
    writer = Writer(tmp_path / "no-such-folder" / "hs.db")
    with pytest.raises(sqlite3.OperationalError):
        writer.start()
    with pytest.raises(WriterStopped):
        writer.submit(_insert(1))
    assert writer.drain(1)


async def test_only_the_checkpoint_runs_outside_a_transaction(tmp_path: Path) -> None:
    path = tmp_path / "hs.db"
    with closing(open_read_write(path)) as conn:
        for statement in SCHEMA:
            conn.execute(statement)
    published: list[CommittedEvent] = []
    writer = Writer(path, publish=published.extend)
    writer.start()
    try:
        ordinary: Any = writer.write
        with pytest.raises(TypeError):
            await ordinary(_insert(1, _event()), transaction=False)
        assert await writer.write(lambda conn: WriteResult(conn.in_transaction))
        await writer.write(_insert(2, _event()))
        assert [event.payload for event in published] == [{"n": 0}]
        assert await writer.checkpoint()
    finally:
        writer.drain()
    with closing(open_read_only(path)) as conn:
        assert [row["n"] for row in conn.execute("SELECT n FROM item")] == [2]
