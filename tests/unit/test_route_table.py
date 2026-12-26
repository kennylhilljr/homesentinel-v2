"""The route table: no duplicates, and a literal path wins over a parameter (events FR-10.10)."""

import re
from collections.abc import Iterator
from contextlib import suppress
from itertools import combinations
from pathlib import Path
from typing import Any

import pytest
from fastapi import APIRouter, FastAPI
from fastapi.routing import iter_route_contexts

from homesentinel.runtime.app import create_app
from homesentinel.runtime.lifecycle import Context
from homesentinel.secrets.redact import Redactor
from homesentinel.timeutil import ManualClock

type Route = tuple[str, str]  # method and path template


def route_table(app: FastAPI) -> list[Route]:
    return [
        (method, route.path or "")
        for route in iter_route_contexts(app.routes)
        for method in sorted((route.methods or set()) - {"HEAD"})
    ]


def duplicates(table: list[Route]) -> set[Route]:
    """Two templates that differ only in the names of their parameters are the same path."""
    plain = [(method, re.sub(r"{[^}]*}", "{}", path)) for method, path in table]
    return {route for route in plain if plain.count(route) > 1}


def overlaps(table: list[Route]) -> Iterator[tuple[str, str, str]]:
    """Yield the method, a path that two routes match, and the template that must win.

    That is the one with a literal at the first position where only one of them has it.
    """
    for (method, first), (other_method, second) in combinations(table, 2):
        parts = list(zip(first.split("/"), second.split("/"), strict=False))
        if method != other_method or first.count("/") != second.count("/"):
            continue
        if any(a != b and "{" not in a + b for a, b in parts):
            continue
        mixed = [(a, b) for a, b in parts if ("{" in a) != ("{" in b)]
        if mixed:
            path = "/".join(
                "x" if "{" in a and "{" in b else a if "{" in b else b for a, b in parts
            )
            yield method, path, second if "{" in mixed[0][0] else first


async def served_by(app: FastAPI, method: str, path: str) -> str | None:
    """Return the template that serves a request.

    The routes run in an app of their own: no middleware refuses the request, and a handler finds
    no service that it could change.
    """
    bare = FastAPI(openapi_url=None, docs_url=None, redoc_url=None, redirect_slashes=False)
    bare.router.routes[:] = app.router.routes
    scope: dict[str, Any] = {
        "type": "http", "method": method, "path": path, "raw_path": path.encode(),
        "root_path": "", "query_string": b"", "headers": [], "scheme": "http",
        "server": ("127.0.0.1", 1), "client": None, "http_version": "1.1",
    }  # fmt: skip

    async def receive() -> dict[str, Any]:
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message: Any) -> None: ...

    with suppress(Exception):
        await bare(scope, receive, send)
    names = {id(route.original_route): route.path for route in iter_route_contexts(app.routes)}
    return names.get(id(scope.get("route")))


async def wrong_precedence(app: FastAPI) -> list[tuple[str, str, str | None]]:
    return [
        (method, path, winner)
        for method, path, expected in overlaps(route_table(app))
        if (winner := await served_by(app, method, path)) != expected
    ]


@pytest.fixture
def app(tmp_path: Path) -> FastAPI:
    return create_app(Context(tmp_path, ManualClock(), Redactor(), None))


@pytest.mark.at("AT-EVT-12")
async def test_at_evt_12_the_route_table_has_no_duplicate_and_no_wrong_overlap(
    app: FastAPI,
) -> None:
    table = route_table(app)
    assert {
        ("GET", "/api/v1/healthz"),
        ("GET", "/api/v1/status"),
        ("GET", "/api/v1/version"),
        ("GET", "/api/v1/openapi.json"),
    } <= set(table)
    assert all(path.startswith("/api/v1/") for _, path in table)
    assert duplicates(table) == set()
    assert await wrong_precedence(app) == []


def planted(*paths: str) -> FastAPI:
    router, app = APIRouter(), FastAPI(openapi_url=None, docs_url=None, redoc_url=None)

    for path in paths:

        async def handler() -> None: ...

        router.add_api_route(path, handler, methods=["GET"])
    app.include_router(router, prefix="/p")
    return app


@pytest.mark.at("AT-EVT-12")
async def test_at_evt_12_the_check_finds_what_it_should() -> None:
    assert duplicates(route_table(planted("/a/{x}", "/a/{y}"))) == {("GET", "/p/a/{}")}
    assert await wrong_precedence(planted("/a/seen", "/a/{x}")) == []
    assert await wrong_precedence(planted("/a/{x}", "/a/seen")) == [
        ("GET", "/p/a/seen", "/p/a/{x}")
    ]
    crossed = planted("/{x}/b", "/a/{y}")
    assert await wrong_precedence(crossed) == [("GET", "/p/a/b", "/p/{x}/b")]
    assert list(overlaps(route_table(planted("/a/{x}", "/b/{x}", "/a/{x}/c")))) == []


def test_the_interactive_docs_are_off(app: FastAPI) -> None:
    assert app.docs_url is None and app.redoc_url is None
    assert "/api/v1/status" in app.openapi()["paths"]
