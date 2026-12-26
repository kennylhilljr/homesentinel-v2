"""The adapter runner, with the reference adapter (spec 4.1 to 4.5)."""

import ast
import asyncio
import threading
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import replace
from functools import partial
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
    ProtocolError,
    RateLimited,
    SecretMissing,
    SessionExpired,
    TransientError,
    Unsupported,
    VerifyStatus,
    WriteResult,
)
from homesentinel.config.schema import DecoSettings
from homesentinel.runtime.logging import ERROR_SUMMARIES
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


async def _reached(event: asyncio.Event, task: asyncio.Task[Any]) -> None:
    """Wait for the event, but not after the task that should set it has ended."""
    waiter = asyncio.create_task(event.wait())
    await asyncio.wait({waiter, task}, return_when=asyncio.FIRST_COMPLETED)
    waiter.cancel()
    assert event.is_set(), f"ended too early: {task}"


async def _turns() -> None:
    """Let the event loop deliver everything that is due. This waits for no clock."""
    for _ in range(20):
        await asyncio.sleep(0)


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


async def _outcome_of(service: Service, fn: Callable[[], Awaitable[Any]]) -> str | None:
    try:
        await _call(service, fn)
    except AdapterError as raised:
        return raised.code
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
    await _reached(entered, task)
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
    task = await _started(service, asyncio.Event().wait)
    service.expire()
    with pytest.raises(TransientError) as caught:
        await task
    assert caught.value.code == "timeout"
    assert await _state(service) == ("degraded", "closed", "timeout")


async def test_the_time_limit_is_the_setting(service: Service) -> None:
    await service.restart(timeout_s=0)
    assert await _outcome_of(service, asyncio.Event().wait) == "timeout"


async def test_a_slow_login_times_out_and_counts_once(service: Service) -> None:
    entered = asyncio.Event()

    async def login() -> None:
        entered.set()
        await asyncio.Event().wait()

    service.adapter.login = login
    task = asyncio.create_task(service.poll())
    await _reached(entered, task)
    service.expire()
    assert isinstance(await task, TransientError)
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
        return str(await service.adapter.ctx.secret("password"))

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


# Results that overlap


@pytest.mark.parametrize("kind", ["read", "write"])
async def test_the_login_does_not_run_under_another_kind(service: Service, kind: Any) -> None:
    unguarded = service.adapter.login.login
    for fn in (service.adapter.login, unguarded):
        with pytest.raises(ValueError, match="login"):
            await service.runner.call("deco", "x", fn, kind)
    assert service.fake.contacts == []


@pytest.mark.parametrize("kind", ["read", "write"])
@pytest.mark.parametrize("wrap", ["lambda", "partial", "function"])
async def test_a_wrapped_login_reaches_no_vendor(service: Service, kind: Any, wrap: str) -> None:
    await service.restart(login_budget_per_hour=0)
    adapter = service.adapter

    async def function() -> None:
        await adapter.login()

    fn = {
        "lambda": lambda: adapter.login(),
        "partial": partial(adapter.login),
        "function": function,
    }[wrap]
    with pytest.raises(CallRefused) as caught:
        await service.runner.call("deco", "x", fn, kind)
    assert caught.value.code == "login_not_allowed"
    assert service.fake.contacts == []
    assert service.rows("SELECT * FROM adapter_login_attempts") == []
    assert (await service.runner.health("deco")).consecutive_failures == 0


async def test_a_permitted_login_runs_once(service: Service) -> None:
    class Greedy(ReferenceAdapter):
        async def login(self) -> None:
            await super().login()
            await self.login()

    adapter = Greedy()
    await service.runner.add(adapter, service.settings)
    with pytest.raises(CallRefused):
        await service.runner.ensure_login("deco")
    assert len(service.fake.logins) == 1
    # Adding the same object again does not guard it twice.
    await service.runner.add(service.adapter, service.settings)
    await service.runner.add(service.adapter, service.settings)
    await service.runner.ensure_login("deco")
    assert len(service.fake.logins) == 2


