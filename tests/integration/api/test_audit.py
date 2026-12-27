"""The audit endpoints and what the service writes into the log (spec 6.5 and 8.6)."""

import asyncio
import json
import logging
import sqlite3
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, closing
from pathlib import Path
from typing import Any

import httpx
import pytest

from homesentinel.db.repos import audit
from homesentinel.db.writer import WriteResult
from homesentinel.domain.audit import ActorKind, Category, NewEntry, Outcome
from homesentinel.runtime.jobs import audit_anchor
from homesentinel.runtime.lifecycle import Hooks
from tests.service import IDENTITY, NOW, ORIGIN, OWNER, Service, code, service_folder

AUDIT = "/api/v1/audit"
VERIFY = "/api/v1/audit/verify"
CLI_EVENTS = "/api/v1/audit/cli-events"
STATUS = "/api/v1/status"
BROWSER = IDENTITY | {"Origin": ORIGIN, "X-HS-CSRF": "1"}
GUEST = {"Tailscale-User-Login": "guest@example.invalid"}


@asynccontextmanager
async def audited_service(root: Path) -> AsyncIterator[Service]:
    """The service with its own audit of refused requests, not the one of ``Service``."""
    async with service_folder(root) as service:
        await service.start(hooks=Hooks())
        yield service


def rows(service: Service) -> list[dict[str, Any]]:
    with closing(sqlite3.connect(service.home / "data" / "homesentinel.db")) as conn:
        conn.row_factory = sqlite3.Row
        return [dict(row) for row in conn.execute("SELECT * FROM audit_log ORDER BY seq")]


async def report(service: Service, **body: Any) -> httpx.Response:
    async with service.local(service.cli_token) as client:
        return await client.post(CLI_EVENTS, json=body)


# One request for each audited operation that exists now. Later units add theirs.
OPERATIONS: dict[str, tuple[dict[str, Any] | None, tuple[str, str, str, str]]] = {
    "authentication failure": (None, ("system", "auth", "auth.failed", "denied")),
    **{
        event: ({"event": event}, ("owner_cli", category, action, outcome))
        for event, category, action, outcome in [
            ("pin_failed", "auth", "pin.failed", "denied"),
            ("pin_set", "credential", "pin.set", "ok"),
            ("pin_changed", "credential", "pin.changed", "ok"),
            ("service_installed", "control", "service.install", "ok"),
            ("service_upgraded", "control", "service.upgrade", "ok"),
            ("service_rolled_back", "control", "service.rollback", "ok"),
            ("service_uninstalled", "control", "service.uninstall", "ok"),
        ]
    },
    "token_rotated": (
        {"event": "token_rotated", "scope": "mcp"},
        ("owner_cli", "credential", "token.rotated", "ok"),
    ),
}


@pytest.mark.at("AT-PLAT-57", "AT-PLAT-58")
@pytest.mark.parametrize("name", OPERATIONS)
async def test_at_plat_57_each_operation_writes_exactly_one_entry(
    tmp_path: Path, name: str
) -> None:
    body, expected = OPERATIONS[name]
    async with audited_service(tmp_path) as service:
        if body is None:
            async with service.local("hs_cli_wrong") as client:
                assert code(await client.get(STATUS)) == (401, "unauthenticated")
        else:
            answer = await report(service, **body)
            assert (answer.status_code, answer.json()) == (200, {"seq": 1})
        [row] = rows(service)
        assert (row["actor_kind"], row["category"], row["action"], row["outcome"]) == expected
        assert row["at"] == NOW
        assert row["target"] == (body or {}).get("scope")
        if body is not None:
            assert row["actor_id"].startswith("cli:") and len(row["actor_id"]) == 12
        async with service.local(service.cli_token) as client:
            checked = (await client.get(VERIFY)).json()
            [shown] = (await client.get(AUDIT)).json()["items"]
        assert checked == {
            "ok": True,
            "checked": 1,
            "head_seq": 1,
            "head_hash": row["hash"],
            "first_bad_seq": None,
        }
        # Nothing of an entry is lost to the redaction of responses.
        assert shown["detail"] == json.loads(row["detail_json"])
        for field in ("seq", "actor_id", "category", "action", "target", "prev_hash", "hash"):
            assert shown[field] == row[field], field


async def test_only_the_owner_cli_reports_events(tmp_path: Path) -> None:
    async with audited_service(tmp_path) as service:
        body = {"event": "pin_set"}
        async with service.local(service.mcp_token) as client:
            assert code(await client.post(CLI_EVENTS, json=body)) == (403, "scope_denied")
        async with service.proxy(BROWSER) as client:
            assert code(await client.post(CLI_EVENTS, json=body)) == (403, "forbidden")
            assert code(await client.post(CLI_EVENTS, json={})) == (403, "forbidden")
        async with service.proxy(IDENTITY) as client:
            assert (await client.get(AUDIT)).status_code == 200
        async with service.local() as client:
            assert code(await client.post(CLI_EVENTS, json=body)) == (401, "unauthenticated")
        assert {row["action"] for row in rows(service)} == {"auth.failed"}


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"event": "backup_done"},
        {"event": "pin_set", "actor_id": "ui:someone"},
        {"event": "pin_set", "at": 1},
        {"event": "pin_set", "scope": "cli"},
        {"event": "token_rotated"},
        {"event": "token_rotated", "scope": "all"},
    ],
)
async def test_the_list_of_events_is_closed(tmp_path: Path, body: dict[str, Any]) -> None:
    async with audited_service(tmp_path) as service:
        assert code(await report(service, **body)) == (422, "validation_failed")
        assert rows(service) == []


