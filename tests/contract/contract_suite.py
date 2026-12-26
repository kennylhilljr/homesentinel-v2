"""The shared contract cases (AT-PLAT-60).

A test module runs them against an adapter and its fake with a subclass::

    class TestMyAdapter(AdapterContract):
        @pytest.fixture
        def case(self) -> AdapterCase: ...

``case`` can be parametrized, for example over the adapter registry.
"""

import asyncio
import logging
import sqlite3
import traceback
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from contextlib import asynccontextmanager, closing
from dataclasses import dataclass, field
from pathlib import Path
from random import Random
from typing import Any, Protocol

import httpx
import pytest

from homesentinel.adapters.base import (
    Adapter,
    AdapterError,
    AuthError,
    BreakerState,
    BudgetExceeded,
    CircuitOpen,
    HealthState,
    ProtocolError,
    TransientError,
    VerifyStatus,
    WriteResult,
)
from homesentinel.adapters.runner import AdapterRunner
from homesentinel.db.connection import ReadPool, open_read_only, open_read_write
from homesentinel.db.migrate import migrate
from homesentinel.db.repos.integrations import SqlIntegrationStorage
from homesentinel.db.writer import Writer
from homesentinel.secrets.memory import MemorySecretStore
from homesentinel.secrets.redact import Redactor
from homesentinel.timeutil import ManualClock

START = 1_800_000_000_000
MINUTE = 60_000
HOUR = 60 * MINUTE
CANARY = "HSCANARY-5d0c7f0e-not-registered"
FAILURES = {"auth": AuthError, "transient": TransientError, "protocol": ProtocolError}


class VendorFake(Protocol):
    """What the shared cases need from a fake. A failure stays until it is set to None."""

    contacts: list[int]  # when anything reached the vendor, in clock milliseconds
    logins: list[int]
    ignore_writes: bool  # accept a write and keep the old state
    hide_writes: bool  # accept a write, and then give no read-back that could confirm it
    transport: httpx.AsyncBaseTransport | None  # None when the adapter does not use HTTP

    def fail_logins(self, kind: str | None, text: str = "") -> None:
        """Answer logins with ``auth``, ``transient`` or ``protocol``, and this text."""
        ...

    def fail_reads(self, kind: str | None, text: str = "") -> None: ...

    def expire_session(self) -> None: ...


@dataclass(frozen=True)
class AdapterCase:
    """An adapter under test. ``settings`` is its pydantic section, and is enabled."""

    make_adapter: Callable[[VendorFake], Any]
    make_fake: Callable[[ManualClock], VendorFake]
    settings: Any
    read: Callable[[Any], Awaitable[object]]
    write: Callable[[Any], Awaitable[WriteResult]] | None = None
    has_login: bool = True  # False only for an integration that never logs in
    secrets: Mapping[str, str] = field(default_factory=dict)  # by Keychain item name
    required_secrets: tuple[str, ...] = ()  # by field