async def test_a_login_outside_every_call_is_refused(service: Service) -> None:
    with pytest.raises(CallRefused):
        await service.adapter.login()
    assert service.fake.contacts == []


@pytest.mark.parametrize("blocked", ["finish_login", "save_health"])
@pytest.mark.parametrize("ending", ["cancel", "timeout"])
async def test_a_refused_login_locks_whatever_ends_the_call(
    service: Service, monkeypatch: pytest.MonkeyPatch, blocked: str, ending: str
) -> None:
    await service.restart(max_failed_logins=1)
    service.fake.fail_logins("auth")
    entered, release = asyncio.Event(), asyncio.Event()
    write = getattr(service.storage, blocked)

    async def slow(*args: Any) -> None:
        entered.set()
        await release.wait()
        await write(*args)

    monkeypatch.setattr(service.storage, blocked, slow)
    task = asyncio.create_task(service.poll())
    await _reached(entered, task)
    if ending == "cancel":
        task.cancel()
    else:
        service.expire()
    await _turns()
    assert not task.done()
    release.set()
    if ending == "cancel":
        with pytest.raises(asyncio.CancelledError):
            await task
    else:
        assert isinstance(await task, AuthError)
    assert await _state(service) == ("auth_failed", "locked", "lockout_guard")
    assert _alerts(service) == [("integration_auth_locked", "critical", 1)]
    [row] = service.rows("SELECT outcome FROM adapter_login_attempts")
    assert row["outcome"] == "auth_failed"
    await service.restart()
    assert isinstance(await service.poll(), CircuitOpen)


