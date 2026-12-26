"""The adapter runner: the only way to call an adapter (spec 4.1 to 4.4).

It enforces budgets, backoff, the circuit breaker and timeouts, keeps the health of every
integration, and replaces the text of every error, which can hold an upstream body, by a summary.
"""

import asyncio
import logging
from collections.abc import Awaitable, Callable, Coroutine, Sequence
from contextlib import AbstractAsyncContextManager, suppress
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from random import SystemRandom
from typing import Any, Literal, Protocol, cast

import httpx

from homesentinel.adapters.backoff import RandomSource, backoff_delay_ms, minimum_backoff_ms
from homesentinel.adapters.base import (
    Adapter,
    AdapterContext,
    AdapterError,
    AdapterSettings,
    AuthError,
    BackoffActive,
    BreakerState,
    BudgetExceeded,
    CallRefused,
    CircuitOpen,
    Health,
    HealthState,
    RateLimited,
    SecretMissing,
    SessionExpired,
    TransientError,
    Unsupported,
    VerifyStatus,
    WriteResult,
)
from homesentinel.adapters.breaker import Breaker
from homesentinel.adapters.budget import WINDOW_MS, RequestBudget
from homesentinel.runtime.logging import ERROR_SUMMARIES, log_adapter_error
from homesentinel.secrets.redact import Redactor
from homesentinel.secrets.store import SecretMissingError, SecretStore, SecretStoreError
from homesentinel.timeutil import SYSTEM_CLOCK, Clock

type CallKind = Literal["read", "write", "login"]
type LoginOutcome = Literal["ok", "auth_failed", "error"]

# These lock the breaker at once, whatever the count (spec 4.7 and 4.10).
_LOCKING = frozenset({"host_key_mismatch", "lockout_guard"})
# These say more than `lockout_guard`, so a lock keeps them.
_OWN_REASON = frozenset({"host_key_mismatch", "key_rejected", "key_permissions"})
# With one of these as the last error the state is `auth_failed`, locked or not (spec 4.4).
_AUTH_REASONS = _LOCKING | _OWN_REASON | {"secret_missing"}

_log = logging.getLogger(__name__)


@dataclass(frozen=True)
class HealthRecord:
    """The health of an integration that is stored and restored."""

    integration: str
    enabled: bool = True
    state: HealthState = HealthState.UNKNOWN
    breaker: Breaker = field(default_factory=Breaker)
    next_attempt_at: int | None = None
    consecutive_failures: int = 0
    consecutive_auth_failures: int = 0
    last_success_at: int | None = None
    last_failure_at: int | None = None
    last_error_code: str | None = None  # None after a success or a reset
    last_error: str | None = None


class IntegrationStorage(Protocol):
    """What the runner needs from the database. The lifecycle passes in the repository."""

    async def load_health(self, integration: str) -> HealthRecord | None: ...

    async def save_health(self, record: HealthRecord) -> None:
        """Store the record. In the same transaction, log a change of state or breaker, emit
        ``integration.health_changed`` for it, and raise one alert when the breaker locks.
        """
        ...

    async def reserve_login(
        self, integration: str, *, now_ms: int, window_ms: int, limit: int
    ) -> int | None:
        """Write a login attempt to the ledger and return its id.

        Returns None, and writes nothing, if the window that ends now has ``limit`` attempts.
        """
        ...

    async def finish_login(self, attempt_id: int, outcome: LoginOutcome) -> None: ...

    async def count_logins(self, integration: str, *, now_ms: int, window_ms: int) -> int: ...


@dataclass(eq=False)
class _Entry:
    """One integration."""

    settings: AdapterSettings
    record: HealthRecord
    required_secrets: Sequence[str] = ()
    adapter: Adapter | None = None  # None when it could not be built
    http: httpx.AsyncClient | None = None
    requests: RequestBudget = field(default_factory=RequestBudget)
    login_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    logged_in: bool = False
    session: int = 0  # the number of the current or last session
    epoch: int = 0  # moves with the breaker, so that a late result is recognized
    resets: int = 0  # tells a login that a reset made its session worthless
    failures: int = 0  # every counted failure, so that an older success cannot erase one
    missing: set[str] = field(default_factory=set)  # the secrets known to be absent
    trial: "_Call | None" = None  # the one call that a half-open breaker allows


