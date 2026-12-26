"""``security.posture_check``: a Funnel for the service raises a critical alert (FR-28.1)."""

import json
from collections.abc import AsyncIterator, Sequence
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest

from homesentinel.config.schema import ServerSettings
from homesentinel.db.connection import open_read_only, open_read_write
from homesentinel.db.migrate import migrate
from homesentinel.db.writer import Writer
from homesentinel.runtime.jobs import funnels_service, posture_check
from homesentinel.timeutil import ManualClock

SERVER = ServerSettings(proxy_socket="/tmp/hs/run/proxy.sock")  # noqa: S108
HOST = "mac.example-tailnet.ts.net:443"


def web(target: str, *, funnel: bool = True) -> dict[str, Any]:
    return {
        "Web": {HOST: {"Handlers": {"/": {"Proxy": target}}}},
        "AllowFunnel": {HOST: funnel},
    }


@pytest.mark.parametrize(
    "status",
    [
        web("http://127.0.0.1:8766"),
        web("http://127.0.0.1:8765"),
        web("http://localhost:8766/"),
        web("unix:/tmp/hs/run/proxy.sock"),
        {"TCP": {"443": {"TCPForward": "127.0.0.1:8766"}}, "AllowFunnel": {HOST: True}},
        {"Foreground": {"session": web("http://127.0.0.1:8765")}},
    ],
)
def test_a_funnel_to_the_service_is_found(status: dict[str, Any]) -> None:
    assert funnels_service(json.dumps(status), SERVER)


@pytest.mark.parametrize(
    "status",
    [
        {},
        web("http://127.0.0.1:8766", funnel=False),  # serve only, which is how it should be
        web("http://127.0.0.1:3000"),  # a Funnel for something else
        web("http://192.0.2.7:8766"),
        web("unix:/tmp/other.sock"),
    ],
)
def test_other_configurations_are_not(status: dict[str, Any]) -> None:
    assert not funnels_service(json.dumps(status), SERVER)


@pytest.mark.parametrize("status", ["not json", "[]", '{"AllowFunnel": [1]}'])
def test_output_of_another_shape_is_an_error(status: str) -> None:
    with pytest.raises(ValueError):
        funnels_service(status, SERVER)


@pytest.fixture
async def writer(tmp_path: Path) -> AsyncIterator[Writer]:
    path = tmp_path / "hs.db"
    with closing(open_read_write(path)) as conn:
        migrate(conn, tmp_path / "backups")
    writer = Writer(path)
    writer.start()
    yield writer
    writer.drain()


def alerts(tmp_path: Path) -> list[tuple[object, ...]]:
    with closing(open_read_only(tmp_path / "hs.db")) as conn:
        return [tuple(row) for row in conn.execute("SELECT type, severity, status FROM alerts")]


@pytest.mark.at("AT-PLAT-33")
async def test_at_plat_33_a_funnel_raises_a_critical_alert(tmp_path: Path, writer: Writer) -> None:
    asked: list[Sequence[str]] = []

    async def runner(arguments: Sequence[str]) -> str:
        asked.append(arguments)
        return json.dumps(web("http://127.0.0.1:8766"))

    check = posture_check(writer=writer, server=SERVER, clock=ManualClock(1000), runner=runner)
    assert (await check()).detail == "funnel detected"
    assert asked == [("funnel", "status", "--json")]
    assert alerts(tmp_path) == [("funnel_detected", "critical", "open")]


@pytest.mark.parametrize("output", [None, "{}"])
async def test_no_cli_or_no_funnel_raises_nothing(
    tmp_path: Path, writer: Writer, output: str | None
) -> None:
    async def runner(arguments: Sequence[str]) -> str | None:
        return output

    check = posture_check(writer=writer, server=SERVER, clock=ManualClock(1000), runner=runner)
    assert (await check()).status == "ok"
    assert alerts(tmp_path) == []