@pytest.mark.at("AT-PLAT-40")
async def test_at_plat_40_twenty_parallel_posts_all_commit(tmp_path: Path) -> None:
    async with audited_service(tmp_path) as service:
        answers = await asyncio.gather(*(report(service, event="pin_failed") for _ in range(20)))
        assert [answer.status_code for answer in answers] == [200] * 20
        assert sorted(answer.json()["seq"] for answer in answers) == list(range(1, 21))
        async with service.local(service.cli_token) as client:
            checked = (await client.get(VERIFY)).json()
        assert (checked["ok"], checked["checked"]) == (True, 20)


@pytest.mark.at("AT-PLAT-45")
async def test_at_plat_45_the_failures_are_audited(tmp_path: Path) -> None:
    async with audited_service(tmp_path) as service:
        async with service.local("hs_cli_wrong") as client:
            answers = [(await client.get(STATUS)).status_code for _ in range(13)]
        assert answers == [401] * 10 + [429] * 3
        written = rows(service)
        reasons = [json.loads(row["detail_json"])["reason"] for row in written]
        assert reasons == ["bad_token"] * 10 + ["rate_limited"]
        assert "hs_cli_wrong" not in json.dumps(written)


async def test_denials_on_the_proxy_listener_are_audited_once_a_minute(tmp_path: Path) -> None:
    async with audited_service(tmp_path) as service:
        async with service.proxy(GUEST) as client:
            for _ in range(3):
                assert (await client.get(STATUS)).status_code == 403
        [row] = rows(service)
        assert (row["actor_kind"], row["actor_id"]) == ("owner_ui", "ui:guest@example.invalid")
        assert json.loads(row["detail_json"])["listener"] == "proxy"
        service.clock.advance(60_000)
        async with service.proxy(GUEST) as client:
            await client.get(STATUS)
        assert len(rows(service)) == 2


async def test_the_listing_filters_and_pages(tmp_path: Path) -> None:
    async with audited_service(tmp_path) as service:
        for event in ("pin_set", "pin_failed", "pin_changed"):
            await report(service, event=event)
            service.clock.advance(1000)
        async with service.local(service.mcp_token) as client:

            async def actions(**query: Any) -> list[str]:
                answer = await client.get(AUDIT, params=query)
                return [item["action"] for item in answer.json()["items"]]

            assert await actions() == ["pin.changed", "pin.failed", "pin.set"]
            assert await actions(category="auth") == ["pin.failed"]
            assert await actions(actor_kind="system") == []
            first = (await client.get(AUDIT, params={"limit": 1})).json()
            at = first["items"][0]["at"]
            assert await actions(since=at) == ["pin.changed"]
            assert await actions(until=at) == ["pin.failed", "pin.set"]
            second = await actions(limit=2, cursor=first["next_cursor"])
            assert second == ["pin.failed", "pin.set"]
            assert (await client.get(AUDIT, params={"limit": 3})).json()["next_cursor"] is None
            for query, expected in [
                ({"category": "service"}, (422, "validation_failed")),
                ({"since": "yesterday"}, (400, "invalid_request")),
                ({"category": "auth", "cursor": first["next_cursor"]}, (400, "invalid_request")),
                ({"cursor": "nonsense"}, (400, "invalid_request")),
            ]:
                assert code(await client.get(AUDIT, params=query)) == expected, query
            assert code(await client.get(VERIFY, params={"from_seq": 0})) == (
                422,
                "validation_failed",
            )


