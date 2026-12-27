"""The System endpoints, the error envelope and pagination (spec 6.1 to 6.3 and 6.5)."""

import base64
import json
import logging
import platform
from pathlib import Path
from typing import Any

import pytest
from fastapi import APIRouter

from homesentinel.api.errors import ApiError
from homesentinel.api.pagination import Cursor, Limit, decode_cursor, encode_cursor
from homesentinel.db.repos.alerts import raise_alert
from homesentinel.db.writer import WriterBusy
from homesentinel.ids import IdPrefix, is_id
from homesentinel.version import __version__
from tests.service import NOW, code, running_service


async def test_status_reports_what_exists_and_null_for_the_rest(tmp_path: Path) -> None:
    async with running_service(tmp_path) as service, service.local(service.cli_token) as client:
        assert service.context.writer is not None
        await service.context.writer.write(
            raise_alert(type="job_failed", severity="warning", dedupe_key="job_failed:x", title="x")
        )
        service.clock.advance(90_500)
        answer = await client.get("/api/v1/status")
        assert answer.status_code == 200
        body = answer.json()
        size = body["database"].pop("size_bytes")
        assert size == (service.home / "data/homesentinel.db").stat().st_size
        jobs = {job.pop("job"): job for job in body.pop("jobs")}
        assert set(jobs) == {"db.checkpoint", "security.posture_check", "audit.anchor"}
        assert all(
            set(job) == {"last_status", "last_run_at", "next_run_at"} for job in jobs.values()
        )
        assert body == {
            "service": {
                "state": "running",
                "version": __version__,
                "mode": "shadow",
                "started_at": "2026-10-18T14:03:00.000Z",
                "uptime_s": 90,
                "schema_version": 1,
            },
            "presence": None,
            "integrations": [],
            "alerts": {"open": 1, "unseen": 1},
            "actions": None,
            "health_score": None,
            "database": {"writer_queue_depth": 0, "last_backup_at": None, "last_integrity": "ok"},
        }
        assert service.context.started_at == NOW


async def test_version(tmp_path: Path) -> None:
    async with running_service(tmp_path) as service, service.local(service.mcp_token) as client:
        assert (await client.get("/api/v1/version")).json() == {
            "version": __version__,
            "schema_version": 1,
            "git_sha": None,
            "python": platform.python_version(),
            "ui_build": None,
        }


async def test_every_answer_has_an_id_and_is_logged_by_its_template(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    async with running_service(tmp_path) as service, service.local(service.cli_token) as client:
        with caplog.at_level(logging.INFO):
            answers = [
                await client.get("/api/v1/status?token=hidden"),
                await client.get("/api/v1/secret-path"),
                await client.delete("/api/v1/status"),
            ]
        assert code(answers[1]) == code(answers[2]) == (404, "not_found")
        for answer in answers:
            assert is_id(answer.headers["X-Request-Id"].strip(), IdPrefix.REQUEST)
            assert answer.headers["Cache-Control"] == "no-store"
            assert "server" not in answer.headers
        ours = [record for record in caplog.records if record.name.startswith("homesentinel.")]
        lines = [record for record in ours if record.message.startswith("request ")]
        assert lines[0].message == "request method=GET route=/api/v1/status status=200"
        assert lines[1].message == "request method=GET route=- status=404"
        assert vars(lines[0])["principal"].startswith("cli:")
        written = " ".join(record.message for record in ours)
        assert "hidden" not in written and "secret-path" not in written


async def test_the_openapi_route_needs_authentication(tmp_path: Path) -> None:
    async with running_service(tmp_path) as service:
        async with service.local() as client:
            assert code(await client.get("/api/v1/openapi.json")) == (401, "unauthenticated")
        async with service.local(service.mcp_token) as client:
            schema = (await client.get("/api/v1/openapi.json")).json()
            assert "/api/v1/status" in schema["paths"]
            for path in ("/docs", "/redoc", "/openapi.json"):
                assert code(await client.get(path)) == (404, "not_found")


async def test_errors_have_the_envelope_and_no_secret(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    router = APIRouter()
    canary = "HSCANARY-0123456789"

    @router.get("/items")
    async def items(limit: Limit = 50, cursor: Cursor = None) -> dict[str, int]:
        return {"limit": limit}

    @router.get("/fail/{kind}")
    async def fail(kind: str) -> None:
        raise {
            "api": ApiError("conflict", f"it holds {canary}", {"note": canary}),
            "busy": WriterBusy(canary),
        }.get(kind, RuntimeError(canary))

    monkeypatch.setattr("homesentinel.api.v1.status.router", _joined(router))
    async with running_service(tmp_path) as service, service.local(service.cli_token) as client:
        service.redactor.register("router/password", canary)
        assert (await client.get("/api/v1/items", params={"limit": 500})).json() == {"limit": 500}
        invalid = await client.get("/api/v1/items", params={"limit": 501})
        assert code(invalid) == (422, "validation_failed")
        [field] = invalid.json()["error"]["details"]["fields"]
        assert field["field"] == "query.limit"
        for kind, expected in [
            ("api", (409, "conflict")),
            ("busy", (503, "writer_busy")),
            ("other", (500, "internal")),
        ]:
            answer = await client.get(f"/api/v1/fail/{kind}")
            assert code(answer) == expected
            assert canary not in answer.text and "Traceback" not in answer.text


def _joined(extra: APIRouter) -> APIRouter:
    from homesentinel.api.v1 import status

    joined = APIRouter()
    joined.include_router(status.router)
    joined.include_router(extra)
    return joined


QUERY = {"sort": "name", "state": "present"}


@pytest.mark.parametrize("key", ["Küche", 17, 1.5, None, ""])
def test_a_cursor_round_trip(key: Any) -> None:
    cursor = encode_cursor(key, "dev_1", QUERY)
    assert cursor.isascii() and not set(cursor) & set("+/=")
    assert decode_cursor(cursor, dict(reversed(QUERY.items()))) == (key, "dev_1")


def _cursor(value: object) -> str:
    return base64.urlsafe_b64encode(json.dumps(value).encode()).decode().rstrip("=")


@pytest.mark.parametrize(
    "cursor",
    [
        "",
        "%%%",
        "é",
        "AAAA",
        _cursor([]),
        _cursor({"k": 1}),
        _cursor({"k": [1], "i": 1, "q": ""}),
        _cursor({"k": True, "i": 1, "q": ""}),
        _cursor({"k": 2**63, "i": 1, "q": ""}),
        encode_cursor(1, 1, {**QUERY, "sort": "ip"}),
        encode_cursor(1, 1, {}),
    ],
)
def test_another_cursor_is_an_invalid_request(cursor: str) -> None:
    with pytest.raises(ApiError) as refused:
        decode_cursor(cursor, QUERY)
    assert (refused.value.status, refused.value.code) == (400, "invalid_request")
