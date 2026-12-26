"""The adapter contract (spec 4.1): types, errors, ``Adapter`` and ``AdapterContext``."""

import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, ClassVar, Literal, Protocol

import httpx


class HealthState(StrEnum):
    UNKNOWN = "unknown"
    OK = "ok"
    DEGRADED = "degraded"
    FAILING = "failing"
    AUTH_FAILED = "auth_failed"
    DISABLED = "disabled"


class BreakerState(StrEnum):
    CLOSED = "closed"
    OPEN = "open"
    HALF_OPEN = "half_open"
    LOCKED = "locked"


class VerifyStatus(StrEnum):
    """The result of a write after its read-back (spec 4.5)."""

    VERIFIED = "verified"  # the read-back shows the intended state
    UNVERIFIED = "unverified"  # accepted, but not confirmed; never shown as success
    FAILED = "failed"  # refused, or the read-back contradicts it


@dataclass(frozen=True)
class Capability:
    name: str  # for example "mesh.client_steering.write"
    kind: Literal["read", "write"]
    supported: bool
    reason: str | None  # why it is unsupported
    probed_at: int | None  # ms


@dataclass(frozen=True)
class Health:
    integration: str
    enabled: bool
    state: HealthState
    breaker: BreakerState
    last_success_at: int | None
    last_failure_at: int | None
    last_error_code: str | None
    last_error: str | None  # redacted, at most 300 characters
    consecutive_failures: int
    consecutive_auth_failures: int
    logins_last_hour: int
    requests_last_hour: int
    next_attempt_at: int | None


@dataclass(frozen=True)
class WriteResult:
    status: VerifyStatus
    expected: dict[str, Any]  # what the write intended, without secrets
    observed: dict[str, Any] | None  # what the read-back showed
    detail: str | None  # the runner replaces it by the summary of the code
    error_code: str | None  # a code of ERROR_SUMMARIES


_CODE = re.compile("[a-z][a-z0-9_]{0,63}")


class AdapterError(Exception):
    """A failed call. ``code`` is a stable snake_case code, and ``status`` an HTTP status.

    ``message`` may hold upstream text: the runner replaces it before anyone else sees the error.
    A ``code`` could be such text too, so the runner turns every code without an entry in
    ``ERROR_SUMMARIES`` into ``invalid_code``.
    """

    default_code: ClassVar[str] = "adapter_error"
    retryable: bool = False

    def __init__(
        self, code: str | None = None, message: str = "", *, status: int | None = None
    ) -> None:
        code = self.default_code if code is None else code
        self.code = code if _CODE.fullmatch(code) else "invalid_code"
        self.status = status
        super().__init__(message or self.code)


class AuthError(AdapterError):
    """The credentials were rejected."""

    default_code = "auth_rejected"


class SessionExpired(AdapterError):
    """There is no valid session (any more), whether the vendor said so or the connection broke.

    It is the only way to tell the runner that the next ``ensure_login`` must log in.
    """

    default_code = "session_expired"
    retryable = True


class TransientError(AdapterError):
    """A timeout, a 5xx answer or a broken connection."""

    default_code = "transient_error"
    retryable = True


class RateLimited(AdapterError):
    """The vendor asked for fewer calls, perhaps with the time to wait."""

    default_code = "rate_limited"
    retryable = True

    def __init__(
        self, message: str = "", *, status: int | None = None, retry_after_s: float | None = None
    ) -> None:
        # One fixed code: "retry now" recognizes the vendor's own wait by it, even after a restart.
        super().__init__(None, message, status=status)
        self.retry_after_s = retry_after_s


class ProtocolError(AdapterError):
    """The shape of the response changed. No partial data may be used."""

    default_code = "response_changed"


class Unsupported(AdapterError):
    """The device or its firmware lacks the capability. This is not a failure of the vendor."""

    default_code = "unsupported"


class SecretMissing(AdapterError):
    """The secret store has no value for a secret that the call needs."""

    default_code = "secret_missing"

    def __init__(self, field: str) -> None:
        super().__init__()
        self.field = field


class CallRefused(AdapterError):
    """The runner did not make the call, or stopped it. Jobs record ``skipped_backoff``.

    Only the runner raises this and its subclasses. They never count as failures.
    """

    default_code = "call_refused"


class BudgetExceeded(CallRefused):
    default_code = "budget_exceeded"

    def __init__(self, budget: Literal["login", "request"], limit: int) -> None:
        super().__init__()
        self.budget = budget
        self.limit = limit


class CircuitOpen(CallRefused):
    """The breaker is open or locked, or its one trial call is still running."""

    default_code = "circuit_open"


class BackoffActive(CallRefused):
    default_code = "backoff_active"

    def __init__(self, next_attempt_at: int) -> None:
        super().__init__()
        self.next_attempt_at = next_attempt_at


class AdapterSettings(Protocol):
    """The common adapter keys (spec 9.2)."""

    @property
    def enabled(self) -> bool: ...
    @property
    def login_budget_per_hour(self) -> int: ...
    @property
    def request_budget_per_hour(self) -> int: ...
    @property
    def max_failed_logins(self) -> int: ...
    @property
    def timeout_s(self) -> float: ...
    @property
    def breaker_failure_threshold(self) -> int: ...
    @property
    def breaker_open_s(self) -> int: ...
    @property
    def backoff_base_s(self) -> int: ...
    @property
    def backoff_max_s(self) -> int: ...


class AdapterContext[S: AdapterSettings]:
    """What the runner gives to an adapter."""

    def __init__(
        self,
        *,
        settings: Callable[[], S],
        http: httpx.AsyncClient,
        secret: Callable[[str], Awaitable[str]],
        ensure_login: Callable[[], Awaitable[None]],
        count_request: Callable[[], None],
    ) -> None:
        self._settings = settings
        self._secret = secret
        self._ensure_login = ensure_login
        self._count_request = count_request
        self.http = http
        """The HTTP client. Every request it sends counts against the request budget."""

    @property
    def settings(self) -> S:
        """The settings section of the adapter, which can change while the service runs."""
        return self._settings()

    async def secret(self, field: str) -> str:
        """Read ``<integration>/<field>`` and register it for redaction.

        Raises ``SecretMissing``. An adapter that can do without the secret catches that.
        """
        return await self._secret(field)

    async def ensure_login(self) -> None:
        """Log in unless there is a session. An adapter never calls its own ``login``.

        Calls share one session. It lasts until a call raises ``SessionExpired``.
        """
        await self._ensure_login()

    def count_request(self) -> None:
        """Count one outbound request that does not use ``http``, such as an SSH exec.

        Call it before sending. Raises ``BudgetExceeded``, and then nothing may be sent.
        """
        self._count_request()


class Adapter(Protocol):
    name: ClassVar[str]

    async def start(self, ctx: AdapterContext[Any]) -> None:
        """Keep the context. Makes no outbound call."""
        ...

    async def stop(self) -> None:
        """Close the session without a logout call."""
        ...

    async def login(self) -> None:
        """Log in once, without a retry.

        The runner replaces this method on the object by one that works only inside a login of the
        runner, once per attempt in the ledger. Any other call raises ``CallRefused``.
        """
        ...

    async def probe(self) -> None:
        """Make the cheapest authenticated read."""
        ...

    async def capabilities(self) -> list[Capability]: ...