@dataclass(eq=False)
class _Call:
    entry: _Entry
    manual: bool
    epoch: int = 0
    session: int = 0  # the last session that this call can have used
    resets: int = 0
    failures: int = 0
    login_error: AdapterError | None = None  # of a login inside the call; recorded there
    done: bool = False


_current: ContextVar[_Call | None] = ContextVar("adapter_call", default=None)


@dataclass(eq=False)
class _Permit:
    """Allows one login of one adapter, for one attempt in the ledger."""

    adapter: Adapter
    used: bool = False


_permit: ContextVar[_Permit | None] = ContextVar("login_permit", default=None)


class _GuardedLogin:
    """Stands in for the ``login`` of an adapter, so that no detour reaches the vendor."""

    def __init__(self, adapter: Adapter) -> None:
        login = adapter.login
        self._adapter = adapter
        self.login: Callable[[], Awaitable[None]] = (
            login.login if isinstance(login, _GuardedLogin) else login
        )

    async def __call__(self) -> None:
        permit = _permit.get()
        if permit is None or permit.adapter is not self._adapter or permit.used:
            raise CallRefused("login_not_allowed")
        permit.used = True
        await self.login()


class _CountingTransport(httpx.AsyncBaseTransport):
    """Counts each request before it is sent. No use of the client can get around it."""

    def __init__(self, inner: httpx.AsyncBaseTransport, count: Callable[[], None]) -> None:
        self._inner = inner
        self._count = count

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        self._count()
        return await self._inner.handle_async_request(request)

    async def aclose(self) -> None:
        await self._inner.aclose()


