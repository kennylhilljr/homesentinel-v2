"""The single database writer (spec 3.3, ADR 0006).

One thread owns the only read-write connection. A ``WriteOp`` is a function that receives that
connection and returns a ``WriteResult``. It runs inside its own ``BEGIN IMMEDIATE`` transaction
and must not begin, commit or roll back a transaction itself. It must not submit another write and
wait for it: the writer runs one op at a time.
"""

import asyncio
import json
import logging
import queue
import sqlite3
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import Future
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from homesentinel.db.connection import open_read_write

QUEUE_SIZE = 10_000
SUBMIT_TIMEOUT_S = 5.0
SLOW_WRITE_S = 0.25
DRAIN_TIMEOUT_S = 4.0
# How often an idle writer looks whether it has been told to stop.
_IDLE_POLL_S = 0.05

_log = logging.getLogger(__name__)


class WriterBusy(Exception):
    """The queue stayed full for the whole submit timeout (API: 503 ``writer_busy``)."""


class WriterStopped(Exception):
    """The writer is not running, so the op was not and will not be applied."""


@dataclass(frozen=True, kw_only=True)
class PendingEvent:
    """A domain event that an op wants stored with its changes (spec 7.1)."""

    type: str
    occurred_at: int
    severity: str
    subject_kind: str | None = None
    subject_id: str | None = None
    device_id: str | None = None
    payload: Mapping[str, Any] = field(default_factory=dict)
    evidence: Any = None


@dataclass(frozen=True, kw_only=True)
class CommittedEvent(PendingEvent):
    """A stored event. Payload and evidence are what the database holds, after redaction."""

    id: int


@dataclass
class WriteResult[T]:
    """What an op returns: the value for the caller and the events to store."""

    value: T
    events: list[PendingEvent] = field(default_factory=list)


type WriteOp[T] = Callable[[sqlite3.Connection], WriteResult[T]]
type Publish = Callable[[Sequence[CommittedEvent]], None]
type Redact = Callable[[Any], Any]


@dataclass(frozen=True)
class _Job:
    op: WriteOp[Any]
    name: str
    future: Future[Any]


