"""The server-sent event stream with resume (spec 6.7).

The subscriber is registered before the replay query, and a live event that the replay has already
sent is dropped, so each event is sent once per connection. A subscriber whose queue overflows is
disconnected, also while a send to it is stalled; it resumes from storage with its last id.
"""

import asyncio
import contextlib
import json
import logging
import re
import sqlite3
from collections.abc import AsyncIterator, Callable
from functools import partial
from typing import TYPE_CHECKING, Annotated, Any

from fastapi import APIRouter, Header, Query, Request
from fastapi.responses import Response
from starlette.types import Receive, Scope, Send

from homesentinel.api.errors import ApiError
from homesentinel.db.connection import ReadPool
from homesentinel.db.repos import events as repo
from homesentinel.db.writer import CommittedEvent
from homesentinel.domain.events import EventBus, Subscriber, envelope
from homesentinel.ids import new_ulid
from homesentinel.secrets.redact import Redactor
from homesentinel.timeutil import Clock

if TYPE_CHECKING:
    from homesentinel.runtime.lifecycle import Context

RETRY_MS = 5000
KEEPALIVE_MS = 15_000
_PAGE = 500  # events of one replay query
_TICK_S = 0.1  # how often an idle stream looks at the clock
_END_S = 0.2  # for what is left to send when the stream ends

_KEEPALIVE = b": keepalive\n\n"
_EVENT_ID = re.compile("[0-9]{1,18}")

router = APIRouter(tags=["Events"])
_log = logging.getLogger(__name__)


def _message(redactor: Redactor, event: CommittedEvent) -> bytes:
    data = json.dumps(redactor.api_response(envelope(event)), separators=(",", ":"))
    return f"id: {event.id}\nevent: {event.type}\ndata: {data}\n\n".encode()


class _Stream:
    """What one connection is sent."""

    def __init__(
        self,
        subscriber: Subscriber,
        *,
        reads: ReadPool,
        redactor: Redactor,
        clock: Clock,
        last_id: int | None,
    ) -> None:
        self.subscriber = subscriber
        self.id = new_ulid()  # joins the log lines of this connection
        self._reads = reads
        self._redactor = redactor
        self._clock = clock
        self._last_id = last_id
        self._sent = 0  # the highest id that the replay or the reset covers
        self._beat = clock.now_ms()  # when the last keepalive was due

    async def chunks(self) -> AsyncIterator[bytes]:
        yield f"retry: {RETRY_MS}\n\n".encode()
        if self._last_id is not None:
            async for chunk in self._resume(self._last_id):
                yield chunk
        while not self.subscriber.drained:
            if self._beat_due():
                yield _KEEPALIVE
            event = await self.subscriber.next(_TICK_S)
            if event is not None and event.id > self._sent:
                yield _message(self._redactor, event)

    def _beat_due(self) -> bool:
        now = self._clock.now_ms()
        # The second case: the clock was set back.
        if now - self._beat >= KEEPALIVE_MS or now < self._beat:
            self._beat = now
            return True
        return False

    async def _resume(self, last_id: int) -> AsyncIterator[bytes]:
        """Replay what came after ``last_id``, or say that it cannot be done."""
        now = self._clock.now_ms()
        window = self._read(lambda conn: repo.replay_window(conn, now))
        async for beat in self._beats_until(window):
            yield beat
        if self.subscriber.cut:
            return
        oldest, newest = window.result() or (0, 0)
        if not oldest <= last_id <= newest:
            self._sent = newest
            yield self._reset(newest, "outside_window" if last_id < oldest else "unknown_id")
            return
        self._sent, count = last_id, 0
        while True:
            after = self._sent
            reading = self._read(partial(repo.replay, after_id=after, limit=_PAGE))
            async for beat in self._beats_until(reading):
                yield beat
            page = reading.result()
            for event in page:
                if self._beat_due():
                    yield _KEEPALIVE
                self._sent = event.id
                if self.subscriber.wants(event.type):
                    count += 1
                    yield _message(self._redactor, event)
            if len(page) < _PAGE:
                break
        _log.info("stream_replayed stream=%s after=%d count=%d", self.id, last_id, count)

    def _reset(self, newest: int, reason: str) -> bytes:
        """The one message that is not stored. Its id is where the client continues."""
        _log.info("stream_reset stream=%s reason=%s current=%d", self.id, reason, newest)
        reset = CommittedEvent(
            id=newest,
            type="stream.reset",
            occurred_at=self._clock.now_ms(),
            severity="info",
            subject_kind="stream",
            payload={"reason": reason},
        )
        return _message(self._redactor, reset)

    def _read[T](self, query: Callable[[sqlite3.Connection], T]) -> asyncio.Task[T]:
        def run() -> T:
            with self._reads.connection() as conn:
                return query(conn)

        return asyncio.create_task(asyncio.to_thread(run))

    async def _beats_until(self, reading: asyncio.Task[Any]) -> AsyncIterator[bytes]:
        """Yield the keepalives that fall due while a query runs."""
        try:
            while not reading.done():
                await asyncio.wait([reading], timeout=_TICK_S)
                if self._beat_due():
                    yield _KEEPALIVE
        finally:
            reading.cancel()  # does nothing to one that is done


