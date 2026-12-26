"""The defenses of the proxy listener against other web sites (spec 6.4 and 8.3)."""

from collections.abc import AsyncIterator
from pathlib import Path

import httpx
import pytest

from tests.service import AUTH, HOSTNAME, IDENTITY, ORIGIN, Service, code, service_folder

GOOD = {"Origin": ORIGIN, "X-HS-CSRF": "1"}
PATH = "/api/v1/devices/scan"  # it does not exist yet, so a request that passes gets 404
EXTRA = "http://127.0.0.1:18766"


@pytest.fixture
async def service(tmp_path: Path) -> AsyncIterator[Service]:
    async with service_folder(tmp_path) as service:
        service.settings(f'{AUTH}extra_allowed_origins = ["{EXTRA}"]\n')
        await service.start()
        yield service


@pytest.fixture
async def client(service: Service) -> AsyncIterator[httpx.AsyncClient]:
    async with service.proxy(IDENTITY) as client:
        yield client


@pytest.mark.at("AT-PLAT-06")
@pytest.mark.parametrize("method", ["POST", "PUT", "PATCH", "DELETE"])
async def test_at_plat_06_a_cross_origin_change_is_refused(
    client: httpx.AsyncClient, method: str
) -> None:
    evil = await client.request(method, PATH, headers={"Origin": "https://evil.example"})
    assert code(evil) == (403, "origin_rejected")
    with_header = {"Origin": "https://evil.example", "X-HS-CSRF": "1"}
    assert code(await client.request(method, PATH, headers=with_header)) == (403, "origin_rejected")
    no_header = await client.request(method, PATH, headers={"Origin": ORIGIN})
    assert code(no_header) == (403, "csrf_required")
    assert code(await client.request(method, PATH, headers=GOOD)) == (404, "not_found")


@pytest.mark.parametrize(
    "origin",
    [
        None,
        "null",
        "https://",
        f"http://{HOSTNAME}",
        f"{ORIGIN}:8443",
        f"{ORIGIN}.evil.example",
        f"{ORIGIN}/",
    ],
)
async def test_the_origin_must_match_exactly(client: httpx.AsyncClient, origin: str | None) -> None:
    headers = {"X-HS-CSRF": "1"} | ({} if origin is None else {"Origin": origin})
    assert code(await client.post(PATH, headers=headers)) == (403, "origin_rejected")


async def test_extra_origins_are_accepted(client: httpx.AsyncClient) -> None:
    assert code(await client.post(PATH, headers=GOOD | {"Origin": EXTRA})) == (404, "not_found")


async def test_without_a_host_name_no_origin_matches(tmp_path: Path) -> None:
    async with service_folder(tmp_path) as service:
        service.settings('[auth]\noverlay_allowed_logins = ["owner@example.invalid"]\n')
        await service.start()
        host = {"Host": f"127.0.0.1:{service.proxy_port}"}
        async with service.proxy(IDENTITY | host) as client:
            answer = await client.post(PATH, headers=GOOD | {"Origin": "https://"})
            assert code(answer) == (403, "origin_rejected")


@pytest.mark.parametrize("value", ["", "0", "true", "11"])
async def test_the_header_must_be_1(client: httpx.AsyncClient, value: str) -> None:
    answer = await client.post(PATH, headers=GOOD | {"X-HS-CSRF": value})
    assert code(answer) == (403, "csrf_required")


async def test_a_body_must_be_json(client: httpx.AsyncClient) -> None:
    async def chunks() -> AsyncIterator[bytes]:
        yield b"{}"

    form = await client.post(PATH, headers=GOOD, data={"a": "b"})
    assert code(form) == (400, "invalid_request")
    text = {"Content-Type": "text/plain"}
    assert code(await client.post(PATH, headers=GOOD | text, content=b"{}"))[0] == 400
    assert code(await client.post(PATH, headers=GOOD, content=chunks()))[0] == 400
    assert code(await client.post(PATH, headers=GOOD, json={})) == (404, "not_found")


async def test_cross_site_requests_are_refused_on_every_method(client: httpx.AsyncClient) -> None:
    cross = {"Sec-Fetch-Site": "cross-site"}
    for path in ("/api/v1/status", "/api/v1/events/stream", "/"):
        assert code(await client.get(path, headers=cross)) == (403, "origin_rejected")
    assert code(await client.post(PATH, headers=GOOD | cross)) == (403, "origin_rejected")
    for site in ("same-origin", "none"):
        answer = await client.get("/api/v1/status", headers={"Sec-Fetch-Site": site})
        assert answer.status_code == 200


async def test_preflights_are_refused_and_no_cors_header_is_sent(service: Service) -> None:
    preflight = {
        "Origin": "https://evil.example",
        "Access-Control-Request-Method": "POST",
        "Access-Control-Request-Headers": "x-hs-csrf",
    }
    async with service.proxy(IDENTITY) as client:
        answers = [
            await client.options(PATH, headers=preflight),
            await client.get("/api/v1/status", headers={"Origin": "https://evil.example"}),
        ]
    async with service.local(service.cli_token) as client:
        answers.append(await client.options("/api/v1/status", headers=preflight))
    assert [answer.status_code for answer in answers] == [403, 200, 403]
    for answer in answers:
        assert not [name for name in answer.headers if name.startswith("access-control-")]