class Writer:
    """The writer thread and its queue.

    ``publish`` is called on the writer thread after each commit that stored events, with those
    events in id order, so it must return quickly. An asyncio consumer hands them to its loop with
    ``call_soon_threadsafe``. ``redact`` is applied to each event's payload and evidence.
    """

    def __init__(
        self,
        path: Path,
        *,
        publish: Publish | None = None,
        redact: Redact | None = None,
        queue_size: int = QUEUE_SIZE,
        submit_timeout_s: float = SUBMIT_TIMEOUT_S,
        slow_write_s: float = SLOW_WRITE_S,
    ) -> None:
        self.queue_size = queue_size
        self.submit_timeout_s = submit_timeout_s
        self.slow_write_s = slow_write_s
        self._path = path
        self._publish = publish
        self._redact = redact
        self._queue: queue.Queue[_Job] = queue.Queue(maxsize=queue_size)
        self._lock = threading.Lock()
        self._accepting = False
        self._putting = 0
        self._abort = False
        # A daemon, so that an op that never returns cannot keep the process from exiting.
        self._thread = threading.Thread(target=self._run, name="db-writer", daemon=True)
        self._opened: Future[None] = Future()

    @property
    def queue_depth(self) -> int:
        """Return the number of ops that wait for the writer, not counting the running one."""
        return self._queue.qsize()

    def start(self) -> None:
        """Open the connection on the writer thread. Raises if it cannot be opened."""
        self._thread.start()
        self._opened.result()
        with self._lock:
            self._accepting = True

    def submit[T](self, op: WriteOp[T], *, name: str | None = None) -> Future[T]:
        """Queue an op and return the future of its value.

        Blocks while the queue is full, so code on an event loop uses ``write`` instead.
        ``name`` identifies the op in the log; it defaults to the function's name.
        """
        job = self._job(op, name)
        self._put(job, block=True)
        return job.future

    async def write[T](self, op: WriteOp[T], *, name: str | None = None) -> T:
        """Queue an op and wait for its value without blocking the event loop.

        Cancelling the wait drops an op that has not started. A running op still completes.
        """
        job = self._job(op, name)
        if not self._put(job, block=False):
            try:
                await asyncio.to_thread(self._put, job, block=True)
            except asyncio.CancelledError:
                job.future.cancel()
                raise
        value: T = await asyncio.wrap_future(job.future)
        return value

    def drain(self, timeout_s: float = DRAIN_TIMEOUT_S) -> bool:
        """Stop taking ops, finish the queued ones, checkpoint and close the connection.

        At the deadline the ops still queued fail with ``WriterStopped``; the running one is left
        to finish. Returns whether every accepted op ran and the connection closed in time.
        This blocks, so code on an event loop calls it from a worker thread.
        """
        with self._lock:
            self._accepting = False
        if self._thread.ident is None:
            return True
        self._thread.join(timeout_s)
        if self._thread.is_alive():
            self._abort = True
            while True:
                try:
                    job = self._queue.get_nowait()
                except queue.Empty:
                    break
                self._refuse(job)
        return not self._abort

    def _job(self, op: WriteOp[Any], name: str | None) -> _Job:
        return _Job(op, name or getattr(op, "__qualname__", type(op).__name__), Future())

    def _put(self, job: _Job, *, block: bool) -> bool:
        """Queue the job. Returns False if the queue is full and ``block`` is False."""
        with self._lock:
            if not self._accepting:
                raise WriterStopped("the database writer is not running")
            self._putting += 1
        try:
            self._queue.put(job, block=block, timeout=self.submit_timeout_s)
        except queue.Full:
            if not block:
                return False
            raise WriterBusy("the database writer queue is full") from None
        finally:
            with self._lock:
                self._putting -= 1
        return True

    def _run(self) -> None:
        try:
            conn = open_read_write(self._path)
        except BaseException as error:
            self._opened.set_exception(error)
            return
        self._opened.set_result(None)
        try:
            while True:
                try:
                    job = self._queue.get(timeout=_IDLE_POLL_S)
                except queue.Empty:
                    # A submit that was accepted before the stop may still be putting its job.
                    with self._lock:
                        if not self._accepting and not self._putting and self._queue.empty():
                            break
                    continue
                if self._abort:
                    self._refuse(job)
                else:
                    self._execute(conn, job)
            conn.execute("PRAGMA wal_checkpoint(PASSIVE)")
        finally:
            conn.close()

    def _refuse(self, job: _Job) -> None:
        if job.future.set_running_or_notify_cancel():
            job.future.set_exception(WriterStopped("the database writer stopped before this op"))

    def _execute(self, conn: sqlite3.Connection, job: _Job) -> None:
        if not job.future.set_running_or_notify_cancel():
            return
        started = time.monotonic()
        try:
            value, events = self._transact(conn, job.op)
        except BaseException as error:
            # The caller gets every failure; the writer thread must outlive all of them.
            self._log_if_slow(job.name, started)
            job.future.set_exception(error)
            return
        self._log_if_slow(job.name, started)
        if events and self._publish is not None:
            try:
                self._publish(events)
            except Exception as error:
                # The write is committed, so the caller must not see a failure.
                _log.error("publish_failed name=%s error=%s", job.name, type(error).__name__)
                _log.debug("publish_failed traceback", exc_info=True)
        job.future.set_result(value)

    def _transact(
        self, conn: sqlite3.Connection, op: WriteOp[Any]
    ) -> tuple[Any, list[CommittedEvent]]:
        conn.execute("BEGIN IMMEDIATE")
        try:
            result = op(conn)
            if not conn.in_transaction:
                raise RuntimeError("a write op must not end its transaction")
            events = [self._insert_event(conn, event) for event in result.events]
            conn.execute("COMMIT")
        except BaseException:
            # A failed COMMIT can leave the transaction open.
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
        return result.value, events

    def _insert_event(self, conn: sqlite3.Connection, event: PendingEvent) -> CommittedEvent:
        payload = self._encode(event.payload)
        evidence = None if event.evidence is None else self._encode(event.evidence)
        cursor = conn.execute(
            "INSERT INTO events (type, occurred_at, severity, subject_kind, subject_id,"
            " device_id, payload_json, evidence_json) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                event.type,
                event.occurred_at,
                event.severity,
                event.subject_kind,
                event.subject_id,
                event.device_id,
                payload,
                evidence,
            ),
        )
        assert cursor.lastrowid is not None  # noqa: S101  (set by every successful INSERT)
        return CommittedEvent(
            id=cursor.lastrowid,
            type=event.type,
            occurred_at=event.occurred_at,
            severity=event.severity,
            subject_kind=event.subject_kind,
            subject_id=event.subject_id,
            device_id=event.device_id,
            # Decoded from the stored text, so subscribers see exactly what history holds.
            payload=json.loads(payload),
            evidence=None if evidence is None else json.loads(evidence),
        )

    def _encode(self, value: Any) -> str:
        if self._redact is not None:
            value = self._redact(value)
        return json.dumps(value, separators=(",", ":"), ensure_ascii=False, allow_nan=False)

    def _log_if_slow(self, name: str, started: float) -> None:
        elapsed = time.monotonic() - started
        if elapsed > self.slow_write_s:
            _log.warning("slow_write name=%s duration_ms=%d", name, round(elapsed * 1000))
