"""Cursor pagination (spec 6.3)."""

import base64
import hashlib
import json
from collections.abc import Mapping
from typing import Annotated, Any

from fastapi import Query
from pydantic import BaseModel

from homesentinel.api.errors import ApiError

DEFAULT_LIMIT = 50
MAX_LIMIT = 500

type SortKey = str | int | float | None

Limit = Annotated[int, Query(ge=1, le=MAX_LIMIT)]
Cursor = Annotated[str | None, Query(max_length=2000)]

_INTEGER_LIMIT = 2**63  # of SQLite


class Page[T](BaseModel):
    items: list[T]
    next_cursor: str | None


class CountedPage[T](Page[T]):
    """The page of ``/devices``, ``/alerts`` and ``/actions``."""

    total: int


def _digest(query: Mapping[str, Any]) -> str:
    text = json.dumps(query, sort_keys=True, default=str)
    return hashlib.sha256(text.encode()).hexdigest()[:16]


def encode_cursor(key: SortKey, row_id: str | int, query: Mapping[str, Any]) -> str:
    """Return the cursor after a row. ``query`` holds the sort and every filter in use."""
    text = json.dumps({"k": key, "i": row_id, "q": _digest(query)}, separators=(",", ":"))
    return base64.urlsafe_b64encode(text.encode()).decode().rstrip("=")


def decode_cursor(cursor: str, query: Mapping[str, Any]) -> tuple[SortKey, str | int]:
    """Return the sort key and id of the last row. Raises ``ApiError`` for any other text."""
    try:
        padded = cursor + "=" * (-len(cursor) % 4)
        found = json.loads(base64.b64decode(padded, altchars=b"-_", validate=True))
        key, row_id, digest = found["k"], found["i"], found["q"]
    except (ValueError, TypeError, KeyError, RecursionError):
        raise ApiError("invalid_request", "The cursor is not valid") from None
    if (
        type(key) not in (str, int, float, type(None))
        or type(row_id) not in (str, int)
        or any(type(part) is int and abs(part) >= _INTEGER_LIMIT for part in (key, row_id))
    ):
        raise ApiError("invalid_request", "The cursor is not valid")
    if digest != _digest(query):
        raise ApiError("invalid_request", "The cursor belongs to another sort or filter")
    return key, row_id
