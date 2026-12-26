"""Principals, tokens, the allowlist, scopes and the failure limit (spec 6.4 and 8.2)."""

import logging
import secrets
from pathlib import Path

import httpx
import pytest

from homesentinel.api.auth import AuthFailure, AuthMiddleware, FailureLimit, Tokens
from homesentinel.api.errors import ApiError
from homesentinel.config.loader import ConfigError, load_settings
from homesentinel.config.schema import Settings
from homesentinel.runtime.lifecycle import Hooks
from homesentinel.runtime.peer import Connection, ListenerKind, PeerProblem
from homesentinel.secrets.store import SecretStoreError
from homesentinel.timeutil import ManualClock
from tests.service import AUTH, IDENTITY, NOW, OWNER, code, running_service, service_folder

STATUS = "/api/v1/status"


@pytest.mark.at("AT-PLAT-04")
async def test_at_plat_04_no_identity_and_no_token_gets_401(tmp_path: Path) -> None:
    async with running_service(tmp_path) as service:
        async with service.local() as client:
            for method, path in [
                ("GET", STATUS),
                ("GET", "/api/v1/openapi.json"),
                ("HEAD", "/api/v1/healthz"),
                ("POST", "/api/v1/healthz"),
                ("GET", "/api/v1/healthz/"),
                ("GET", "/docs"),
                ("POST", "/api/v1/no/such/path"),
            ]:
                response = await client.request(method, path)
                assert response.status_code == 401, (method, path)
            health = await client.get("/api/v1/healthz")
            assert (health.status_code, health.json()) == (200, {"ok": True})
        async with service.proxy() as client:
            for path in (STATUS, "/api/v1/healthz"):
                assert code(await client.get(path)) == (401, "unauthenticated")


@pytest.mark.at("AT-PLAT-05")
async def test_at_plat_05_a_login_outside_the_allowlist_gets_403(tmp_path: Path) -> None:
    async with running_service(tmp_path) as service:
        async with service.proxy({"Tailscale-User-Login": "guest@example.invalid"}) as client:
            assert code(await client.get(STATUS)) == (403, "forbidden")
        async with service.proxy(IDENTITY) as client:
            assert (await client.get(STATUS)).status_code == 200
        [failure] = service.audited
        assert (failure.reason, failure.actor_id) == (
            "login_not_allowed",
            "ui:guest@example.invalid",
        )


async def test_an_empty_allowlist_denies_everyone(tmp_path: Path) -> None:
    async with service_folder(tmp_path) as service:
        service.settings('[auth]\noverlay_hostname = "mac.example-tailnet.ts.net"\n')
        await service.start()
        async with service.proxy(IDENTITY) as client:
            assert code(await client.get(STATUS)) == (403, "forbidden")


@pytest.mark.at("AT-PLAT-44")
async def test_at_plat_44_the_allowlist_changes_only_with_a_restart(tmp_path: Path) -> None:
    added = "new-owner@example.invalid"

    async def answers() -> list[int]:
        found = []
        for login in (OWNER, added):
            async with service.proxy({"Tailscale-User-Login": login}) as client:
                found.append((await client.get(STATUS)).status_code)
        return found

    async with running_service(tmp_path) as service:
        assert await answers() == [200, 403]
        service.settings(AUTH.replace(OWNER, added))
        await Hooks().reload_tokens(service.context)  # SIGHUP reads the tokens and nothing else
        assert await answers() == [200, 403]
        await service.stop()
        await service.start()
        assert await answers() == [403, 200]

    environ = {"HOME": str(tmp_path), "HS__AUTH__OVERLAY_ALLOWED_LOGINS": f'["{added}"]'}
    with pytest.raises(ConfigError, match="can never come from the environment"):
        load_settings(environ=environ)
    with pytest.raises(ConfigError, match="cannot have a database override"):
        load_settings(environ={}, database={"auth.overlay_allowed_logins": [added]})


@pytest.mark.at("AT-PLAT-45")
async def test_at_plat_45_the_eleventh_failure_is_not_evaluated(tmp_path: Path) -> None:
    async with running_service(tmp_path) as service, service.local("hs_cli_wrong") as client:
        for _ in range(10):
            assert code(await client.get(STATUS)) == (401, "unauthenticated")
        assert code(await client.get(STATUS)) == (429, "rate_limited")
        # Not even a good token is looked at.
        good = {"Authorization": f"Bearer {service.cli_token}"}
        assert code(await client.get(STATUS, headers=good)) == (429, "rate_limited")
        assert (await client.get("/api/v1/healthz")).status_code == 200
        reasons = [failure.reason for failure in service.audited]
        assert reasons == ["bad_token"] * 10 + ["rate_limited"]
        assert {failure.listener for failure in service.audited} == {ListenerKind.LOCAL}

        async with service.proxy(IDENTITY) as other:  # another source
            assert (await other.get(STATUS)).status_code == 200
        service.clock.advance(60_000)
        assert (await client.get(STATUS, headers=good)).status_code == 200