async def _disconnected(receive: Receive) -> None:
    while (await receive())["type"] != "http.disconnect":
        pass


class EventStreamResponse(Response):
    """Sends a stream until the client leaves, its queue overflows, the tokens are reloaded or the
    service stops. Only a stop leaves time to send what is queued.

    A send can block for as long as the client does not read, so it runs in a task of its own,
    which can be cancelled.
    """

    media_type = "text/event-stream"

    # The OpenAPI generator reads the default of `status_code` from this signature.
    def __init__(self, bus: EventBus, stream: _Stream, status_code: int = 200) -> None:
        super().__init__(status_code=status_code)
        del self.headers["content-length"]
        # So that the end of the stream is also the end of the connection.
        self.headers["connection"] = "close"
        self._bus = bus
        self._stream = stream

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        stream, subscriber = self._stream, self._stream.subscriber

        async def write() -> None:
            async for chunk in stream.chunks():
                # The one check that covers every chunk: each send before it may have waited.
                if subscriber.cut:
                    return
                await send({"type": "http.response.body", "body": chunk, "more_body": True})

        tasks: list[asyncio.Task[object]] = []
        try:
            await send({"type": "http.response.start", "status": 200, "headers": self.raw_headers})
            _log.info("stream_connected stream=%s", stream.id)
            writer = asyncio.create_task(write())
            gone = asyncio.create_task(_disconnected(receive))
            ended = asyncio.create_task(subscriber.ended.wait())
            tasks = [writer, gone, ended]
            await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            if ended.done() and not subscriber.cut and not gone.done():
                await asyncio.wait([writer], timeout=_END_S)  # the events of the shutdown
            if writer.done():
                writer.result()  # a failed replay must not look like a normal end
        finally:
            self._bus.unsubscribe(subscriber)
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            reason = (
                "overflow"
                if subscriber.overflowed
                else "revoked"
                if subscriber.revoked
                else "server_closed"
                if subscriber.ended.is_set()
                else "client_closed"
            )
            _log.info("stream_disconnected stream=%s reason=%s", stream.id, reason)
        # A client that does not read gets no end; the server then closes its connection.
        with contextlib.suppress(TimeoutError):
            async with asyncio.timeout(_END_S):
                await send({"type": "http.response.body", "body": b"", "more_body": False})


def _last_event_id(header: str | None, query: str | None) -> int | None:
    """The header wins: a browser sends it on reconnect, with the URL it first used."""
    given = header or query
    if not given:
        return None
    if not _EVENT_ID.fullmatch(given):
        raise ApiError("invalid_request", "The last event id is not valid")
    return int(given)


@router.get("/events/stream", response_class=EventStreamResponse)
async def stream(
    request: Request,
    last_event_id_header: Annotated[str | None, Header(alias="Last-Event-ID")] = None,
    last_event_id: Annotated[str | None, Query()] = None,
    types: Annotated[str | None, Query(max_length=1000)] = None,
) -> Response:
    context: Context = request.app.state.context
    bus, reads = context.bus, context.reads
    if bus is None or reads is None or bus.closed:
        raise ApiError("stopping", "The service is stopping")
    last_id = _last_event_id(last_event_id_header, last_event_id)
    prefixes = tuple(part for part in (types or "").split(",") if part)
    # Registered here, before the replay query of the response.
    subscriber = bus.subscribe(prefixes)
    return EventStreamResponse(
        bus,
        _Stream(
            subscriber,
            reads=reads,
            redactor=context.redactor,
            clock=context.clock,
            last_id=last_id,
        ),
    )
