"""Authentication, and the checks before routing (spec 6.4, 8.2 and 8.3, ADR 0007).

The middleware decides before a route is looked up, so a path that does not exist is protected
too. Identity on the proxy listener comes only from a verified Tailscale daemon; on the local
listener only from a bearer token.
"""

import hashlib
import hmac
import logging
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from enum import StrEnum
from threading import Lock

from starlette.types import ASGIApp, Receive, Scope, Send

from homesentinel.api.errors import ApiError
from homesentinel.api.v1 import PREFIX
from homesentinel.config.schema import Settings
from homesentinel.domain.audit import ActorKind, Category, NewEntry, Outcome
from homesentinel.runtime.peer import Connection, ListenerKind, PeerProblem
from homesentinel.secrets.store import SecretMissingError, SecretStore, SecretStoreError
from homesentinel.timeutil import Clock

HEALTHZ = f"{PREFIX}/healthz"
CLI_EVENTS = f"{PREFIX}/audit/cli-events"  # for `owner_cli` only (spec 6.5)
WINDOW_MS = 60_000

_IDENTITY = b"tailscale-user-login"
_IDENTITY_PREFIX = b"tailscale-user-"
_READS = ("GET", "HEAD")
_BEARER = re.compile(rb"bearer +([^\s]+)", re.IGNORECASE)

# What `agent_mcp` may do apart from reads, and the reads that are for the owner only (spec 6.5).
_AGENT_WRITES = re.compile(
    rf"{PREFIX}/(?:actions/requests|actions/[^/]+/cancel|devices/[^/]+/suggestions)"
)
_OWNER_READS = re.compile(rf"{PREFIX}/(?:secrets|export|backups)(?:/.*)?", re.DOTALL)

_log = logging.getLogger(__name__)


class PrincipalKind(StrEnum):
    OWNER_UI = "owner_ui"
    OWNER_CLI = "owner_cli"
    AGENT_MCP = "agent_mcp"
    ANONYMOUS = "anonymous"


@dataclass(frozen=True)
class Principal:
    """Who sends a request. Handlers find it in ``request.state.principal``."""

    kind: PrincipalKind
    actor_id: str  # as in the audit log: `ui:<login>`, `cli:<token id>` or `mcp:<token id>`


ANONYMOUS = Principal(PrincipalKind.ANONYMOUS, "anonymous")


class Tokens:
    """The two API tokens. A token that cannot be read authenticates nobody."""

    def __init__(self) -> None:
        self._known: tuple[tuple[bytes, Principal], ...] = ()
        self._loading = Lock()  # so that of two reloads the later read wins

    def load(self, store: SecretStore) -> None:
        """Read both tokens and replace the old ones. Blocks while the store works."""
        with self._loading:
            read = (
                self._read(store, "mcp", PrincipalKind.AGENT_MCP),
                self._read(store, "cli", PrincipalKind.OWNER_CLI),
            )
            self._known = tuple(token for token in read if token is not None)

    def _read(
        self, store: SecretStore, scope: str, kind: PrincipalKind
    ) -> tuple[bytes, Principal] | None:
        name = f"platform/{scope}_token"
        try:
            value = store.get(name).encode()
        except SecretMissingError:
            _log.warning("api_token_missing name=%s", name)
            return None
        except SecretStoreError as error:
            _log.error("api_token_unreadable name=%s", name, exc_info=error)
            return None
        token_id = hashlib.sha256(value).hexdigest()[:8]
        return value, Principal(kind, f"{scope}:{token_id}")

    def principal(self, token: bytes) -> Principal | None:
        # Every comparison runs, so the time does not tell which token was close.
        found = [who for value, who in self._known if hmac.compare_digest(value, token)]
        return found[0] if found else None


@dataclass(frozen=True)
class AuthFailure:
    """A refused request, for the audit log (category ``auth``). It holds no credential."""

    at: int
    listener: ListenerKind
    reason: str
    code: str  # of the error envelope
    peer_pid: int | None
    actor_id: str | None  # when the request was refused although its sender is known


type AuditFailure = Callable[[AuthFailure], Awaitable[None]]

_ACTOR_KINDS = {
    "ui": ActorKind.OWNER_UI,
    "cli": ActorKind.OWNER_CLI,
    "mcp": ActorKind.AGENT_MCP,
}


def failure_entry(failure: AuthFailure) -> NewEntry:
    """Return the audit entry of a refused request.

    A sender who is not known is recorded as ``system``, the service that refused it.
    """
    actor_id = failure.actor_id or "system"
    return NewEntry(
        at=failure.at,
        actor_kind=_ACTOR_KINDS.get(actor_id.partition(":")[0], ActorKind.SYSTEM),
        actor_id=actor_id[:200],
        category=Category.AUTH,
        action="auth.failed",
        outcome=Outcome.DENIED,
        detail={
            "listener": str(failure.listener),
            "reason": failure.reason,
            "code": failure.code,
            "peer_pid": failure.peer_pid,
        },
    )


