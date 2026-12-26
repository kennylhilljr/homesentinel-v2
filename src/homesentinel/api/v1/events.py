"""The event listing (spec 6.5), the latest first."""

import asyncio
from dataclasses import asdict
from typing import TYPE_CHECKING, Annotated, Any

from fastapi import APIRouter, Query, Request
from pydantic import BaseModel

from homesentinel.api.errors import ApiError
from homesentinel.api.pagination import (
    DEFAULT_LIMIT,
    Cursor,
    Limit,
    Page,
    decode_cursor,
    encode_cursor,
)
from homesentinel.db.repos.events import EventFilter, list_events
from homesentinel.db.writer import CommittedEvent
from homesentinel.domain.events import envelope
from homesentinel.timeutil import from_rfc3339

if TYPE_CHECKING:
    from homesentinel.runtime.lifecycle import Context

router = APIRouter(tags=["Events"])

Text = Annotated[str | None, Query(max_length=200)]
EventId = Annotated[int | None, Query(ge=-(2**63), lt=2**63)]  # imported events are negative


class Subject(BaseModel):
    kind: str | None
    id: str | None


class Event(BaseModel):
    id: int
    type: str
    occurred_at: str
    severity: str
    subject: Subject
    device_id: str | None
    payload: dict[str, Any]
    evidence: Any


def _time(name: str, text: str | None) -> int | None:
    if text is None:
        return None
    try:
        return from_rfc3339(text)
    except ValueError:
        raise ApiError("invalid_request", f"{name} must be an RFC 3339 time") from None


@router.get("/events")
async def events(
    request: Request,
    type: Text = None,
    device_id: Text = None,
    subject_kind: Text = None,
    subject_id: Text = None,
    since: Text = None,
    until: Text = None,
    after_id: EventId = None,
    limit: Limit = DEFAULT_LIMIT,
    cursor: Cursor = None,
) -> Page[Event]:
    context: Context = request.app.state.context
    reads = context.reads
    if reads is None:  # the shutdown clears it
        raise ApiError("stopping", "The service is stopping")
    wanted = EventFilter(
        type=type,
        device_id=device_id,
        subject_kind=subject_kind,
        subject_id=subject_id,
        since=_time("since", since),
        until=_time("until", until),
        after_id=after_id,
    )
    query = asdict(wanted)
    before = None
    if cursor is not None:
        key, row_id = decode_cursor(cursor, query)
        if not isinstance(key, int) or not isinstance(row_id, int):
            raise ApiError("invalid_request", "The cursor is not valid")
        before = key, row_id

    def read() -> list[CommittedEvent]:
        with reads.connection() as conn:
            return list_events(conn, wanted, before=before, limit=limit + 1)

    found = await asyncio.to_thread(read)
    shown = found[:limit]
    more = len(found) > limit
    return Page[Event](
        items=[
            Event.model_validate(context.redactor.api_response(envelope(event))) for event in shown
        ],
        next_cursor=encode_cursor(shown[-1].occurred_at, shown[-1].id, query) if more else None,
    )
