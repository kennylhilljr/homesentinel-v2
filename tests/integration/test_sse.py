"""The event stream of the running service (spec 6.7, events FR-11)."""

import asyncio
import json
import re
import socket
import sqlite3
import threading
import time
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
import pytest

from homesentinel.api.v1.stream import EventStreamResponse, _Stream
from homesentinel.db.repos import events as repo
from homesentinel.db.writer import CommittedEvent, PendingEvent, WriteResult
from homesentinel.domain.events import EventBus, new_event
from homesentinel.runtime.lifecycle import Hooks
from tests.service import NOW, Service, code, running_service, service_folder

PATH = "/api/v1/events/stream"
DAY = 24 * 3600 * 1000


async def emit(
    service: Service, count: int = 1, *, reason: str = "test", per_op: int = 100, at: int = NOW
) -> list[int]:
    """Commit events and return their ids."""
    assert service.context.writer is not None
    found: list[int] = []
    for start in range(0, count, per_op):
        events = [
            new_event("system.stopping", occurred_at=at, payload={"reason": reason})
            for _ in range(min(per_op, count - start))
        ]

        def op(conn: sqlite3.Connection, events: list[PendingEvent] = events) -> WriteResult[int]:
            last = conn.execute("SELECT COALESCE(MAX(id), 0) FROM events").fetchone()[0]
            return WriteResult(last, events)

        last = await service.context.writer.write(op)
        found += range(last + 1, last + 1 + len(events))
    return found


class Messages:
    """The blocks of one stream; a block ends with an empty line."""

    def __init__(self, response: httpx.Response) -> None:
        self._lines = response.aiter_lines()

    async def block(self) -> list[str]:
        lines: list[str] = []
        async with asyncio.timeout(5):
            async for line in self._lines:
                if not line:
                    return lines
                lines.append(line)
        raise EOFError

    async def event(self) -> dict[str, Any]:
        """Return the data of the next message, after checking its id and event lines."""
        while (block := await self.block())[0].startswith((":", "retry:")):
            pass
        fields = dict(line.split(": ", 1) for line in block)
        data: dict[str, Any] = json.loads(fields["data"])
        assert fields["id"] == str(data["id"]) and fields["event"] == data["type"]
        return data

    async def events(self, count: int) -> list[int]:
        return [(await self.event())["id"] for _ in range(count)]


@asynccontextmanager
async def listen(
    client: httpx.AsyncClient, last: int | None = None, **params: Any
) -> AsyncIterator[Messages]:
    headers = {} if last is None else {"Last-Event-ID": str(last)}
    async with client.stream("GET", PATH, headers=headers, params=params) as response:
        assert response.status_code == 200
        assert response.headers["Content-Type"].startswith("text/event-stream")
        assert response.headers["Cache-Control"] == "no-store"
        messages = Messages(response)
        assert await messages.block() == ["retry: 5000"]
        yield messages


@pytest.mark.at("AT-EVT-14")
async def test_at_evt_14_an_unauthenticated_client_is_refused(tmp_path: Path) -> None:
    async with running_service(tmp_path) as service:
        async with service.local() as client:
            assert code(await client.get(PATH)) == (401, "unauthenticated")
        async with service.local("hs_cli_wrong") as client:
            assert code(await client.get(PATH)) == (401, "unauthenticated")
        async with service.local(service.mcp_token) as client, listen(client) as messages:
            [first] = await emit(service)
            event = await messages.event()
            assert event == {
                "id": first,
                "type": "system.stopping",
                "occurred_at": "2026-10-18T14:03:00.000Z",
                "severity": "info",
                "subject": {"kind": "system", "id": None},
                "device_id": None,
                "payload": {"reason": "test"},
                "evidence": None,
            }


@pytest.mark.at("AT-EVT-02")
async def test_at_evt_02_a_failed_commit_puts_nothing_on_the_stream(tmp_path: Path) -> None:
    async with (
        running_service(tmp_path) as service,
        service.local(service.cli_token) as client,
        listen(client) as messages,
    ):
        assert service.context.writer is not None
        good = new_event("system.stopping", occurred_at=NOW, payload={"reason": "lost"})
        bad = PendingEvent(type="system.stopping", occurred_at=NOW, severity="no such severity")
        with pytest.raises(sqlite3.IntegrityError):
            await service.context.writer.write(lambda conn: WriteResult(None, [good, bad]))
        await emit(service, reason="kept")
        assert (await messages.event())["payload"] == {"reason": "kept"}