class _Refused(Exception):
    def __init__(
        self,
        reason: str,
        code: str,
        message: str,
        *,
        counts: bool = False,
        actor_id: str | None = None,
    ) -> None:
        super().__init__(reason)
        self.reason = reason
        self.actor_id = actor_id
        self.counts = counts  # as an authentication failure, for the rate limit
        self.error = ApiError(code, message)


type _Source = tuple[ListenerKind, int | None, bytes | None]


class FailureLimit:
    """Counts the authentication failures of each source in the last minute."""

    def __init__(self) -> None:
        self._failures: dict[_Source, list[int]] = {}

    def reached(self, source: _Source, now: int, limit: int) -> bool:
        self._forget(now)
        return len(self._failures.get(source, ())) >= limit

    def add(self, source: _Source, now: int) -> None:
        self._failures.setdefault(source, []).append(now)

    def _forget(self, now: int) -> None:
        # A time after now is left from before the clock was set back.
        kept = {
            source: [at for at in times if now - WINDOW_MS < at <= now]
            for source, times in self._failures.items()
        }
        self._failures = {source: times for source, times in kept.items() if times}


class _Headers:
    def __init__(self, scope: Scope) -> None:
        self._items: list[tuple[bytes, bytes]] = scope["headers"]

    def all(self, name: bytes) -> list[bytes]:
        return [value.strip() for key, value in self._items if key == name]

    def one(self, name: bytes) -> bytes | None:
        """Return the value, or None when the header is absent, empty or repeated."""
        values = self.all(name)
        return values[0] or None if len(values) == 1 else None

    def has_identity(self) -> bool:
        return any(key.startswith(_IDENTITY_PREFIX) for key, _ in self._items)