async def test_a_refused_overlay_user_cannot_lock_the_owner_out(tmp_path: Path) -> None:
    async with running_service(tmp_path) as service:
        async with service.proxy({"Tailscale-User-Login": "guest@example.invalid"}) as client:
            answers = [(await client.get(STATUS)).status_code for _ in range(12)]
        assert answers == [403] * 10 + [429] * 2
        # On the proxy listener the audit log gets one entry a minute for each reason.
        assert [failure.reason for failure in service.audited] == [
            "login_not_allowed",
            "rate_limited",
        ]
        async with service.proxy(IDENTITY) as client:
            assert (await client.get(STATUS)).status_code == 200


@pytest.mark.at("AT-PLAT-45")
@pytest.mark.parametrize("listener", list(ListenerKind))
@pytest.mark.parametrize("requests_each", [1, 12])
async def test_many_processes_cannot_fill_the_audit_log(
    listener: ListenerKind, requests_each: int
) -> None:
    """Each process has its own failure limit, but all share what a listener may audit."""
    audited: list[AuthFailure] = []
    clock = ManualClock(NOW)

    async def audit(failure: AuthFailure) -> None:
        audited.append(failure)

    async def unused(*_: object) -> None:
        raise AssertionError("the request must be refused")

    middleware = AuthMiddleware(
        unused, settings=Settings, tokens=Tokens(), clock=clock, audit=audit
    )
    port = 8765 if listener is ListenerKind.LOCAL else 8766

    async def flood(first_pid: int) -> list[str]:
        audited.clear()
        for pid in range(first_pid, first_pid + 100):
            for _ in range(requests_each):
                scope = {
                    "type": "http",
                    "method": "GET",
                    "path": STATUS,
                    "headers": [(b"host", f"127.0.0.1:{port}".encode())],
                    "state": {"connection": Connection(listener, pid)},
                }
                with pytest.raises(ApiError):
                    await middleware(scope, unused, unused)
        return [failure.reason for failure in audited]

    local = listener is ListenerKind.LOCAL
    reason = "no_token" if local else str(PeerProblem.UNKNOWN)
    # On the local listener the first 10 of a minute, then one for each reason.
    expected = [reason] * (11 if local else 1) + ["rate_limited"] * (requests_each > 10)
    assert sorted(await flood(1)) == sorted(expected)
    assert await flood(1000) == []  # still the same minute
    clock.advance(60_000)
    assert sorted(await flood(2000)) == sorted(expected)


def test_the_limit_forgets_after_a_minute_and_when_the_clock_goes_back() -> None:
    limit, source = FailureLimit(), (ListenerKind.LOCAL, 1, None)
    limit.add(source, 100_000)
    assert limit.reached(source, 159_999, 1)
    assert not limit.reached((ListenerKind.LOCAL, 2, None), 159_999, 1)
    assert not limit.reached(source, 160_000, 1)
    limit.add(source, 200_000)
    assert not limit.reached(source, 1, 1)


async def test_tokens_work_only_on_the_local_listener(tmp_path: Path) -> None:
    async with running_service(tmp_path) as service:
        for token in (service.cli_token, service.mcp_token):
            async with service.local(token) as client:
                assert (await client.get(STATUS)).status_code == 200
            bearer = {"Authorization": f"Bearer {token}"}
            async with service.proxy(IDENTITY | bearer) as client:
                assert code(await client.get(STATUS)) == (401, "unauthenticated")
        for wrong in (
            f"Basic {service.cli_token}",
            service.cli_token,
            f"Bearer {service.cli_token}x",
            f"Bearer {service.cli_token[:-1]}",
            "Bearer",
            "",
        ):
            async with service.local() as client:
                answer = await client.get(STATUS, headers={"Authorization": wrong})
                assert answer.status_code == 401, "a malformed credential"