@pytest.mark.at("AT-PLAT-17")
async def test_a_broken_chain_is_named_and_does_not_block_the_start(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    async with audited_service(tmp_path) as service:
        for _ in range(3):
            await report(service, event="pin_set")
        await service.stop()
        database = service.home / "data" / "homesentinel.db"
        with closing(sqlite3.connect(database)) as conn:
            conn.execute("DROP TRIGGER audit_log_no_update")
            conn.execute("UPDATE audit_log SET detail_json = 'not json' WHERE seq = 2")
            conn.commit()
        with caplog.at_level(logging.ERROR):
            await service.start(hooks=Hooks())
        assert "audit_chain_broken first_bad_seq=2" in caplog.text
        with closing(sqlite3.connect(database)) as conn:
            assert conn.execute("SELECT type FROM alerts").fetchall() == [("audit_chain_broken",)]
        async with service.local(service.cli_token) as client:
            checked = (await client.get(VERIFY)).json()
            assert (checked["ok"], checked["first_bad_seq"], checked["head_seq"]) == (False, 2, 3)
            shown = (await client.get(AUDIT)).json()["items"]
            assert [item["detail"] for item in shown] == [{}, None, {}]


async def test_the_anchor_job_logs_the_head(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    async with audited_service(tmp_path) as service:
        context = service.context
        assert context.writer is not None and context.reads is not None
        assert context.scheduler is not None and "audit.anchor" in context.scheduler.job_ids
        entry = NewEntry(
            at=NOW,
            actor_kind=ActorKind.SYSTEM,
            actor_id="system",
            category=Category.BACKUP,
            action="backup.test",
            outcome=Outcome.OK,
        )
        await context.writer.write(audit.append_op(entry, context.redactor))
        with caplog.at_level(logging.INFO):
            await audit_anchor(context.reads)()
        head = rows(service)[-1]["hash"]
        assert f"audit_anchor audit_head_seq=1 audit_head_hash={head}" in caplog.text


async def test_the_refused_owner_ui_is_audited_once_a_minute(tmp_path: Path) -> None:
    async with audited_service(tmp_path) as service, service.proxy(BROWSER) as client:
        for _ in range(3):
            answer = await client.post(CLI_EVENTS, json={"event": "pin_set"})
            assert code(answer) == (403, "forbidden")
        [row] = rows(service)
        assert (row["actor_kind"], row["actor_id"]) == ("owner_ui", f"ui:{OWNER}")
        assert (row["action"], row["outcome"]) == ("auth.failed", "denied")
        assert json.loads(row["detail_json"])["reason"] == "cli_only"


async def test_a_known_login_stays_the_actor_of_every_refusal(tmp_path: Path) -> None:
    async with audited_service(tmp_path) as service:
        async with service.proxy(GUEST) as client:
            answers = [(await client.get(STATUS)).status_code for _ in range(11)]
        assert answers == [403] * 10 + [429]
        async with service.proxy(IDENTITY | {"Authorization": "Bearer hs_cli_wrong"}) as client:
            assert code(await client.get(STATUS)) == (401, "unauthenticated")
        found = [
            (json.loads(row["detail_json"])["reason"], row["actor_kind"], row["actor_id"])
            for row in rows(service)
        ]
        assert found == [
            ("login_not_allowed", "owner_ui", "ui:guest@example.invalid"),
            ("rate_limited", "owner_ui", "ui:guest@example.invalid"),
            ("token_on_proxy", "owner_ui", f"ui:{OWNER}"),
        ]


@pytest.mark.at("AT-PLAT-17")
@pytest.mark.parametrize(
    "change",
    [
        "hash = x'ff'",
        "hash = CAST(x'ff' AS TEXT)",
        "actor_id = x'ff'",
        "at = 'never'",
        "detail_json = x'ff'",
        """detail_json = '{"a":"\\ud800"}'""",
    ],
)
async def test_a_malformed_head_is_named_shown_and_does_not_stop_the_log(
    tmp_path: Path, change: str
) -> None:
    async with audited_service(tmp_path) as service:
        for _ in range(2):
            await report(service, event="pin_set")
        with closing(sqlite3.connect(service.home / "data" / "homesentinel.db")) as conn:
            conn.execute("DROP TRIGGER audit_log_no_update")
            conn.execute(f"UPDATE audit_log SET {change} WHERE seq = 2")  # noqa: S608
            conn.commit()
        async with service.local(service.cli_token) as client:
            for head_seq in (2, 3):
                answer = await client.get(VERIFY)
                assert answer.status_code == 200
                checked = answer.json()
                assert (checked["ok"], checked["first_bad_seq"]) == (False, 2)
                assert (checked["checked"], checked["head_seq"]) == (1, head_seq)
                listed = await client.get(AUDIT)
                assert listed.status_code == 200
                assert len(listed.json()["items"]) == head_seq
                if head_seq == 2:
                    later = await report(service, event="pin_set")
                    assert (later.status_code, later.json()) == (200, {"seq": 3})


@pytest.mark.at("AT-PLAT-59")
@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE audit_log SET outcome = 'failed' WHERE seq = 1",
        "DELETE FROM audit_log WHERE seq = 1",
    ],
)
async def test_at_plat_59_the_writer_cannot_change_or_remove_an_entry(
    tmp_path: Path, statement: str
) -> None:
    """The part of M0-12; M1-12 adds the retention run."""
    async with audited_service(tmp_path) as service:
        for _ in range(2):
            await report(service, event="pin_set")
        before = rows(service)
        context = service.context
        assert context.writer is not None
        entry = NewEntry(
            at=NOW,
            actor_kind=ActorKind.SYSTEM,
            actor_id="system",
            category=Category.SETTINGS,
            action="settings.test",
            outcome=Outcome.OK,
        )

        def op(conn: sqlite3.Connection) -> WriteResult[None]:
            audit.append(conn, entry, context.redactor)
            conn.execute(statement)
            return WriteResult(None)

        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            await context.writer.write(op)
        assert rows(service) == before  # the entry goes with the change that failed
        assert (await report(service, event="pin_set")).json() == {"seq": 3}
        async with service.local(service.cli_token) as client:
            checked = (await client.get(VERIFY)).json()
        assert (checked["ok"], checked["checked"]) == (True, 3)