@pytest.mark.at("AT-EVT-15")
async def test_at_evt_15_each_event_once_with_an_id_and_heartbeats_without(
    tmp_path: Path,
) -> None:
    async with (
        running_service(tmp_path) as service,
        service.local(service.cli_token) as client,
        listen(client) as messages,
    ):
        expected = await emit(service, 1000)
        assert await messages.events(1000) == expected
        for _ in range(2):
            service.clock.advance(14_999)
            with pytest.raises(TimeoutError):
                async with asyncio.timeout(0.3):
                    await asyncio.shield(pending := asyncio.ensure_future(messages.block()))
            service.clock.advance(1)
            assert await pending == [": keepalive"]
        # Nothing of the thousand is left over.
        [after] = await emit(service)
        assert await messages.events(1) == [after]


@pytest.mark.at("AT-EVT-16")
async def test_at_evt_16_a_reconnect_replays_what_was_missed(tmp_path: Path) -> None:
    async with running_service(tmp_path) as service, service.local(service.cli_token) as client:
        async with listen(client) as messages:
            [last] = await emit(service)
            assert await messages.events(1) == [last]
        missed = await emit(service, 200)
        async with listen(client, last) as messages:
            assert await messages.events(200) == missed
            [live] = await emit(service)
            assert await messages.events(1) == [live]
        # The query parameter does the same; the header of a browser wins over it.
        async with listen(client, last_event_id=missed[-1]) as messages:
            assert await messages.events(1) == [live]
        async with listen(client, missed[-1], last_event_id=last) as messages:
            assert await messages.events(1) == [live]
        for wrong in ("x", "-1", "1" * 19):
            answer = await client.get(PATH, headers={"Last-Event-ID": wrong})
            assert code(answer) == (400, "invalid_request")


@pytest.mark.at("AT-EVT-16")
async def test_at_evt_16_events_during_the_replay_come_once(tmp_path: Path) -> None:
    async with running_service(tmp_path) as service, service.local(service.cli_token) as client:
        ids = await emit(service, 1500)
        emitting = asyncio.create_task(emit(service, 100, per_op=1))
        async with listen(client, ids[0]) as messages:
            seen = await messages.events(1499 + 100)
        assert seen == ids[1:] + await emitting


async def test_the_types_filter_holds_for_replay_and_live(tmp_path: Path) -> None:
    async with running_service(tmp_path) as service, service.local(service.cli_token) as client:
        assert service.context.writer is not None
        paused = new_event(
            "presence.paused", occurred_at=NOW, payload={"paused": True, "actor": "cli:1"}
        )
        [start] = await emit(service)

        async def both() -> None:
            await emit(service)
            await service.context.writer.write(lambda conn: WriteResult(None, [paused]))

        await both()
        async with listen(client, start, types="presence.,alert.") as messages:
            assert (await messages.event())["type"] == "presence.paused"
            await both()
            assert (await messages.event())["type"] == "presence.paused"


@pytest.mark.at("AT-EVT-17")
async def test_at_evt_17_outside_the_window_there_is_one_reset_and_no_replay(
    tmp_path: Path,
) -> None:
    async with running_service(tmp_path) as service, service.local(service.cli_token) as client:
        ids = await emit(service, 10_005, per_op=5000, at=NOW - 3 * DAY)
        service.clock.advance(2 * DAY)
        newest = ids[-1]
        oldest = newest - 9999
        async with listen(client, oldest - 1) as messages:
            reset = await messages.event()
            assert (reset["id"], reset["type"]) == (newest, "stream.reset")
            assert reset["payload"] == {"reason": "outside_window"}
            [live] = await emit(service)
            assert await messages.events(1) == [live]
        oldest += 1  # the window has moved by the live event
        async with listen(client, oldest) as messages:
            assert await messages.events(1) == [oldest + 1]
        async with listen(client, live + 50) as messages:  # as after a restored backup
            reset = await messages.event()
            assert (reset["id"], reset["payload"]) == (live, {"reason": "unknown_id"})