async def test_a_write_error_after_a_refused_login_still_locks(
    service: Service, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def fail(*_: Any) -> None:
        raise RuntimeError("the writer is busy")

    await service.restart(max_failed_logins=1)
    service.fake.fail_logins("auth")
    monkeypatch.setattr(service.storage, "finish_login", fail)
    await service.poll()
    assert (await _state(service))[1] == "locked"


async def test_an_older_success_keeps_the_wait_of_the_vendor(service: Service) -> None:
    release = asyncio.Event()
    older = await _started(service, release.wait)
    limited = RateLimited(retry_after_s=120)
    assert await _outcome(service, limited) is limited
    release.set()
    assert await older is True
    health = await service.runner.health("deco")
    assert (health.next_attempt_at, health.last_success_at) == (START + 120_000, START)
    assert (health.state, health.consecutive_failures) == (HealthState.DEGRADED, 1)
    for manual in (False, True):
        assert isinstance(await service.poll(manual=manual), BackoffActive)
    service.clock.advance(120_000)
    assert await service.poll() is None
    assert await _state(service) == ("ok", "closed", None)


async def test_an_overlapping_failure_keeps_the_wait_of_the_vendor(service: Service) -> None:
    release = asyncio.Event()

    async def fn() -> None:
        await release.wait()
        raise TransientError

    older = await _started(service, fn)
    await _outcome(service, RateLimited(retry_after_s=120))
    release.set()
    await asyncio.gather(older, return_exceptions=True)
    service.clock.advance(119_999)
    await service.restart()
    for manual in (False, True):
        error = await service.poll(manual=manual)
        assert isinstance(error, BackoffActive)
        assert error.next_attempt_at == START + 120_000


async def _late_limit(service: Service) -> Callable[[], Awaitable[None]]:
    """Start a read, and return what ends it with a wait of 1200 seconds."""
    release = asyncio.Event()

    async def fn() -> None:
        await release.wait()
        raise RateLimited(retry_after_s=1200)

    task = await _started(service, fn)

    async def end() -> None:
        release.set()
        with pytest.raises(RateLimited):
            await task

    return end


async def test_a_late_wait_of_the_vendor_outlasts_an_open_breaker(service: Service) -> None:
    await service.restart(breaker_failure_threshold=1, breaker_open_s=300)
    end = await _late_limit(service)
    await _outcome(service, TransientError())
    before = service.rows("SELECT * FROM integration_health")[0]
    await end()
    after = service.rows("SELECT * FROM integration_health")[0]
    for column in ("breaker", "open_until_at", "open_duration_s", "consecutive_failures"):
        assert after[column] == before[column]
    service.clock.advance(1_199_999)
    await service.restart()
    for manual in (False, True):
        assert isinstance(await service.poll(manual=manual), BackoffActive)
    service.clock.advance(1)
    assert await service.poll() is None
    assert await _state(service) == ("ok", "closed", None)


async def test_a_wait_that_arrives_during_a_trial_outlasts_its_success(service: Service) -> None:
    await service.restart(breaker_failure_threshold=1, breaker_open_s=300)
    end = await _late_limit(service)
    await _outcome(service, TransientError())
    service.clock.advance(300_000)
    release = asyncio.Event()
    trial = await _started(service, release.wait)
    await end()
    release.set()
    await trial
    assert await _state(service) == ("degraded", "closed", "rate_limited")
    health = await service.runner.health("deco")
    assert (health.consecutive_failures, health.next_attempt_at) == (0, START + 1_500_000)


@pytest.mark.parametrize("ending", ["reset", "lock"])
async def test_a_late_wait_does_not_undo_a_reset_or_a_lock(service: Service, ending: str) -> None:
    end = await _late_limit(service)
    if ending == "reset":
        await service.runner.reset("deco")
    else:
        await _outcome(service, AuthError("lockout_guard"))
    before = service.rows("SELECT * FROM integration_health")
    await end()
    assert service.rows("SELECT * FROM integration_health") == before


@pytest.mark.parametrize("blocked", ["login", "finish_login"])
async def test_a_login_from_before_a_reset_gives_no_session(
    service: Service, monkeypatch: pytest.MonkeyPatch, blocked: str
) -> None:
    entered, release = asyncio.Event(), asyncio.Event()
    target = service.adapter if blocked == "login" else service.storage
    original = getattr(target, blocked)

    async def slow(*args: Any) -> None:
        await original(*args)
        entered.set()
        await release.wait()

    monkeypatch.setattr(target, blocked, slow)
    task = asyncio.create_task(service.poll())
    await _reached(entered, task)
    monkeypatch.setattr(target, blocked, original)
    await service.runner.reset("deco")
    contacts = len(service.fake.contacts)
    release.set()
    assert await task is None
    # The second login, with the changed secret, comes before any read.
    assert len(service.fake.logins) == 2
    assert len(service.fake.contacts) == contacts + 2
    assert await service.poll() is None
    assert len(service.fake.logins) == 2


# Codes, secrets and writes


async def test_a_secret_in_the_form_of_a_code_is_not_stored(
    service: Service, caplog: pytest.LogCaptureFixture
) -> None:
    canary = "hscanary_5d0c7f0e"
    service.redactor.register("deco/password", canary)
    for code in (canary, "hscanary_never_registered"):
        error = await _outcome(service, AuthError(code))
        assert error is not None and error.code == "invalid_code"
        service.clock.advance(HOUR)
    for text in (service.dump(), caplog.text, *(str(vars(item)) for item in caplog.records)):
        assert "hscanary" not in text


def test_every_code_of_the_contract_has_a_summary() -> None:
    kinds = [AdapterError]
    for kind in kinds:
        kinds += kind.__subclasses__()
    assert {kind.default_code for kind in kinds} <= set(ERROR_SUMMARIES)


async def test_a_status_that_is_none_is_not_shown(service: Service) -> None:
    status: Any = "hscanary"
    error = await _outcome(service, TransientError(status=status))
    assert isinstance(error, TransientError)
    assert "hscanary" not in f"{error} {service.dump()}"


async def test_a_slow_keychain_blocks_no_other_call(
    service: Service, monkeypatch: pytest.MonkeyPatch
) -> None:
    entered, release = threading.Event(), threading.Event()
    get = service.secrets.get

    def slow(name: str) -> str:
        entered.set()
        release.wait(10)
        return get(name)

    monkeypatch.setattr(service.secrets, "get", slow)
    reading = asyncio.create_task(service.poll())
    assert await asyncio.to_thread(entered.wait, 5)
    await _call(service, service.adapter.capabilities)
    assert not reading.done()
    release.set()
    assert await reading is None


async def test_a_missing_secret_stays_the_reason_until_it_is_there(service: Service) -> None:
    missing = ("auth_failed", "closed", "secret_missing")
    service.secrets.delete("deco/password")
    await service.restart()
    await _call(service, service.adapter.capabilities)
    assert await _state(service) == missing
    await service.runner.reset("deco")
    assert await _state(service) == missing
    service.secrets.set("deco/password", PASSWORD)
    await _call(service, service.adapter.capabilities)
    assert await _state(service) == ("ok", "closed", None)


def _written(
    status: VerifyStatus, code: str | None = None, detail: str | None = None
) -> Callable[[], Awaitable[WriteResult]]:
    async def fn() -> WriteResult:
        return WriteResult(status, {"value": "on"}, {"value": "off"}, detail, code)

    return fn


@pytest.mark.parametrize(
    ("code", "reason"),
    [
        (None, "write_failed"),
        ("response_changed", "response_changed"),
        ("hscanary", "invalid_code"),
    ],
)
async def test_a_failed_write_is_a_failure(service: Service, code: str | None, reason: str) -> None:
    await _open(service)
    service.clock.advance(900_000)
    fn = _written(VerifyStatus.FAILED, code, "upstream body with hscanary")
    result = await service.runner.call("deco", "write", fn, "write")
    assert (result.status, result.expected, result.observed) == (
        VerifyStatus.FAILED,
        {"value": "on"},
        {"value": "off"},
    )
    assert result.error_code == (code and reason)
    assert result.detail == ERROR_SUMMARIES.get(reason, "adapter call failed")
    assert "hscanary" not in f"{result} {service.dump()}"
    assert await _state(service) == ("failing", "open", reason)
    health = await service.runner.health("deco")
    assert (health.consecutive_failures, health.last_success_at) == (2, None)


@pytest.mark.parametrize("status", [VerifyStatus.UNVERIFIED, VerifyStatus.VERIFIED])
async def test_the_text_of_any_write_result_is_replaced(
    service: Service, status: VerifyStatus
) -> None:
    for code, shown in ((None, None), ("hscanary", "invalid_code"), ("timeout", "timeout")):
        fn = _written(status, code, "hscanary")
        result = await service.runner.call("deco", "write", fn, "write")
        assert (result.status, result.error_code) == (status, shown)
        assert "hscanary" not in str(result)


async def test_a_failed_write_can_report_a_refused_login(service: Service) -> None:
    fn = _written(VerifyStatus.FAILED, "lockout_guard")
    await service.runner.call("deco", "write", fn, "write")
    assert await _state(service) == ("auth_failed", "locked", "lockout_guard")


async def test_an_unverified_write_shows_a_working_integration(service: Service) -> None:
    await _open(service)
    service.clock.advance(900_000)
    result = await service.runner.call("deco", "write", _written(VerifyStatus.UNVERIFIED), "write")
    assert result.status is VerifyStatus.UNVERIFIED
    assert await _state(service) == ("ok", "closed", None)


# The shared cases themselves


@pytest.mark.parametrize("flaw", ["ignores the answer", "asks nobody"])
async def test_the_redaction_case_fails_for_an_adapter_that_shows_no_error(
    service: Service, caplog: pytest.LogCaptureFixture, flaw: str
) -> None:
    async def read(adapter: Any) -> object:
        if flaw == "asks nobody":
            raise ProtocolError
        try:
            return await adapter.read()
        except ProtocolError:
            return None

    service.case = replace(service.case, read=read)
    with pytest.raises(AssertionError):
        await AdapterContract().test_an_error_body_appears_nowhere(
            service, caplog, "fail_reads", "protocol"
        )