class AuthMiddleware:
    """Refuses a request by raising ``ApiError``, or stores its principal and passes it on."""

    def __init__(
        self,
        app: ASGIApp,
        *,
        settings: Callable[[], Settings],
        tokens: Tokens,
        clock: Clock,
        audit: AuditFailure,
    ) -> None:
        self._app = app
        self._settings = settings
        self._tokens = tokens
        self._clock = clock
        self._audit = audit
        self._limit = FailureLimit()
        # When entries were last allowed: by reason, and one by one on the local listener.
        self._audited: dict[tuple[ListenerKind, str], int] = {}
        self._local_audited: list[int] = []

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        state = scope["state"]
        # Without the entry of the listener nothing is known, so nothing is trusted.
        connection: Connection = state.get("connection") or Connection(ListenerKind.PROXY)
        state["principal"] = ANONYMOUS
        try:
            self._check(scope, connection)
        except _Refused as refused:
            await self._report(refused, connection, state["principal"])
            raise refused.error from None
        await self._app(scope, receive, send)

    def _check(self, scope: Scope, connection: Connection) -> None:
        headers, settings = _Headers(scope), self._settings()
        local = connection.listener is ListenerKind.LOCAL
        if local and headers.has_identity():
            _log.warning("auth.header_spoof peer_pid=%s", connection.pid)
        self._check_host(headers, settings, local)
        if local and scope["method"] == "GET" and scope["path"] == HEALTHZ:
            return

        # A verified peer is the one daemon that carries every overlay user, so there each login
        # has its own count: a refused user cannot lock the owner out.
        login = headers.one(_IDENTITY) if connection.verified else None
        source, now = (connection.listener, connection.pid, login), self._clock.now_ms()
        if self._limit.reached(source, now, settings.auth.failure_rate_per_min):
            raise _Refused(
                "rate_limited",
                "rate_limited",
                "Too many failed attempts; wait",
                actor_id=_ui_actor(login),
            )
        try:
            if local:
                principal = self._by_token(headers)
            else:
                principal = self._by_identity(headers, connection, login, settings)
        except _Refused as refused:
            if refused.counts:
                self._limit.add(source, now)
            raise
        scope["state"]["principal"] = principal

        if scope["method"] == "OPTIONS":
            raise _Refused("preflight", "forbidden", "Cross-origin requests are not allowed")
        if not local:
            _check_browser(scope["method"], headers, settings)
        if (
            principal.kind is PrincipalKind.OWNER_UI
            and scope["method"] == "POST"
            and scope["path"] == CLI_EVENTS
        ):
            raise _Refused("cli_only", "forbidden", "Only the CLI of the owner may do that")
        if principal.kind is PrincipalKind.AGENT_MCP and not _agent_may(scope):
            raise _Refused("scope_denied", "scope_denied", "This token may not do that")

    def _check_host(self, headers: _Headers, settings: Settings, local: bool) -> None:
        port = settings.server.port if local else settings.server.proxy_port
        allowed = {f"127.0.0.1:{port}", f"localhost:{port}"}
        if local:
            host = settings.server.host  # which can be another loopback address
            allowed.add(f"[{host}]:{port}" if ":" in host else f"{host}:{port}")
        elif settings.auth.overlay_hostname:
            allowed.add(settings.auth.overlay_hostname.lower())
        given = headers.one(b"host")
        if given is None or given.decode("latin-1").lower() not in allowed:
            raise _Refused("host_rejected", "forbidden", "This host name is not served")

    def _by_token(self, headers: _Headers) -> Principal:
        if not headers.all(b"authorization"):
            raise _Refused("no_token", "unauthenticated", "A token is required", counts=True)
        match = _BEARER.fullmatch(headers.one(b"authorization") or b"")
        principal = self._tokens.principal(match[1]) if match else None
        if principal is None:
            raise _Refused("bad_token", "unauthenticated", "The token is not valid", counts=True)
        return principal

    def _by_identity(
        self, headers: _Headers, connection: Connection, login: bytes | None, settings: Settings
    ) -> Principal:
        def refused(reason: str) -> _Refused:
            return _Refused(
                reason,
                "unauthenticated",
                "No accepted identity",
                counts=True,
                actor_id=_ui_actor(login),
            )

        if not connection.verified:
            raise refused(connection.problem or PeerProblem.UNKNOWN)
        if headers.all(b"authorization"):
            raise refused("token_on_proxy")
        if login is None:
            raise refused("no_identity")
        name = login.decode("latin-1")
        if name not in settings.auth.overlay_allowed_logins:
            raise _Refused(
                "login_not_allowed",
                "forbidden",
                "This login has no access",
                counts=True,
                actor_id=_ui_actor(login),
            )
        return Principal(PrincipalKind.OWNER_UI, f"ui:{name}")

    def _may_audit(self, refused: _Refused, listener: ListenerKind, now: int) -> bool:
        """Allow one entry a minute for each listener and reason.

        On the local listener the first counted failures of a minute are allowed one by one, as
        many as one source may have. Nothing here depends on the process: each new one has a
        failure limit of its own.
        """

        def recent(at: int) -> bool:
            return now - WINDOW_MS < at <= now

        if listener is ListenerKind.LOCAL and refused.counts:
            self._local_audited = [at for at in self._local_audited if recent(at)]
            if len(self._local_audited) < self._settings().auth.failure_rate_per_min:
                self._local_audited.append(now)
                return True
        key = (listener, refused.reason)
        if key in self._audited and recent(self._audited[key]):
            return False
        self._audited[key] = now
        return True

    async def _report(
        self, refused: _Refused, connection: Connection, principal: Principal
    ) -> None:
        """Audit a refusal, at a rate that cannot fill the audit log, which is never pruned."""
        now, listener = self._clock.now_ms(), connection.listener
        if not self._may_audit(refused, listener, now):
            return
        failure = AuthFailure(
            at=now,
            listener=listener,
            reason=refused.reason,
            code=refused.error.code,
            peer_pid=connection.pid,
            actor_id=refused.actor_id or (None if principal is ANONYMOUS else principal.actor_id),
        )
        _log.warning(
            "auth_failed listener=%s reason=%s peer_pid=%s",
            listener,
            refused.reason,
            connection.pid,
            extra={"code": failure.code},
        )
        try:
            await self._audit(failure)
        except Exception as error:  # the request is refused all the same
            _log.error("auth_failure_not_audited", exc_info=error)


def _ui_actor(login: bytes | None) -> str | None:
    """Return the actor id of a login, which is given only for a verified connection."""
    return None if login is None else f"ui:{login.decode('latin-1')}"


def _check_browser(method: str, headers: _Headers, settings: Settings) -> None:
    """The defenses against other sites in the browser of the owner (spec 8.3)."""
    if any(value.lower() == b"cross-site" for value in headers.all(b"sec-fetch-site")):
        raise _Refused("cross_site", "origin_rejected", "Requests from other sites are refused")
    if method in _READS:
        return
    allowed = set(settings.auth.extra_allowed_origins)
    if settings.auth.overlay_hostname:
        allowed.add(f"https://{settings.auth.overlay_hostname}")
    origin = headers.one(b"origin")
    if origin is None or origin.decode("latin-1") not in allowed:
        raise _Refused("origin_rejected", "origin_rejected", "The Origin is not allowed")
    if headers.one(b"x-hs-csrf") != b"1":
        raise _Refused("csrf_required", "csrf_required", "The header X-HS-CSRF is required")
    has_body = headers.all(b"transfer-encoding") or headers.all(b"content-length") not in (
        [],
        [b"0"],
    )
    media_type = (headers.one(b"content-type") or b"").partition(b";")[0].strip().lower()
    if has_body and media_type != b"application/json":
        raise _Refused("body_not_json", "invalid_request", "The body must be application/json")


def _agent_may(scope: Scope) -> bool:
    method, path = scope["method"], scope["path"]
    if method in _READS:
        return _OWNER_READS.fullmatch(path) is None
    return method == "POST" and _AGENT_WRITES.fullmatch(path) is not None
