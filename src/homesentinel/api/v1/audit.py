"""The audit endpoints (spec 6.5): the listing, the chain check and the events of the CLI."""

import asyncio
import json
import sqlite3
from dataclasses import asdict
from typing import TYPE_CHECKING, Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, ConfigDict, model_validator

from homesentinel.api.auth import Principal, PrincipalKind
from homesentinel.api.errors import ApiError
from homesentinel.api.pagination import (
    DEFAULT_LIMIT,
    Cursor,
    Limit,
    Page,
    decode_cursor,
    encode_cursor,
)
from homesentinel.db.connection import ReadPool
from homesentinel.db.repos import audit
from homesentinel.domain.audit import ActorKind, Category, CliEvent, Verification, cli_entry
from homesentinel.timeutil import from_rfc3339, to_rfc3339

if TYPE_CHECKING:
    from homesentinel.runtime.lifecycle import Context

router = APIRouter(tags=["Audit"])

Text = Annotated[str | None, Query(max_length=200)]
FromSeq = Annotated[int, Query(ge=1, lt=2**63)]


class AuditEntry(BaseModel):
    seq: int
    at: str
    actor_kind: str
    actor_id: str
    category: str
    action: str
    target: str | None
    outcome: str
    detail: Any
    prev_hash: str
    hash: str


class AuditCheck(BaseModel):
    ok: bool
    checked: int
    head_seq: int
    head_hash: str
    first_bad_seq: int | None


class CliReport(BaseModel):
    """The sender chooses no actor and no time."""

    model_config = ConfigDict(extra="forbid")

    event: CliEvent
    scope: Literal["cli", "mcp"] | None = None

    @model_validator(mode="after")
    def scope_of_a_rotation_only(self) -> "CliReport":
        if (self.scope is None) == (self.event is CliEvent.TOKEN_ROTATED):
            raise ValueError("scope belongs to token_rotated, and only to it")
        return self


class Recorded(BaseModel):
    seq: int


def _reads(context: "Context") -> ReadPool:
    if context.reads is None:  # the shutdown clears it
        raise ApiError("stopping", "The service is stopping")
    return context.reads


def _time(name: str, text: str | None) -> int | None:
    if text is None:
        return None
    try:
        return from_rfc3339(text)
    except ValueError:
        raise ApiError("invalid_request", f"{name} must be an RFC 3339 time") from None


def _entry(row: sqlite3.Row) -> dict[str, Any]:
    entry = dict(row)
    try:
        entry["detail"] = json.loads(entry.pop("detail_json"))
        json.dumps(entry["detail"], ensure_ascii=False).encode()  # an answer can hold it
    except (TypeError, ValueError, RecursionError):  # altered; `verify` names the entry
        entry["detail"] = None
    try:
        entry["at"] = to_rfc3339(entry["at"])
    except (TypeError, OverflowError):
        entry["at"] = str(entry["at"])
    return entry


@router.get("/audit")
async def entries(
    request: Request,
    category: Category | None = None,
    actor_kind: ActorKind | None = None,
    since: Text = None,
    until: Text = None,
    limit: Limit = DEFAULT_LIMIT,
    cursor: Cursor = None,
) -> Page[AuditEntry]:
    context: Context = request.app.state.context
    reads = _reads(context)
    wanted = audit.AuditFilter(
        category=category,
        actor_kind=actor_kind,
        since=_time("since", since),
        until=_time("until", until),
    )
    query = asdict(wanted)
    before = None
    if cursor is not None:
        key, _ = decode_cursor(cursor, query)
        if not isinstance(key, int):
            raise ApiError("invalid_request", "The cursor is not valid")
        before = key

    def read() -> list[sqlite3.Row]:
        with reads.connection() as conn:
            return audit.list_entries(conn, wanted, before=before, limit=limit + 1)

    found = await asyncio.to_thread(read)
    shown = found[:limit]
    more = len(found) > limit
    return Page[AuditEntry](
        items=[
            AuditEntry.model_validate(context.redactor.api_response(_entry(row))) for row in shown
        ],
        next_cursor=encode_cursor(shown[-1]["seq"], shown[-1]["seq"], query) if more else None,
    )


@router.get("/audit/verify")
async def verify(request: Request, from_seq: FromSeq = 1) -> AuditCheck:
    reads = _reads(request.app.state.context)

    def read() -> tuple[Verification, tuple[int, str]]:
        with reads.connection() as conn:
            conn.execute("BEGIN")  # one snapshot for both; the pool ends it
            return audit.verify(conn, from_seq), audit.head(conn)

    found, (head_seq, head_hash) = await asyncio.to_thread(read)
    return AuditCheck(
        ok=found.ok,
        checked=found.checked,
        head_seq=head_seq,
        head_hash=head_hash,
        first_bad_seq=found.first_bad_seq,
    )


def _owner_cli(request: Request) -> Principal:
    # The middleware has refused and audited every other principal; this fails closed.
    principal: Principal = request.state.principal
    if principal.kind is not PrincipalKind.OWNER_CLI:
        raise ApiError("forbidden", "Only the CLI of the owner may report these events")
    return principal


@router.post("/audit/cli-events")
async def cli_event(
    request: Request, report: CliReport, principal: Annotated[Principal, Depends(_owner_cli)]
) -> Recorded:
    context: Context = request.app.state.context
    if context.writer is None:
        raise ApiError("stopping", "The service is stopping")
    entry = cli_entry(
        report.event, actor_id=principal.actor_id, at=context.clock.now_ms(), scope=report.scope
    )
    return Recorded(seq=await context.writer.write(audit.append_op(entry, context.redactor)))
