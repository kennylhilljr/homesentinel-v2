"""``GET /events`` (spec 6.3 and 6.5)."""

from pathlib import Path
from typing import Any

from homesentinel.db.writer import WriteResult
from homesentinel.domain.events import new_event
from tests.service import NOW, Service, code, running_service

PATH = "/api/v1/events"
DEVICE = "dev_01J00000000000000000000000"


async def add(service: Service) -> None:
    """Two device events and, earlier in time, an imported one."""
    assert service.context.writer is not None
    events = [
        new_event(
            "device.forgotten",
            occurred_at=NOW + offset,
            payload={"primary_mac": "00:00:5e:00:53:01", "actor": "cli:1"},
            subject_id=DEVICE,
            device_id=DEVICE,
        )
        for offset in (1000, 2000)
    ]
    await service.context.writer.write(lambda conn: WriteResult(None, events))
    await service.context.writer.write(
        lambda conn: WriteResult(
            conn.execute(
                "INSERT INTO events (id, type, occurred_at, severity, payload_json, imported)"
                " VALUES (-1, 'device.present', ?, 'info', '{}', 1)",
                (NOW - 1000,),
            )
        )
    )


async def test_the_listing_filters_and_pages(tmp_path: Path) -> None:
    async with running_service(tmp_path) as service, service.local(service.mcp_token) as client:
        await add(service)

        async def ids(**params: Any) -> list[int]:
            answer = await client.get(PATH, params=params)
            assert answer.status_code == 200
            return [item["id"] for item in answer.json()["items"]]

        assert await ids() == [3, 2, 1, -1]  # 1 is system.started
        assert await ids(type="device.*") == [3, 2, -1]
        assert await ids(type="system.started") == [1]
        assert await ids(device_id=DEVICE) == [3, 2]
        assert await ids(subject_kind="device", subject_id=DEVICE) == [3, 2]
        since, until = "2026-10-18T14:03:00.000Z", "2026-10-18T14:03:02.000Z"
        assert await ids(since=since, until=until) == [2, 1]
        assert await ids(after_id=2) == [3]

        first = (await client.get(PATH, params={"limit": 3})).json()
        assert set(first) == {"items", "next_cursor"}
        assert first["items"][0] == {
            "id": 3,
            "type": "device.forgotten",
            "occurred_at": "2026-10-18T14:03:02.000Z",
            "severity": "notice",
            "subject": {"kind": "device", "id": DEVICE},
            "device_id": DEVICE,
            "payload": {"primary_mac": "00:00:5e:00:53:01", "actor": "cli:1"},
            "evidence": None,
        }
        second = (
            await client.get(PATH, params={"limit": 3, "cursor": first["next_cursor"]})
        ).json()
        assert [item["id"] for item in second["items"]] == [-1]
        assert second["next_cursor"] is None

        other = await client.get(PATH, params={"type": "x", "cursor": first["next_cursor"]})
        assert code(other) == (400, "invalid_request")
        assert code(await client.get(PATH, params={"since": "today"})) == (400, "invalid_request")
        assert code(await client.get(PATH, params={"limit": 501})) == (422, "validation_failed")


async def test_the_listing_needs_authentication(tmp_path: Path) -> None:
    async with running_service(tmp_path) as service, service.local() as client:
        assert code(await client.get(PATH)) == (401, "unauthenticated")


async def test_the_openapi_schema_has_both_event_endpoints(tmp_path: Path) -> None:
    async with running_service(tmp_path) as service, service.local(service.cli_token) as client:
        paths = (await client.get("/api/v1/openapi.json")).json()["paths"]
        assert PATH in paths
        stream = paths[f"{PATH}/stream"]["get"]["responses"]["200"]
        assert "text/event-stream" in stream["content"]