class AdapterRunner:
    """Runs the calls of every adapter. All methods belong to one event loop.

    ``transport`` can replace the HTTP transport of an integration, for recording and replay.
    ``timeout`` makes the time limit of a call, so that a test can end one without waiting.
    """

    def __init__(
        self,
        storage: IntegrationStorage,
        redactor: Redactor,
        secrets: SecretStore,
        *,
        clock: Clock = SYSTEM_CLOCK,
        random: RandomSource | None = None,
        transport: Callable[[str], httpx.AsyncBaseTransport | None] | None = None,
        timeout: Callable[[float], AbstractAsyncContextManager[Any]] = asyncio.timeout,
    ) -> None:
        self._storage = storage
        self._redactor = redactor
        self._secrets = secrets
        self._clock = clock
        self._random = random or SystemRandom()
        self._transport = transport or (lambda _: None)
        self._timeout = timeout
        self._entries: dict[str, _Entry] = {}

    # Life cycle.

    async def add(
        self, adapter: Adapter, settings: AdapterSettings, *, required_secrets: Sequence[str] = ()
    ) -> None:
        """Restore the health of an integration and start its adapter, without an outbound call.

        ``required_secrets`` names the fields without which a login cannot work. While one is
        missing the health says so, and no login is spent on it. An adapter that cannot start is
        marked as in ``add_failed``.
        """
        name = adapter.name
        entry = await self._restore(name, settings, required_secrets)
        http = httpx.AsyncClient(
            transport=_CountingTransport(
                self._transport(name) or httpx.AsyncHTTPTransport(),
                lambda: self._count_request(name),
            ),
            timeout=settings.timeout_s,
            trust_env=False,  # neither a proxy nor .netrc may come from the environment
        )
        context: AdapterContext[Any] = AdapterContext(
            settings=lambda: entry.settings,
            http=http,
            secret=lambda item: self._secret(name, item),
            ensure_login=lambda: self.ensure_login(name),
            count_request=lambda: self._count_request(name),
        )
        try:
            # Before the adapter gets the chance to call it.
            setattr(adapter, "login", _GuardedLogin(adapter))  # noqa: B010  (mypy)
            await adapter.start(context)
        except Exception:
            await http.aclose()
            await self._mark_construct_error(entry)
            return
        entry.adapter, entry.http = adapter, http
        with suppress(SecretStoreError):  # then it is not known; the first login will tell
            await self._check_secrets(entry)
        if entry.missing:
            log_adapter_error(_log, self._redactor, SecretMissing.default_code, integration=name)
        await self._update(entry)

    async def add_failed(self, integration: str, settings: AdapterSettings) -> None:
        """Mark an integration whose adapter could not be built as ``construct_error``."""
        await self._mark_construct_error(await self._restore(integration, settings, ()))

    async def configure(self, integration: str, settings: AdapterSettings) -> None:
        """Apply changed settings, ``enabled`` included."""
        entry = self._entries[integration]
        entry.settings = settings
        if entry.http is not None:
            entry.http.timeout = httpx.Timeout(settings.timeout_s)
        await self._update(entry)

    async def reset(self, integration: str) -> None:
        """Close the breaker and forget the failures, after a decision of the owner.

        For ``POST /integrations/{name}/reset`` and for a changed secret. The next call logs in
        again, even if a login is under way. The login budget stays as it is.
        """
        entry = self._entries[integration]
        entry.logged_in = False
        entry.trial = None
        entry.epoch += 1  # nothing that started before may count, except a refused login
        entry.resets += 1
        unusable = entry.adapter is None
        await self._update(
            entry,
            breaker=Breaker(),
            next_attempt_at=None,
            consecutive_failures=0,
            consecutive_auth_failures=0,
            last_error_code=entry.record.last_error_code if unusable else None,
            last_error=entry.record.last_error if unusable else None,
        )
        with suppress(SecretStoreError):
            await self._check_secrets(entry)
        await self._update(entry)

    async def health(self, integration: str) -> Health:
        entry = self._entries[integration]
        now = self._clock.now_ms()
        logins = await self._storage.count_logins(integration, now_ms=now, window_ms=WINDOW_MS)
        record = self._shown(entry)
        return Health(
            integration=integration,
            enabled=record.enabled,
            state=record.state,
            breaker=record.breaker.state,
            last_success_at=record.last_success_at,
            last_failure_at=record.last_failure_at,
            last_error_code=record.last_error_code,
            last_error=record.last_error,
            consecutive_failures=record.consecutive_failures,
            consecutive_auth_failures=record.consecutive_auth_failures,
            logins_last_hour=logins,
            requests_last_hour=entry.requests.used(now),
            next_attempt_at=record.next_attempt_at,
        )

    async def stop(self) -> None:
        """Stop every adapter and close its connections. An error does not stop the others."""
        for entry in self._entries.values():
            await self._close(entry)

    # Calls.

    async def call[T](
        self,
        integration: str,
        op: str,
        fn: Callable[[], Awaitable[T]],
        kind: CallKind,
        *,
        manual: bool = False,
    ) -> T:
        """Run one operation of an adapter within its limits.

        Raises ``CallRefused`` if a limit does not allow it, and another ``AdapterError`` if it
        fails. After ``SessionExpired`` the runner logs in once and runs ``fn`` once more from
        its beginning, all within the one ``timeout_s``, so ``fn`` must be safe to repeat.

        ``manual`` is for "retry now" and the connection test. It allows a disabled integration
        and ends a backoff early, but never below the minimum backoff or the wait that the vendor
        asked for. It never passes a breaker or a budget. With the kind ``login``, ``fn`` must be
        the ``login`` of the adapter, and runs under the rules of ``ensure_login``. No other kind
        takes that function, and one that calls it in some other way gets ``CallRefused``.

        A ``WriteResult`` reaches the caller with a known ``error_code``, and with the summary of
        that code in place of any other ``detail``. ``FAILED`` counts as a failure. ``UNVERIFIED``
        counts as a success of the integration, which answered, though not of the write.
        """
        entry = self._entries[integration]
        call = _Call(entry, manual)
        run: Callable[[], Awaitable[T]] = fn
        if entry.adapter is not None and (kind == "login") != _is_login(entry.adapter, fn):
            raise ValueError("the login of the adapter, and nothing else, runs as a login call")
        if kind == "login":
            run = cast("Callable[[], Awaitable[T]]", lambda: self._login(entry, call))
        self._refuse(entry, call)
        breaker = entry.record.breaker.at(self._clock.now_ms())
        trial = breaker.state is BreakerState.HALF_OPEN
        if trial:
            entry.trial = call
        try:
            if breaker != entry.record.breaker:
                await self._update(entry, breaker=breaker)
                self._refuse(entry, call)  # a late refused login may have locked it meanwhile
            call.epoch, call.resets, call.failures = entry.epoch, entry.resets, entry.failures
            _log.debug("adapter call op=%s kind=%s", op, kind, extra={"integration": integration})
            value, error = await self._run(call, run)
            if call.login_error is not None:  # recorded already, and nothing outweighs it
                if error is None:
                    return cast(T, value)
                error = self._clean(call.login_error)
            elif error is not None:
                await self._failed(call, error)
            else:
                failed = isinstance(value, WriteResult) and value.status is VerifyStatus.FAILED
                if failed:
                    await self._failed(call, self._write_error(cast(WriteResult, value)))
                else:
                    await self._succeeded(call)
                return cast(T, value)
        finally:
            if entry.trial is call:
                entry.trial = None
        raise error

    async def ensure_login(self, integration: str) -> None:
        """Log in unless there is a session. This is the only way to log in.

        Inside a call it is a part of that call. Anywhere else it is a call of its own.
        """
        entry = self._entries[integration]
        call = _current.get()
        if call is not None and call.entry is entry and not call.done:
            await self._login(entry, call)
        elif not entry.logged_in and entry.adapter is not None:
            await self.call(integration, "login", entry.adapter.login, "login")

    async def _run[T](
        self, call: _Call, fn: Callable[[], Awaitable[T]]
    ) -> tuple[T | None, AdapterError | None]:
        """Run the function and return its value or its error, which is safe to show."""
        token = _current.set(call)
        try:
            async with self._timeout(call.entry.settings.timeout_s):
                value = await self._with_session(call, fn)
            if isinstance(value, WriteResult):
                value = cast(T, self._clean_result(value))
            return value, None
        except Exception as raised:
            return None, self._clean(raised)
        finally:
            call.done = True
            _current.reset(token)

    async def _with_session[T](self, call: _Call, fn: Callable[[], Awaitable[T]]) -> T:
        entry = call.entry
        call.session = entry.session
        try:
            return await fn()
        except SessionExpired:
            self._forget_session(call)
        await self._login(entry, call)
        try:
            return await fn()
        except SessionExpired:
            self._forget_session(call)
            raise

    def _forget_session(self, call: _Call) -> None:
        # Another call may have replaced the expired session already.
        if call.session == call.entry.session:
            call.entry.logged_in = False

    async def _login(self, entry: _Entry, call: _Call) -> None:
        async with entry.login_lock:
            if entry.logged_in:
                call.session = entry.session
                return
            # Again, because another login may have failed while this one waited.
            self._refuse(entry, call)
            if entry.epoch != call.epoch and entry.record.breaker.state is not BreakerState.CLOSED:
                raise CircuitOpen
            await self._check_secrets(entry)
            if entry.missing:
                raise SecretMissing(min(entry.missing))
            limit = entry.settings.login_budget_per_hour
            attempt = await self._storage.reserve_login(
                entry.record.integration,
                now_ms=self._clock.now_ms(),
                window_ms=WINDOW_MS,
                limit=limit,
            )
            if attempt is None:
                raise self._exhausted(entry, "login", limit)
            assert entry.adapter is not None  # noqa: S101  (_refuse raised otherwise)
            resets = entry.resets
            outcome: LoginOutcome = "ok"
            error: AdapterError | None = None
            token = _permit.set(_Permit(entry.adapter))
            try:
                await entry.adapter.login()
            except Exception as raised:
                error = self._clean(raised)
                outcome = "auth_failed" if isinstance(error, AuthError) else "error"
            except BaseException:  # cancelled, perhaps by the timeout of the call
                await _complete(self._storage.finish_login(attempt, "error"))
                raise
            finally:
                _permit.reset(token)
            # From here to the first await nothing can interrupt, so the outcome is never lost.
            if error is None and entry.resets == resets:
                entry.logged_in = True
                entry.session += 1
                call.session = entry.session
                # Stored with the result of the call.
                entry.record = replace(entry.record, consecutive_auth_failures=0)
            if error is not None and not isinstance(error, CallRefused):
                call.login_error = error
            await _complete(self._settle_login(call, attempt, outcome))
            if error is not None:
                raise error
            if entry.resets != resets:  # before the login ended, or while it was stored
                # It may have used the old secret. The call logs in once more, within the budget.
                raise SessionExpired

    async def _settle_login(self, call: _Call, attempt: int, outcome: LoginOutcome) -> None:
        try:
            if call.login_error is not None:
                await self._failed(call, call.login_error)
        finally:
            await self._storage.finish_login(attempt, outcome)

    def _refuse(self, entry: _Entry, call: _Call) -> None:
        """Raise ``CallRefused`` if this call may not reach the vendor now."""
        now = self._clock.now_ms()
        settings, record = entry.settings, entry.record
        if entry.adapter is None:
            raise CallRefused("construct_error")
        if not settings.enabled and not call.manual:
            raise CallRefused("integration_disabled")
        state = record.breaker.at(now).state
        busy = entry.trial is not None and entry.trial is not call
        if state in (BreakerState.OPEN, BreakerState.LOCKED) or busy:
            raise CircuitOpen
        wait = record.next_attempt_at
        if wait is None:
            return
        if (
            call.manual
            and record.last_failure_at is not None
            and record.last_error_code != RateLimited.default_code
        ):
            minimum = minimum_backoff_ms(settings.backoff_base_s, settings.backoff_max_s)
            wait = min(wait, record.last_failure_at + minimum)
        if now < wait:
            raise BackoffActive(wait)

    # Requests and secrets.

    def _count_request(self, integration: str) -> None:
        entry = self._entries[integration]
        limit = entry.settings.request_budget_per_hour
        if not entry.requests.take(self._clock.now_ms(), limit=limit):
            raise self._exhausted(entry, "request", limit)

    def _exhausted(
        self, entry: _Entry, budget: Literal["login", "request"], limit: int
    ) -> BudgetExceeded:
        error = BudgetExceeded(budget, limit)
        integration = entry.record.integration
        log_adapter_error(_log, self._redactor, error.code, integration=integration)
        return error

    async def _secret(self, integration: str, item: str) -> str:
        name = f"{integration}/{item}"
        try:
            # In a thread, because the Keychain runs a child process.
            value = await asyncio.to_thread(self._secrets.get, name)
        except SecretMissingError:
            raise SecretMissing(item) from None
        self._redactor.register(name, value)
        return value

    async def _check_secrets(self, entry: _Entry) -> None:
        """Find out which of the needed secrets are missing now."""
        for item in sorted({*entry.required_secrets, *entry.missing}):
            name = f"{entry.record.integration}/{item}"
            # In a thread, because the Keychain runs a child process.
            if await asyncio.to_thread(self._secrets.exists, name):
                entry.missing.discard(item)
            else:
                entry.missing.add(item)

    # Health.

    async def _succeeded(self, call: _Call) -> None:
        entry = call.entry
        if entry.missing:
            with suppress(SecretStoreError):
                await self._check_secrets(entry)
        if call.epoch != entry.epoch:
            return
        now = self._clock.now_ms()
        if call.failures != entry.failures:
            # Something failed after this call began, and its wait still holds.
            changes: dict[str, Any] = {"last_success_at": now}
            if entry.record.breaker.state is BreakerState.HALF_OPEN:  # this was the trial
                changes |= {"consecutive_failures": 0, "consecutive_auth_failures": 0}
            await self._update(entry, breaker=entry.record.breaker.succeeded(), **changes)
            return
        await self._update(
            entry,
            breaker=entry.record.breaker.succeeded(),
            next_attempt_at=None,
            consecutive_failures=0,
            consecutive_auth_failures=0,
            last_success_at=now,
            last_error_code=None,
            last_error=None,
        )

    async def _failed(self, call: _Call, error: AdapterError) -> None:
        """Record a failure. A refused call and a missing capability are none."""
        if isinstance(error, CallRefused | Unsupported):
            return
        entry, settings, record = call.entry, call.entry.settings, call.entry.record
        log_adapter_error(
            _log, self._redactor, error.code, integration=record.integration, status=error.status
        )
        auth = isinstance(error, AuthError)
        # A late result says nothing about the breaker of now, except that a login is refused.
        if record.breaker.state is BreakerState.LOCKED:
            return
        now = self._clock.now_ms()
        if call.epoch != entry.epoch and not auth:
            if isinstance(error, RateLimited) and call.resets == entry.resets:
                await self._keep_wait(entry, error, now)
            return
        if isinstance(error, SecretMissing):  # the vendor did not fail, so nothing counts
            entry.missing.add(error.field)
            await self._update(entry, last_failure_at=now)
            return
        entry.failures += 1
        failures = record.consecutive_failures + 1
        auth_failures = record.consecutive_auth_failures + auth
        breaker = record.breaker.failed(
            now,
            failures=failures,
            threshold=settings.breaker_failure_threshold,
            open_s=settings.breaker_open_s,
        )
        code: str | None = error.code
        text: str | None = str(error)
        limit = max(1, settings.max_failed_logins)
        if auth and (code in _LOCKING or auth_failures >= limit):
            breaker = breaker.locked()
            if code not in _OWN_REASON:
                code = "lockout_guard"
                text = self._summary("lockout_guard")
        wait = record.next_attempt_at or 0
        limited = record.last_error_code == RateLimited.default_code and wait > now
        if limited and breaker.state is not BreakerState.LOCKED:
            # Calls overlap. The reason stays too, because "retry now" recognizes the wait by it.
            code, text = record.last_error_code, record.last_error
        await self._update(
            entry,
            breaker=breaker,
            next_attempt_at=max(wait, now + self._delay(entry, failures, error)),
            consecutive_failures=failures,
            consecutive_auth_failures=auth_failures,
            last_failure_at=now,
            last_error_code=code,
            last_error=text,
        )

    async def _keep_wait(self, entry: _Entry, error: RateLimited, now: int) -> None:
        """Respect the wait that the vendor asked a late call for, and change nothing else."""
        entry.failures += 1  # so that the success of a running trial does not end the wait
        record = entry.record
        delay = self._delay(entry, max(1, record.consecutive_failures), error)
        await self._update(
            entry,
            next_attempt_at=max(record.next_attempt_at or 0, now + delay),
            last_failure_at=now,
            last_error_code=error.code,
            last_error=str(error),
        )

    def _delay(self, entry: _Entry, failures: int, error: AdapterError) -> int:
        return backoff_delay_ms(
            failures,
            base_s=entry.settings.backoff_base_s,
            max_s=entry.settings.backoff_max_s,
            random=self._random,
            hint_s=error.retry_after_s if isinstance(error, RateLimited) else None,
        )

    async def _mark_construct_error(self, entry: _Entry) -> None:
        code = "construct_error"
        log_adapter_error(_log, self._redactor, code, integration=entry.record.integration)
        await self._update(entry, last_error_code=code, last_error=self._summary(code))

    async def _update(self, entry: _Entry, **changes: Any) -> None:
        """Change the record at once, then store it."""
        record = replace(entry.record, **changes)
        if record.breaker.state is not entry.record.breaker.state:
            entry.epoch += 1
        entry.record = record
        await _complete(self._storage.save_health(self._shown(entry)))

    def _shown(self, entry: _Entry) -> HealthRecord:
        """Return the record as the world sees it.

        A missing secret is a condition of its own. It covers the last error, and no success of a
        call that does not need the secret can end it. The reason of a lock covers it in turn.
        """
        record = replace(entry.record, enabled=entry.settings.enabled)
        if entry.missing and record.breaker.state is not BreakerState.LOCKED:
            code = SecretMissing.default_code
            record = replace(record, last_error_code=code, last_error=self._summary(code))
        return replace(record, state=_state(record))

    async def _restore(
        self, integration: str, settings: AdapterSettings, required_secrets: Sequence[str]
    ) -> _Entry:
        if old := self._entries.get(integration):
            await self._close(old)
        record = await self._storage.load_health(integration) or HealthRecord(integration)
        if record.last_error_code in ("construct_error", SecretMissing.default_code):
            record = replace(record, last_error_code=None, last_error=None)  # found again if so
        entry = _Entry(settings, record, required_secrets)
        self._entries[integration] = entry
        return entry

    async def _close(self, entry: _Entry) -> None:
        closers: list[Callable[[], Awaitable[None]]] = []
        if entry.adapter is not None:
            closers.append(entry.adapter.stop)
        if entry.http is not None:
            closers.append(entry.http.aclose)
        for close in closers:
            try:
                await close()
            except Exception as raised:
                code = self._clean(raised).code
                integration = entry.record.integration
                log_adapter_error(_log, self._redactor, code, integration=integration)
        entry.logged_in = False

    # Errors.

    def _clean(self, raised: Exception) -> AdapterError:
        """Return an ``AdapterError`` without any text, cause or note that came from outside."""
        if isinstance(raised, AdapterError):
            error = raised
        elif isinstance(raised, TimeoutError | httpx.TimeoutException):
            error = TransientError("timeout")
        elif isinstance(raised, OSError | httpx.TransportError):
            error = TransientError("connection_failed")
        elif isinstance(raised, SecretStoreError):
            error = AdapterError("secret_store_failed")
        else:
            error = AdapterError("internal_error")
        error.code = _known(error.code)
        error.args = (self._summary(error.code, error.status),)
        error.__cause__ = error.__context__ = None
        error.__dict__.pop("__notes__", None)
        return error

    def _clean_result(self, result: WriteResult) -> WriteResult:
        """Return the result without any error text that came from outside."""
        code = None if result.error_code is None else _known(result.error_code)
        reason = "write_failed" if result.status is VerifyStatus.FAILED else None
        shown = code or reason
        detail = self._summary(shown) if result.detail and shown else None
        return replace(result, error_code=code, detail=detail)

    def _write_error(self, result: WriteResult) -> AdapterError:
        """Return the failure that a failed write stands for."""
        code = result.error_code or "write_failed"
        refused = code in _LOCKING | _OWN_REASON | {AuthError.default_code}
        return self._clean(AuthError(code) if refused else AdapterError(code))

    def _summary(self, code: str, status: int | None = None) -> str:
        """Return the text for a code. ``log_adapter_error`` logs the same."""
        text = ERROR_SUMMARIES.get(code, "adapter call failed")
        if isinstance(status, int) and 100 <= status <= 599:
            text += f" (status {status:d})"
        return self._redactor.error_message(text)


