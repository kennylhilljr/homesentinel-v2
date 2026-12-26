"""The adapter runner, with the reference adapter (spec 4.1 to 4.5)."""

import ast
import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from itertools import pairwise
from pathlib import Path
from typing import Any

import httpx
import pytest

import homesentinel.adapters
from homesentinel.adapters.base import (
    AdapterError,
    AuthError,
    BackoffActive,
    BreakerState,
    BudgetExceeded,
    CallRefused,
    CircuitOpen,
    HealthState,
    RateLimited,
    SecretMissing,
    SessionExpired,
    TransientError,
    Unsupported,
)
from homesentinel.config.schema import DecoSettings
from homesentinel.secrets.store import SecretStoreError
from tests.contract.contract_suite import (
    HOUR,
    MINUTE,
    START,
    AdapterCase,
    AdapterContract,
    Service,
    most_in_an_hour,
    running_service,
)
from tests.contract.reference_adapter import ReferenceAdapter, ReferenceFake

PASSWORD = "correct-horse-battery"  # noqa: S105


@pytest.fixture
def case() -> AdapterCase:
    return AdapterCase(
        make_adapter=lambda _: ReferenceAdapter(),
        make_fake=lambda clock: ReferenceFake(clock, PASSWORD),
        settings=DecoSettings(enabled=True),
        read=lambda adapter: adapter.read(),
        write=lambda adapter: adapter.write(),
        secrets={"deco/password": PASSWORD},
        required_secrets=("password",),
    )


@pytest.fixture
async def service(case: AdapterCase, tmp_path: Path) -> AsyncIterator[Service]:
    async with running_service(case, tmp_path) as service:
        yield service


class TestReferenceAdapter(AdapterContract):
    pass


def _raising(error: BaseException) -> Callable[[], Awaitable[None]]:
    async def fn() -> None:
        raise error

    return fn


async def _call(service: Service, fn: Callable[[], Awaitable[Any]], **options: Any) -> Any:
    return await service.runner.call("deco", "test", fn, "read", **options)


async def _state(service: Service) -> tuple[str, str, str | None]:
    health = await service.runner.health("deco")
    return health.state.value, health.breaker.value, health.last_error_code


def _alerts(service: Service) -> list[tuple[str, str, int]]:
    rows = service.rows("SELECT type, severity, occurrences FROM alerts")
    return [(row["type"], row["severity"], row["occurrences"]) for row in rows]


def test_adapters_import_neither_db_nor_domain() -> None:
    for path in Path(homesentinel.adapters.__file__).parent.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text())):
            names = [alias.name for alias in node.names] if isinstance(node, ast.Import) else []
            if isinstance(node, ast.ImportFrom):
                assert node.level == 0, f"{path}: relative import"
                names = [f"{node.module}.{alias.name}" for alias in node.names]
            for name in names:
                assert not f"{name}.".startswith(("homesentinel.db.", "homesentinel.domain."))


# Logins