class Service:
    """The runner over a real database. The fake and the clock outlive a restart."""

    def __init__(self, case: AdapterCase, path: Path, clock: ManualClock) -> None:
        self.case = case
        self.clock = clock
        self.path = path
        self.settings = case.settings
        self.fake = case.make_fake(clock)
        self.redactor = Redactor()
        self.secrets = MemorySecretStore(case.secrets, on_read=self.redactor.register)
        self.random = Random(7)  # noqa: S311
        self.adapter: Any = None
        self._timeouts: list[asyncio.Timeout] = []
        self.runner: AdapterRunner
        self.storage: SqlIntegrationStorage
        self._writer: Writer
        self._pool: ReadPool

    @property
    def name(self) -> str:
        return str(self.adapter.name)

    async def start(self, **settings: Any) -> None:
        self.settings = self.settings.model_copy(update=settings)
        self._writer = Writer(self.path, redact=self.redactor.event)
        self._writer.start()
        self._pool = ReadPool(self.path, size=1)
        self.storage = SqlIntegrationStorage(self._writer, self._pool, self.clock)
        self.runner = AdapterRunner(
            self.storage,
            self.redactor,
            self.secrets,
            clock=self.clock,
            random=self.random,
            transport=lambda _: self.fake.transport,
            timeout=self._timeout,
        )
        self.adapter = self.case.make_adapter(self.fake)
        checked: Adapter = self.adapter
        await self.runner.add(checked, self.settings, required_secrets=self.case.required_secrets)

    def _timeout(self, delay_s: float) -> asyncio.Timeout:
        self._timeouts.append(asyncio.timeout(delay_s))
        return self._timeouts[-1]

    def expire(self) -> None:
        """Let the time limit of the latest call run out now, without any waiting."""
        self._timeouts[-1].reschedule(asyncio.get_running_loop().time())

    async def stop(self) -> None:
        await self.runner.stop()
        self._pool.close()
        assert self._writer.drain()

    async def restart(self, **settings: Any) -> None:
        await self.stop()
        await self.start(**settings)

    async def read(self, *, manual: bool = False) -> object:
        return await self.runner.call(
            self.name, "read", lambda: self.case.read(self.adapter), "read", manual=manual
        )

    async def poll(self, *, manual: bool = False) -> AdapterError | None:
        """Read once, as a job does, and return the error."""
        try:
            await self.read(manual=manual)
        except AdapterError as error:
            return error
        return None

    async def poll_for(self, duration_ms: int, every_ms: int = MINUTE) -> None:
        for _ in range(duration_ms // every_ms):
            await self.poll()
            self.clock.advance(every_ms)

    def rows(self, query: str) -> list[dict[str, Any]]:
        with closing(open_read_only(self.path)) as conn:
            return [dict(row) for row in conn.execute(query)]

    def dump(self) -> str:
        with closing(sqlite3.connect(self.path)) as conn:
            return "\n".join(conn.iterdump())


@asynccontextmanager
async def running_service(case: AdapterCase, tmp_path: Path) -> AsyncIterator[Service]:
    """Run the service with an adapter over a new database."""
    path = tmp_path / "hs.db"
    with closing(open_read_write(path)) as conn:
        migrate(conn, tmp_path / "backups")
    service = Service(case, path, ManualClock(START))
    await service.start()
    try:
        yield service
    finally:
        await service.stop()


def most_in_an_hour(times: list[int]) -> int:
    """Return the largest number of entries in any sliding hour."""
    return max((sum(t <= u < t + HOUR for u in times) for t in times), default=0)


class AdapterContract:
    """The shared cases. The subclass or its module provides the ``case`` fixture."""

    @pytest.fixture
    async def service(self, case: AdapterCase, tmp_path: Path) -> AsyncIterator[Service]:
        async with running_service(case, tmp_path) as service:
            yield service

    @pytest.mark.at("AT-PLAT-60")
    async def test_a_read_succeeds_and_health_is_ok(self, service: Service) -> None:
        before = await service.runner.health(service.name)
        assert (before.state, before.breaker) == (HealthState.UNKNOWN, BreakerState.CLOSED)
        assert service.fake.contacts == []
        await service.read()
        health = await service.runner.health(service.name)
        assert (health.state, health.breaker) == (HealthState.OK, BreakerState.CLOSED)
        assert (health.last_success_at, health.last_error_code) == (START, None)
        assert health.logins_last_hour == len(service.fake.logins)

    @pytest.mark.at("AT-PLAT-60")
    async def test_capabilities_are_well_formed(self, service: Service) -> None:
        capabilities = await service.runner.call(
            service.name, "capabilities", service.adapter.capabilities, "read"
        )
        names = [item.name for item in capabilities]
        assert names and len(set(names)) == len(names)
        assert all(item.supported or item.reason for item in capabilities)

    @pytest.mark.at("AT-PLAT-60", "AT-PLAT-18")
    @pytest.mark.parametrize("kind", ["auth", "transient"])
    async def test_logins_stay_in_budget_across_restarts(self, service: Service, kind: str) -> None:
        budget = service.settings.login_budget_per_hour
        if not service.case.has_login:
            pytest.skip("the integration has no login")
        # Only the budget may stop the logins here.
        await service.restart(
            max_failed_logins=1000, breaker_failure_threshold=1000, backoff_base_s=1,
            backoff_max_s=1,
        )  # fmt: skip
        service.fake.fail_logins(kind)
        for _ in range(4):
            await service.poll_for(HOUR // 2)
            await service.restart()
        assert most_in_an_hour(service.fake.logins) == budget
        assert len(service.fake.logins) <= 3 * budget

    @pytest.mark.at("AT-PLAT-60")
    async def test_a_refused_login_makes_no_call(self, service: Service) -> None:
        await service.restart(login_budget_per_hour=0)
        if not service.case.has_login:
            await service.read()
            assert service.fake.logins == []
            return
        with pytest.raises(BudgetExceeded) as caught:
            await service.read()
        assert caught.value.budget == "login"
        assert service.fake.contacts == []

    @pytest.mark.at("AT-PLAT-60")
    async def test_an_expired_session_gives_one_login(self, service: Service) -> None:
        if not service.case.has_login:
            pytest.skip("the integration has no login")
        await service.read()
        service.fake.expire_session()
        await service.read()
        assert len(service.fake.logins) == 2
        assert (await service.runner.health(service.name)).consecutive_failures == 0

    @pytest.mark.at("AT-PLAT-60")
    async def test_an_open_breaker_makes_no_call_until_its_trial(self, service: Service) -> None:
        await service.restart(breaker_failure_threshold=2, backoff_base_s=1, backoff_max_s=1)
        service.fake.fail_reads("transient")
        for _ in range(2):
            assert isinstance(await service.poll(), TransientError)
            service.clock.advance(1000)
        health = await service.runner.health(service.name)
        assert (health.state, health.breaker) == (HealthState.FAILING, BreakerState.OPEN)
        contacts = len(service.fake.contacts)
        await service.restart()
        assert isinstance(await service.poll(), CircuitOpen)
        assert len(service.fake.contacts) == contacts
        service.fake.fail_reads(None)
        service.clock.advance(service.settings.breaker_open_s * 1000)
        assert await service.poll() is None
        assert (await service.runner.health(service.name)).breaker is BreakerState.CLOSED

    @pytest.mark.at("AT-PLAT-60")
    async def test_a_changed_response_degrades(self, service: Service) -> None:
        service.fake.fail_reads("protocol")
        assert isinstance(await service.poll(), ProtocolError)
        health = await service.runner.health(service.name)
        assert (health.state, health.last_error_code) == (HealthState.DEGRADED, "response_changed")

    @pytest.mark.at("AT-PLAT-60", "AT-PLAT-16")
    @pytest.mark.parametrize("target", ["fail_logins", "fail_reads"])
    @pytest.mark.parametrize("kind", ["auth", "transient", "protocol"])
    async def test_an_error_body_appears_nowhere(
        self, service: Service, caplog: pytest.LogCaptureFixture, target: str, kind: str
    ) -> None:
        caplog.set_level(logging.DEBUG)
        logs_in = target == "fail_logins"
        if logs_in and not service.case.has_login:
            pytest.skip("the integration has no login")
        getattr(service.fake, target)(kind, CANARY)
        error = await service.poll()
        # Otherwise nothing was tested: the vendor was not asked, or its answer was ignored.
        assert type(error) is FAILURES[kind]
        logins, contacts = len(service.fake.logins), len(service.fake.contacts)
        assert logins == 1 if logs_in else contacts > logins
        assert any(record.name.startswith("homesentinel.adapters") for record in caplog.records)
        shown = "".join(traceback.format_exception(error))
        for text in (caplog.text, service.dump(), shown, repr(error)):
            assert CANARY not in text

    @pytest.mark.at("AT-PLAT-60")
    @pytest.mark.parametrize(
        ("mode", "status"),
        [
            (None, VerifyStatus.VERIFIED),
            ("ignore_writes", VerifyStatus.FAILED),
            ("hide_writes", VerifyStatus.UNVERIFIED),
        ],
    )
    async def test_a_write_reports_its_read_back(
        self, service: Service, mode: str | None, status: VerifyStatus
    ) -> None:
        write = service.case.write
        if write is None:
            pytest.skip("the adapter has no write")
        if mode is not None:
            setattr(service.fake, mode, True)
        result = await service.runner.call(
            service.name, "write", lambda: write(service.adapter), "write"
        )
        assert result.status is status

    @pytest.mark.at("AT-PLAT-60")
    async def test_auth_failures_lock_until_a_reset(self, service: Service) -> None:
        if not service.case.has_login:
            pytest.skip("the integration has no login")
        await service.restart(max_failed_logins=1)
        service.fake.fail_logins("auth")
        assert isinstance(await service.poll(), AuthError)
        service.fake.fail_logins(None)
        service.clock.advance(10 * HOUR)
        assert isinstance(await service.poll(manual=True), CircuitOpen)
        assert len(service.fake.logins) == 1
        health = await service.runner.health(service.name)
        assert (health.state, health.breaker) == (HealthState.AUTH_FAILED, BreakerState.LOCKED)
        await service.runner.reset(service.name)
        assert await service.poll() is None
        assert len(service.fake.logins) == 2