def _is_login(adapter: Adapter, fn: object) -> bool:
    login = adapter.login
    return fn == login or (isinstance(login, _GuardedLogin) and fn == login.login)


def _known(code: str) -> str:
    """Return the code if it is registered. A secret or an upstream answer can look like one."""
    return code if code in ERROR_SUMMARIES else "invalid_code"


def _state(record: HealthRecord) -> HealthState:
    """Derive the state, in the order of spec 4.4."""
    breaker, code = record.breaker.state, record.last_error_code
    if not record.enabled:
        return HealthState.DISABLED
    if breaker is BreakerState.LOCKED or code in _AUTH_REASONS:
        return HealthState.AUTH_FAILED
    if breaker is not BreakerState.CLOSED or code == "construct_error":
        return HealthState.FAILING
    if code is not None:
        return HealthState.DEGRADED
    # After a reset nothing is known until the next call.
    if record.last_success_at is None or record.last_success_at < (record.last_failure_at or 0):
        return HealthState.UNKNOWN
    return HealthState.OK


async def _complete(work: Coroutine[Any, Any, None]) -> None:
    """Finish this work even if the caller is cancelled, and only then pass that on."""
    task = asyncio.create_task(work)
    cancelled: asyncio.CancelledError | None = None
    while not task.done():
        try:
            await asyncio.wait({task})
        except asyncio.CancelledError as error:
            cancelled = error
    if cancelled is not None:
        if not task.cancelled():
            task.exception()  # looked at, because the cancellation is what the caller gets
        raise cancelled
    task.result()