@pytest.mark.at("AT-PLAT-18")
async def test_failing_logins_make_the_budget_and_one_alert(service: Service) -> None:
    await service.restart(max_failed_logins=3, login_budget_per_hour=3)
    service.fake.fail_logins("auth")
    await service.poll_for(HOUR // 2)
    await service.restart()
    await service.poll_for(HOUR // 2)
    assert len(service.fake.logins) == 3
    assert _alerts(service) == [("integration_auth_locked", "critical", 1)]
    assert await _state(service) == ("auth_failed", "locked", "lockout_guard")


@pytest.mark.at("AT-PLAT-18")
async def test_a_restart_does_not_reset_the_login_budget(service: Service) -> None:
    for _ in range(3):
        await service.restart()
        assert await service.poll() is None
    await service.restart()
    contacts = len(service.fake.contacts)
    with pytest.raises(BudgetExceeded):
        await service.read()
    assert len(service.fake.contacts) == contacts
    assert len(service.rows("SELECT * FROM adapter_login_attempts")) == 3
    service.clock.advance(HOUR)
    assert await service.poll() is None


async def test_the_attempt_is_stored_before_the_vendor_is_called(service: Service) -> None:
    seen: list[Any] = []

    async def login() -> None:
        seen.extend(service.rows("SELECT * FROM adapter_login_attempts"))

    service.adapter.login = login
    await service.runner.ensure_login("deco")
    assert [(row["attempted_at"], row["outcome"]) for row in seen] == [(START, None)]
    [row] = service.rows("SELECT outcome FROM adapter_login_attempts")
    assert row["outcome"] == "ok"


@pytest.mark.parametrize(("kind", "outcome"), [("auth", "auth_failed"), ("transient", "error")])
async def test_the_ledger_keeps_the_outcome(service: Service, kind: str, outcome: str) -> None:
    service.fake.fail_logins(kind)
    await service.poll()
    [row] = service.rows("SELECT outcome FROM adapter_login_attempts")
    assert row["outcome"] == outcome
    assert (await service.runner.health("deco")).consecutive_failures == 1


async def test_concurrent_reads_share_one_login(service: Service) -> None:
    assert await asyncio.gather(*(service.read() for _ in range(5))) == ["off"] * 5
    assert len(service.fake.logins) == 1
    service.fake.expire_session()
    await asyncio.gather(*(service.read() for _ in range(5)))
    assert len(service.fake.logins) == 2


async def test_a_failed_login_is_not_repeated_by_waiting_calls(service: Service) -> None:
    service.fake.fail_logins("auth")
    errors = await asyncio.gather(*(service.poll() for _ in range(4)))
    assert len(service.fake.logins) == 1
    assert sorted(type(error).__name__ for error in errors) == [
        "AuthError", "BackoffActive", "BackoffActive", "BackoffActive",
    ]  # fmt: skip


async def test_a_session_that_expires_again_fails_after_one_retry(service: Service) -> None:
    calls = 0

    async def fn() -> None:
        nonlocal calls
        calls += 1
        raise SessionExpired

    await service.read()
    with pytest.raises(SessionExpired):
        await _call(service, fn)
    assert (calls, len(service.fake.logins)) == (2, 2)
    assert await _state(service) == ("degraded", "closed", "session_expired")
    # The next call does not trust that session.
    service.clock.advance(MINUTE)
    await service.read()
    assert len(service.fake.logins) == 3


async def test_login_can_only_be_the_login_of_the_adapter(service: Service) -> None:
    with pytest.raises(ValueError, match="login"):
        await service.runner.call("deco", "x", service.adapter.read, "login")
    await service.runner.call("deco", "login", service.adapter.login, "login")
    assert len(service.fake.logins) == 1


async def test_a_login_error_that_the_adapter_hides_is_still_a_failure(service: Service) -> None:
    async def fn() -> str:
        try:
            return str(await service.adapter.read())
        except AuthError:
            return "hidden"

    service.fake.fail_logins("auth")
    assert await _call(service, fn) == "hidden"
    health = await service.runner.health("deco")
    assert (health.consecutive_auth_failures, health.last_success_at) == (1, None)


async def test_a_session_left_by_a_background_task_is_gated_as_its_own_call(
    service: Service,
) -> None:
    tasks: list[asyncio.Task[None]] = []
    go = asyncio.Event()

    async def later() -> None:
        await go.wait()
        await service.adapter.ctx.ensure_login()

    async def fn() -> None:
        tasks.append(asyncio.create_task(later()))

    await _call(service, fn)
    await service.runner.configure("deco", service.settings.model_copy(update={"enabled": False}))
    go.set()
    with pytest.raises(CallRefused):
        await tasks[0]
    assert service.fake.logins == []


# The breaker


@pytest.mark.parametrize(
    ("code", "reason", "alert"),
    [
        ("host_key_mismatch", "host_key_mismatch", "host_key_mismatch"),
        ("lockout_guard", "lockout_guard", "integration_auth_locked"),
    ],
)
async def test_some_auth_errors_lock_at_once(
    service: Service, code: str, reason: str, alert: str
) -> None:
    with pytest.raises(AuthError):
        await _call(service, _raising(AuthError(code)))
    assert await _state(service) == ("auth_failed", "locked", reason)
    assert _alerts(service) == [(alert, "critical", 1)]
    [event] = service.rows("SELECT * FROM events WHERE type = 'integration.health_changed'")
    assert (event["severity"], event["subject_id"]) == ("warning", "deco")
    assert f'"error_code":"{reason}"' in event["payload_json"]
    [log] = service.rows("SELECT * FROM integration_health_log")
    assert (log["from_breaker"], log["to_breaker"], log["reason"]) == ("closed", "locked", reason)
    await service.restart()
    assert await _state(service) == ("auth_failed", "locked", reason)
    assert len(_alerts(service)) == 1


async def test_a_rejected_key_keeps_its_reason(service: Service) -> None:
    for breaker in ("closed", "locked"):
        assert isinstance(await _outcome(service, AuthError("key_rejected")), AuthError)
        assert await _state(service) == ("auth_failed", breaker, "key_rejected")
        service.clock.advance(HOUR)


async def _outcome(service: Service, error: BaseException, **options: Any) -> AdapterError | None:
    try:
        await _call(service, _raising(error), **options)
    except AdapterError as raised:
        return raised
    return None


async def _open(service: Service) -> None:
    await service.restart(breaker_failure_threshold=1, backoff_base_s=1, backoff_max_s=1)
    await _outcome(service, TransientError())
    assert (await _state(service))[1] == "open"


async def test_half_open_allows_one_trial(service: Service) -> None:
    await _open(service)
    service.clock.advance(900_000)
    release = asyncio.Event()
    trial = await _started(service, release.wait)
    assert (await _state(service))[:2] == ("failing", "half_open")
    assert isinstance(await service.poll(), CircuitOpen)
    release.set()
    assert await trial is True
    assert (await _state(service))[:2] == ("ok", "closed")


async def test_a_failed_trial_opens_for_twice_as_long(service: Service) -> None:
    await _open(service)
    service.clock.advance(900_000)
    assert isinstance(await _outcome(service, TransientError()), TransientError)
    service.clock.advance(1_799_999)
    assert isinstance(await service.poll(), CircuitOpen)
    service.clock.advance(1)
    assert await service.poll() is None


async def test_a_trial_without_a_verdict_leaves_room_for_the_next(service: Service) -> None:
    await _open(service)
    service.clock.advance(900_000)
    assert isinstance(await _outcome(service, Unsupported()), Unsupported)
    assert (await _state(service))[1] == "half_open"
    trial = await _started(service, asyncio.Event().wait)
    assert isinstance(await service.poll(), CircuitOpen)
    trial.cancel()
    with pytest.raises(asyncio.CancelledError):
        await trial
    assert await service.poll() is None


async def _started(service: Service, fn: Callable[[], Awaitable[Any]]) -> asyncio.Task[Any]:
    entered = asyncio.Event()

    async def run() -> Any:
        entered.set()
        return await fn()

    task = asyncio.create_task(_call(service, run))
    await entered.wait()
    return task


@pytest.mark.parametrize("fails", [False, True])
async def test_a_late_result_does_not_move_a_breaker(service: Service, fails: bool) -> None:
    await service.restart(breaker_failure_threshold=1)
    release = asyncio.Event()

    async def fn() -> None:
        await release.wait()
        if fails:
            raise TransientError

    late = await _started(service, fn)
    await _outcome(service, TransientError())
    before = service.rows("SELECT * FROM integration_health")
    release.set()
    await asyncio.gather(late, return_exceptions=True)
    assert service.rows("SELECT * FROM integration_health") == before


async def test_a_late_call_cannot_log_in_once_the_breaker_moved(service: Service) -> None:
    await service.restart(breaker_failure_threshold=1)
    release = asyncio.Event()

    async def fn() -> None:
        await release.wait()
        await service.adapter.ctx.ensure_login()

    late = await _started(service, fn)
    await _outcome(service, TransientError())
    service.clock.advance(HOUR)
    release.set()
    with pytest.raises(CircuitOpen):
        await late
    assert service.fake.logins == []


async def test_a_late_auth_error_still_locks(service: Service) -> None:
    await service.restart(breaker_failure_threshold=1)
    release = asyncio.Event()

    async def fn() -> None:
        await release.wait()
        raise AuthError("lockout_guard")

    late = await _started(service, fn)
    await _outcome(service, TransientError())
    release.set()
    await asyncio.gather(late, return_exceptions=True)
    assert (await _state(service))[1] == "locked"


async def test_a_reset_logs_in_once_within_the_budget(service: Service) -> None:
    await service.restart(max_failed_logins=1)
    service.fake.fail_logins("auth")
    for _ in range(3):
        await service.poll()
        await service.runner.reset("deco")
    assert await _state(service) == ("unknown", "closed", None)
    assert isinstance(await service.poll(), BudgetExceeded)
    assert len(service.fake.logins) == 3
    # The alert stays open until the owner acts on it, so the later locks are recurrences.
    assert _alerts(service) == [("integration_auth_locked", "critical", 3)]


# Backoff and retry now


@pytest.mark.at("AT-PLAT-62")
async def test_retry_now_keeps_the_minimum_backoff_and_counts(service: Service) -> None:
    await service.restart(login_budget_per_hour=10, breaker_failure_threshold=1000)
    service.fake.fail_logins("transient")
    accepted = 0
    for second in range(0, 3600, 10):
        if second in (600, 1200):
            before = len(service.fake.logins)
            while isinstance(await service.poll(manual=True), BackoffActive):
                service.clock.advance(1000)
            accepted += 1
            assert len(service.fake.logins) == before + 1
            assert isinstance(await service.poll(manual=True), BackoffActive)
        service.clock.set(max(service.clock.now_ms(), START + second * 1000))
        await service.poll()
    logins = service.fake.logins
    assert accepted == 2
    gaps = [b - a for a, b in pairwise(logins)]
    assert min(gaps) >= service.settings.backoff_base_s * 1000
    assert most_in_an_hour(logins) <= 10
    assert len(service.rows("SELECT * FROM adapter_login_attempts")) == len(logins)


@pytest.mark.at("AT-PLAT-62")
async def test_retry_now_does_not_open_a_lock(service: Service) -> None:
    service.fake.fail_logins("auth")
    await service.poll_for(HOUR // 2)
    for _ in range(2):
        assert isinstance(await service.poll(manual=True), CircuitOpen)
    await service.poll_for(HOUR // 2)
    assert len(service.fake.logins) == 2
    assert _alerts(service) == [("integration_auth_locked", "critical", 1)]


async def test_retry_now_ends_a_long_backoff_early(service: Service) -> None:
    class Longest:
        def uniform(self, a: float, b: float, /) -> float:
            return b

    service.random = Longest()  # type: ignore[assignment]
    await service.restart()
    for _ in range(4):
        await _outcome(service, TransientError(), manual=True)
        service.clock.advance(30_000)
    error = await service.poll()
    assert isinstance(error, BackoffActive)
    assert error.next_attempt_at == START + 90_000 + 240_000
    assert await service.poll(manual=True) is None


async def test_a_server_hint_binds_retry_now_too(service: Service) -> None:
    await service.read()
    service.fake.fail_reads("rate_limited")
    error = await service.poll()
    assert isinstance(error, RateLimited)
    service.fake.fail_reads(None)
    service.clock.advance(119_999)
    await service.restart()
    assert isinstance(await service.poll(manual=True), BackoffActive)
    service.clock.advance(1)
    assert await service.poll(manual=True) is None


# Requests, timeouts and other errors


async def test_requests_beyond_the_budget_are_not_sent(service: Service) -> None:
    await service.restart(request_budget_per_hour=3)
    await service.read()  # a login and a read
    await service.read()
    with pytest.raises(BudgetExceeded) as caught:
        await service.read()
    assert (caught.value.budget, caught.value.limit) == ("request", 3)
    health = await service.runner.health("deco")
    assert (len(service.fake.contacts), health.requests_last_hour) == (3, 3)
    assert health.state is HealthState.OK
    with pytest.raises(BudgetExceeded):
        service.adapter.ctx.count_request()


async def test_a_login_stopped_by_the_request_budget_is_no_failure(service: Service) -> None:
    await service.restart(request_budget_per_hour=0)
    assert isinstance(await service.poll(), BudgetExceeded)
    assert (await service.runner.health("deco")).consecutive_failures == 0


async def test_a_slow_call_times_out(service: Service) -> None:
    await service.restart(timeout_s=0.02)
    with pytest.raises(TransientError) as caught:
        await _call(service, asyncio.Event().wait)
    assert caught.value.code == "timeout"
    assert await _state(service) == ("degraded", "closed", "timeout")


async def test_a_slow_login_times_out_and_counts_once(service: Service) -> None:
    await service.restart(timeout_s=0.5)
    service.adapter.login = asyncio.Event().wait
    assert isinstance(await service.poll(), TransientError)
    [row] = service.rows("SELECT outcome FROM adapter_login_attempts")
    assert row["outcome"] == "error"
    assert (await service.runner.health("deco")).consecutive_failures == 1


@pytest.mark.parametrize(
    ("error", "code"),
    [
        (httpx.ReadTimeout("x"), "timeout"),
        (httpx.ConnectError("x"), "connection_failed"),
        (ConnectionResetError("x"), "connection_failed"),
        (KeyError("x"), "internal_error"),
    ],
)
async def test_foreign_errors_become_adapter_errors(
    service: Service, error: Exception, code: str
) -> None:
    raised = await _outcome(service, error)
    assert raised is not None
    assert (raised.code, raised.__cause__, raised.__context__) == (code, None, None)
    assert (await service.runner.health("deco")).consecutive_failures == 1


async def test_a_code_that_is_not_one_is_not_stored(service: Service) -> None:
    raised = await _outcome(service, TransientError("Wrong password hunter2", status=500))
    assert raised is not None
    health = await service.runner.health("deco")
    assert (raised.code, health.last_error_code) == ("invalid_code", "invalid_code")
    assert health.last_error == "adapter call failed (status 500)"


# Secrets, settings and life cycle


async def test_a_missing_secret_uses_no_login(service: Service) -> None:
    service.secrets.delete("deco/password")
    await service.restart()
    assert await _state(service) == ("auth_failed", "closed", "secret_missing")
    for _ in range(5):
        assert isinstance(await service.poll(), SecretMissing)
    assert service.fake.contacts == []
    assert service.rows("SELECT * FROM adapter_login_attempts") == []
    service.secrets.set("deco/password", PASSWORD)
    await service.runner.reset("deco")
    assert await service.poll() is None


async def test_a_secret_that_nobody_declared_is_reported_too(service: Service) -> None:
    async def fn() -> str:
        return str(service.adapter.ctx.secret("password"))

    assert await _call(service, fn) == PASSWORD
    service.secrets.delete("deco/password")
    with pytest.raises(SecretMissing):
        await _call(service, fn)
    assert await _state(service) == ("auth_failed", "closed", "secret_missing")


async def test_a_locked_keychain_stops_no_start_and_no_other_integration(
    service: Service, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(name: str) -> bool:
        raise SecretStoreError("locked")

    monkeypatch.setattr(service.secrets, "exists", fail)
    await service.restart()
    assert await _state(service) == ("unknown", "closed", None)
    error = await service.poll()
    assert error is not None and error.code == "secret_store_failed"
    assert service.rows("SELECT * FROM adapter_login_attempts") == []


async def test_a_disabled_integration_runs_only_by_hand(service: Service) -> None:
    await service.runner.configure("deco", service.settings.model_copy(update={"enabled": False}))
    error = await service.poll()
    assert isinstance(error, CallRefused) and error.code == "integration_disabled"
    assert service.fake.contacts == []
    assert await service.poll(manual=True) is None
    assert (await _state(service))[0] == "disabled"


async def test_an_adapter_that_cannot_start_does_not_stop_the_others(service: Service) -> None:
    class Broken(ReferenceAdapter):
        name = "router"

        async def start(self, ctx: Any) -> None:
            raise RuntimeError("no")

        async def stop(self) -> None:
            raise RuntimeError("no")

    await service.runner.add(Broken(), service.settings)
    await service.runner.add_failed("hiboost", service.settings)
    for name in ("router", "hiboost"):
        health = await service.runner.health(name)
        assert (health.state, health.last_error_code) == (HealthState.FAILING, "construct_error")
        with pytest.raises(CallRefused):
            await service.runner.call(name, "read", service.adapter.read, "read", manual=True)
        await service.runner.reset(name)
        assert (await service.runner.health(name)).last_error_code == "construct_error"
    assert await service.poll() is None
    # Once it can be built, the old reason goes.
    await service.runner.add(
        type("Fixed", (ReferenceAdapter,), {"name": "router"})(), service.settings
    )
    assert (await service.runner.health("router")).state is HealthState.UNKNOWN


async def test_stop_continues_after_an_error(service: Service) -> None:
    class Broken(ReferenceAdapter):
        name = "router"

        async def stop(self) -> None:
            raise RuntimeError("no")

    await service.runner.add(Broken(), service.settings)
    await service.runner.stop()
    assert service.adapter.stopped
    assert service.adapter.ctx.http.is_closed


async def test_state_survives_a_restart(service: Service) -> None:
    await _outcome(service, TransientError())
    before = await service.runner.health("deco")
    await service.restart()
    assert await service.runner.health("deco") == before
    assert before.breaker is BreakerState.CLOSED
    assert isinstance(await service.poll(), BackoffActive)