def stalled_client(service: Service) -> socket.socket:
    """A client that asks for the stream and then does not read."""
    sock = socket.socket()
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
    sock.connect(("127.0.0.1", service.port))
    sock.sendall(
        f"GET {PATH} HTTP/1.1\r\nHost: 127.0.0.1:{service.port}\r\n"
        f"Authorization: Bearer {service.cli_token}\r\n\r\n".encode()
    )
    sock.setblocking(False)
    return sock


async def read_to_the_end(sock: socket.socket) -> bytes:
    found = bytearray()
    loop = asyncio.get_running_loop()
    async with asyncio.timeout(10):
        while chunk := await loop.sock_recv(sock, 1 << 16):
            found += chunk
    return bytes(found)


async def subscribed(service: Service) -> None:
    """Wait for the request of the stalled client to reach its handler."""
    assert service.context.bus is not None
    async with asyncio.timeout(5):
        while not service.context.bus._subscribers:  # noqa: ASYNC110  (nothing tells of it)
            await asyncio.sleep(0.01)


@pytest.mark.at("AT-EVT-19")
async def test_at_evt_19_a_stalled_subscriber_slows_nobody_and_resumes_without_a_gap(
    tmp_path: Path,
) -> None:
    async with running_service(tmp_path) as service, service.local(service.cli_token) as client:
        assert service.context.bus is not None
        [first] = await emit(service)
        with stalled_client(service) as stalled:
            await subscribed(service)
            async with listen(client) as messages:
                expected: list[int] = []
                assert len(service.context.bus._subscribers) == 2
                # Until the buffers and the queue of the stalled one are full.
                for _ in range(200):
                    began = time.monotonic()
                    ids = await emit(service, 100, reason="x" * 4000)
                    assert await messages.events(100) == ids
                    assert time.monotonic() - began < 1
                    expected += ids
                    if len(service.context.bus._subscribers) == 1:
                        break
                assert len(service.context.bus._subscribers) == 1
            received = await read_to_the_end(stalled)
        assert b"stream.reset" not in received
        # The ids of the messages that arrived whole.
        complete = received.decode("latin-1").rpartition("\n\n")[0]
        seen = [int(found) for found in re.findall("^id: ([0-9]+)$", complete, re.MULTILINE)]
        assert seen == expected[: len(seen)] and len(seen) < len(expected)
        last = seen[-1] if seen else first
        async with listen(client, last) as messages:
            rest = expected[len(seen) :]
            assert await messages.events(len(rest)) == rest


