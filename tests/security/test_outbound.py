"""The outbound allowlist (spec 8.7, NFR-1.61 and NFR-1.62)."""

import logging
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx
import pytest

from homesentinel.adapters.base import AdapterError
from homesentinel.adapters.registry import AllowlistTransport, allowed_hosts
from homesentinel.config.schema import Settings

SRC = Path(__file__).parents[2] / "src"
LOOPBACK = {"127.0.0.1", "::1", "localhost"}
VENDOR = "www.signalsupervisor.com"


def settings(**sections: Any) -> Settings:
    base = {"site": {"subnet": "10.77.0.0/24"}, "router": {"host": "10.77.0.1"}}
    return Settings.model_validate(base | sections)


EVERYTHING = settings(
    deco={"enabled": True, "local_endpoint": "http://10.77.0.2", "cloud_fallback_enabled": True},
    integrations={"hiboost": {"enabled": True}},
    ollama={"enabled": True},
)


class Network:
    """Stands for the real network, and counts what reaches it."""

    def __init__(self) -> None:
        self.hosts: list[str] = []
        self.answer: Callable[[], httpx.Response] = lambda: httpx.Response(200)

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.hosts.append(request.url.host)
        return self.answer()


@pytest.fixture
def network() -> Network:
    return Network()


def client(network: Network, current: Callable[[], Settings], **more: Any) -> httpx.AsyncClient:
    transport = AllowlistTransport(httpx.MockTransport(network), current, "router")
    return httpx.AsyncClient(transport=transport, **more)


@pytest.mark.at("AT-PLAT-29")
@pytest.mark.parametrize(
    "url",
    [
        "https://example.com/x?token=hidden",
        "http://10.77.0.9/",  # a neighbor of the router
        "http://10.77.0.1.example.com/",
        "http://10.77.0.1@example.com/",
        f"https://{VENDOR}/iot-service",  # while HiBoost is off
        "http://[2001:db8::1]/",
        "http://kitchen-speaker.local/",
    ],
)
async def test_at_plat_29_an_unlisted_host_is_refused_and_logged(
    network: Network, caplog: pytest.LogCaptureFixture, url: str
) -> None:
    async with client(network, settings) as http:
        with pytest.raises(AdapterError) as caught:
            await http.get(url)
    assert caught.value.code == "host_not_allowed"
    assert network.hosts == []
    [record] = [r for r in caplog.records if r.name == "homesentinel.adapters.registry"]
    assert record.levelno == logging.ERROR
    assert record.getMessage() == "outbound_refused"
    assert record.code == "host_not_allowed"  # type: ignore[attr-defined]
    # The host can be a name on the home network, so nothing shows it.
    assert str(urlsplit(url).hostname) not in f"{caplog.text}{vars(record)}{caught.value}"
    assert record.integration == "router"  # type: ignore[attr-defined]


@pytest.mark.at("AT-PLAT-29")
async def test_at_plat_29_a_redirect_is_refused(network: Network) -> None:
    network.answer = lambda: httpx.Response(302, headers={"Location": "https://example.com/"})
    async with client(network, settings, follow_redirects=True) as http:
        with pytest.raises(AdapterError):
            await http.get("http://10.77.0.1/")
    assert network.hosts == ["10.77.0.1"]


@pytest.mark.at("AT-PLAT-29")
async def test_configured_hosts_pass_and_a_change_counts_at_once(network: Network) -> None:
    current = settings()
    async with client(network, lambda: current) as http:
        for url in ("http://10.77.0.1/api", "http://127.0.0.1:11434/", "http://[::1]/"):
            assert (await http.get(url)).status_code == 200
        with pytest.raises(AdapterError):
            await http.get("http://10.77.0.2/")
        current = EVERYTHING
        await http.get("http://10.77.0.2/")
        await http.get(f"https://{VENDOR.upper()}./iot-service")
    assert len(network.hosts) == 5


@pytest.mark.at("AT-PLAT-75")
def test_at_plat_75_the_allowlist_holds_only_configured_hosts() -> None:
    """So no analytics, telemetry or crash reporting host can be in it."""
    assert allowed_hosts(Settings()) == LOOPBACK
    assert allowed_hosts(settings()) == LOOPBACK | {"10.77.0.1"}
    assert allowed_hosts(EVERYTHING) == LOOPBACK | {"10.77.0.1", "10.77.0.2", VENDOR}
    assert allowed_hosts(settings(runtime={"adapters": "fake"})) == frozenset()


@pytest.mark.at("AT-PLAT-75")
def test_at_plat_75_the_source_names_no_other_host() -> None:
    named = {
        host
        for path in SRC.rglob("*.py")
        for host in re.findall(r"https?://([A-Za-z0-9.-]+\.[A-Za-z0-9-]+)", path.read_text())
    }
    assert named <= LOOPBACK | {VENDOR}


def test_only_the_runner_makes_http_clients() -> None:
    """Every client then has the transport of the registry."""
    makers = {
        path.relative_to(SRC).as_posix()
        for path in SRC.rglob("*.py")
        if re.search(r"httpx\.(?:Async)?Client\(|httpx\.(?:get|post|request|stream)\(|urlopen\(",
                     path.read_text())
    }  # fmt: skip
    assert makers == {"homesentinel/adapters/runner.py"}