async def test_identity_on_the_local_listener_is_ignored_and_logged(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    async with running_service(tmp_path) as service:
        with caplog.at_level(logging.WARNING):
            async with service.local() as client:
                answer = await client.get(STATUS, headers=IDENTITY)
        assert code(answer) == (401, "unauthenticated")
        assert "auth.header_spoof" in caplog.text
        assert OWNER not in caplog.text


@pytest.mark.parametrize("host", ["evil.example", "127.0.0.1", "mac.example-tailnet.ts.net", ""])
async def test_the_local_listener_refuses_other_host_names(tmp_path: Path, host: str) -> None:
    async with running_service(tmp_path) as service, service.local(service.cli_token) as client:
        for path in (STATUS, "/api/v1/healthz"):
            answer = await client.get(path, headers={"Host": host})
            assert code(answer) == (403, "forbidden")
        named = {"Host": f"LOCALHOST:{service.port}"}
        assert (await client.get(STATUS, headers=named)).status_code == 200


async def test_the_proxy_listener_checks_the_host(tmp_path: Path) -> None:
    async with running_service(tmp_path) as service:
        for host, status in [
            ("evil.example", 403),
            (f"127.0.0.1:{service.port}", 403),
            (f"127.0.0.1:{service.proxy_port}", 200),
            (f"localhost:{service.proxy_port}", 200),
        ]:
            async with service.proxy(IDENTITY | {"Host": host}) as client:
                assert (await client.get(STATUS)).status_code == status, host


@pytest.mark.parametrize(
    ("method", "path", "allowed"),
    [
        ("GET", "/api/v1/devices", True),
        ("GET", "/api/v1/audit", True),
        ("GET", "/api/v1/openapi.json", True),
        ("GET", "/api/v1/secrets", False),
        ("GET", "/api/v1/export/devices", False),
        ("GET", "/api/v1/backups", False),
        ("POST", "/api/v1/actions/requests", True),
        ("POST", "/api/v1/actions/act_1/cancel", True),
        ("POST", "/api/v1/devices/dev_1/suggestions", True),
        ("POST", "/api/v1/actions/confirm", False),
        ("POST", "/api/v1/actions/a%2Fb/cancel", False),
        ("PUT", "/api/v1/actions/requests", False),
        ("DELETE", "/api/v1/devices/dev_1", False),
        ("POST", "/api/v1/unknown", False),
    ],
)
async def test_the_scope_of_the_agent(
    tmp_path: Path, method: str, path: str, allowed: bool
) -> None:
    async with running_service(tmp_path) as service:
        async with service.local(service.mcp_token) as client:
            answer = await client.request(method, path)
        async with service.local(service.cli_token) as client:
            owner = await client.request(method, path)
        assert owner.status_code in (200, 404)
        if allowed:
            assert answer.status_code == owner.status_code
        else:
            assert code(answer) == (403, "scope_denied")
            assert [failure.reason for failure in service.audited] == ["scope_denied"]
            assert (service.audited[0].actor_id or "").startswith("mcp:")


async def test_sighup_replaces_the_tokens(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    async with running_service(tmp_path) as service:
        old, new = service.cli_token, f"hs_cli_{secrets.token_urlsafe(32)}"
        service.store.set("platform/cli_token", new)

        async def answers() -> list[int]:
            found = []
            for token in (old, new, service.mcp_token):
                async with service.local(token) as client:
                    found.append((await client.get(STATUS)).status_code)
            return found

        assert await answers() == [200, 401, 200]
        await Hooks().reload_tokens(service.context)
        assert await answers() == [401, 200, 200]

        def broken(name: str) -> str:
            raise SecretStoreError("the Keychain is locked")

        monkeypatch.setattr(service.store, "get", broken)
        await Hooks().reload_tokens(service.context)
        assert await answers() == [401, 401, 401]  # it fails closed
        assert old not in caplog.text and new not in caplog.text


async def test_a_failing_audit_does_not_open_the_door(tmp_path: Path) -> None:
    async def broken(context: object, failure: object) -> None:
        raise RuntimeError("no audit log")

    async with service_folder(tmp_path) as service:
        await service.start(hooks=Hooks(audit_auth=broken))
        async with service.local() as client:
            assert code(await client.get(STATUS)) == (401, "unauthenticated")


async def test_repeated_identity_headers_are_refused(tmp_path: Path) -> None:
    async with running_service(tmp_path) as service, service.proxy() as client:
        twice = [*IDENTITY.items(), ("Tailscale-User-Login", "guest@example.invalid")]
        answer = await client.get(STATUS, headers=httpx.Headers(twice))
        assert code(answer) == (401, "unauthenticated")