@pytest.mark.perf
@pytest.mark.slow
@pytest.mark.at("AT-EVT-20")
async def test_at_evt_20_commit_to_receipt_is_under_a_second(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    committed: dict[int, float] = {}

    deliver = EventBus.publish

    def publish(bus: EventBus, events: Sequence[CommittedEvent]) -> None:
        # The writer calls this right after the commit; no client can have the event yet.
        now = time.monotonic()
        committed.update({event.id: now for event in events})
        deliver(bus, events)

    monkeypatch.setattr(EventBus, "publish", publish)
    async with running_service(tmp_path) as service:
        async with service.local(service.cli_token) as client, listen(client) as messages:
            emitting = asyncio.create_task(emit(service, 1000, per_op=1))
            received: dict[int, float] = {}
            for _ in range(1000):
                event = await messages.event()
                received[event["id"]] = time.monotonic()
            await emitting
        latencies = [at - committed[event_id] for event_id, at in received.items()]
        assert len(latencies) == 1000
        assert min(latencies) >= 0
        assert sorted(latencies)[949] < 1


async def test_shutdown_sends_system_stopping_and_ends_the_streams(tmp_path: Path) -> None:
    async with running_service(tmp_path) as service, service.local(service.cli_token) as client:
        with stalled_client(service):
            await subscribed(service)
            async with listen(client) as messages:
                stopping = asyncio.create_task(service.stop())
                assert (await messages.event())["type"] == "system.stopping"
                with pytest.raises(EOFError):
                    await messages.block()
                async with asyncio.timeout(5):
                    await stopping


async def test_a_reload_of_the_tokens_ends_the_open_streams(tmp_path: Path) -> None:
    async with running_service(tmp_path) as service, service.local(service.cli_token) as client:
        async with listen(client) as messages:
            service.store.set("platform/cli_token", "hs_cli_rotated")
            await Hooks().reload_tokens(service.context)  # what SIGHUP runs
            with pytest.raises(EOFError):
                await messages.block()
        assert code(await client.get(PATH)) == (401, "unauthenticated")
        async with service.local("hs_cli_rotated") as renewed, listen(renewed) as messages:
            [after] = await emit(service)
            assert await messages.events(1) == [after]


class HeldReplay:
    """Stands in for the replay query and holds every page after the first until ``go`` is set."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, service: Service, step_ms: int = 0) -> None:
        self.go = threading.Event()
        self.pages = 0  # finished ones
        self._service = service
        self._step_ms = step_ms
        self._replay = repo.replay
        monkeypatch.setattr(repo, "replay", self)

    def __call__(self, conn: sqlite3.Connection, after_id: int, limit: int) -> list[CommittedEvent]:
        self._service.clock.advance(self._step_ms)
        if self.pages:
            self.go.wait(10)
        found = self._replay(conn, after_id, limit)
        self.pages += 1
        return found


async def test_a_reload_of_the_tokens_stops_a_replay_in_progress(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with running_service(tmp_path) as service, service.local(service.cli_token) as client:
        ids = await emit(service, 1200)
        held = HeldReplay(monkeypatch, service)
        async with listen(client, ids[0]) as messages:
            assert await messages.events(500) == ids[1:501]
            service.store.set("platform/cli_token", "hs_cli_rotated")
            await Hooks().reload_tokens(service.context)
            held.go.set()  # the next page is there at once, well within the grace of a shutdown
            await emit(service, reason="after the revocation")
            with pytest.raises(EOFError):
                await messages.block()


async def test_a_revocation_during_the_send_of_a_replay_keepalive_stops_the_next_event(
    tmp_path: Path,
) -> None:
    async with running_service(tmp_path) as service:
        ids = await emit(service, 4)
        context = service.context
        assert context.bus is not None and context.reads is not None
        stream = _Stream(
            context.bus.subscribe(),
            reads=context.reads,
            redactor=context.redactor,
            clock=service.clock,
            last_id=ids[0],
        )
        sent: list[bytes] = []
        suspended, unblock = asyncio.Event(), asyncio.Event()

        async def receive() -> dict[str, Any]:
            await asyncio.Event().wait()  # the client stays
            raise AssertionError

        async def send(message: Any) -> None:
            body = message.get("body", b"")
            if body:
                sent.append(body)
            if body.startswith(b"id: "):
                service.clock.advance(15_000)  # so a keepalive is due before the next event
            if body.startswith(b": keepalive"):
                suspended.set()
                await unblock.wait()

        response = asyncio.ensure_future(
            EventStreamResponse(context.bus, stream)({"type": "http"}, receive, send)
        )
        async with asyncio.timeout(5):
            await suspended.wait()
            # In one turn of the loop, so the writer runs before the response can cancel it.
            unblock.set()
            context.bus.revoke()
            await response
        assert [body.split(b"\n")[0] for body in sent] == [
            b"retry: 5000",
            f"id: {ids[1]}".encode(),
            b": keepalive",
        ]


@pytest.mark.at("AT-EVT-15")
async def test_at_evt_15_heartbeats_go_on_during_a_replay(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with running_service(tmp_path) as service, service.local(service.cli_token) as client:
        ids = await emit(service, 1200)
        held = HeldReplay(monkeypatch, service, step_ms=15_000)
        # No stored event passes the filter, so the replay itself sends nothing.
        async with listen(client, ids[0], types="presence.") as messages:
            try:
                assert await messages.block() == [": keepalive"]  # for the first page
                assert await messages.block() == [": keepalive"]  # while the second is read
                assert held.pages == 1
            finally:
                held.go.set()
            assert await messages.block() == [": keepalive"]


async def test_a_published_event_is_what_was_stored(tmp_path: Path) -> None:
    seen: list[CommittedEvent] = []
    async with service_folder(tmp_path) as service:
        await service.start(hooks=Hooks(publish=seen.extend))
        assert [event.type for event in seen] == ["system.started"]
        service.redactor.register("router/password", "HSCANARY-0123456789")
        async with service.local(service.cli_token) as client, listen(client) as messages:
            await emit(service, reason="HSCANARY-0123456789")
            assert "HSCANARY" not in json.dumps(await messages.event())
