"""The FastAPI app and its two listeners (spec 3.1, 6.1 and 6.4)."""

import asyncio
import contextlib
import errno
import logging
import os
import pkgutil
import socket
import stat
import time
from collections.abc import Awaitable, Callable, Iterator
from functools import partial
from importlib import import_module
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

import uvicorn
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import Response
from fastapi.routing import iter_route_contexts
from starlette.datastructures import MutableHeaders
from starlette.exceptions import HTTPException
from starlette.types import ASGIApp, Message, Receive, Scope, Send
from uvicorn.protocols.http.h11_impl import H11Protocol

from homesentinel.api import v1
from homesentinel.api.auth import ANONYMOUS, AuthMiddleware
from homesentinel.api.errors import error_response
from homesentinel.api.static import mount_ui
from homesentinel.config.schema import ServerSettings, Settings
from homesentinel.ids import IdPrefix, new_id
from homesentinel.runtime.logging import correlate
from homesentinel.runtime.peer import LOOPBACK, Connection, ListenerKind, PeerSocket, identify
from homesentinel.secrets.redact import Redactor
from homesentinel.version import __version__

if TYPE_CHECKING:
    from homesentinel.runtime.lifecycle import Context

# Longer than the 90 s that the reverse proxy of Tailscale keeps an idle connection, so that the
# server never closes one which the proxy is about to use. Each new one is verified again.
_KEEP_ALIVE_S = 100
_GRACE_S = 0.4  # for the requests in progress at shutdown; the lifecycle allows 1 s for all

_log = logging.getLogger(__name__)


# The app.


class RequestMiddleware:
    """The outermost layer: request id, common headers, error envelope and access log."""

    def __init__(
        self, app: ASGIApp, *, redactor: Redactor, routes: Callable[[], dict[int, str]]
    ) -> None:
        self._app = app
        self._redactor = redactor
        self._routes = routes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "lifespan":
            await self._app(scope, receive, send)
            return
        if scope["type"] != "http":  # there are no WebSocket endpoints
            await send({"type": "websocket.close", "code": 1008})
            return
        request_id = new_id(IdPrefix.REQUEST)
        state = scope.setdefault("state", {})
        state["request_id"] = request_id
        began, status = time.monotonic(), 0

        async def send_marked(message: Message) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
                headers = MutableHeaders(scope=message)
                headers["X-Request-Id"] = request_id
                headers.setdefault("Cache-Control", "no-store")
            await send(message)

        with correlate(request_id):
            try:
                await self._app(scope, receive, send_marked)
            except Exception as error:
                if status:  # too late for another answer; the server closes the connection
                    raise
                response = error_response(error, request_id, self._redactor)
                await response(scope, receive, send_marked)
            finally:
                _log.info(
                    "request method=%s route=%s status=%d",
                    scope["method"],
                    # Never the raw path, which can hold anything.
                    self._routes().get(id(scope.get("route")), "-"),
                    status,
                    extra={
                        "request_id": request_id,
                        "principal": state.get("principal", ANONYMOUS).actor_id,
                        "duration_ms": round((time.monotonic() - began) * 1000),
                    },
                )


def _include_routers(app: FastAPI) -> None:
    for module in pkgutil.iter_modules(v1.__path__):
        router = getattr(import_module(f"{v1.__name__}.{module.name}"), "router", None)
        if router is not None:
            app.include_router(router, prefix=v1.PREFIX)


def create_app(context: "Context") -> FastAPI:
    """Build the app. It starts nothing, so the OpenAPI generator can use it too."""
    app = FastAPI(
        title="HomeSentinel",
        version=__version__,
        openapi_url=f"{v1.PREFIX}/openapi.json",
        docs_url=None,
        redoc_url=None,
        redirect_slashes=False,
    )
    app.state.context = context

    async def on_error(request: Request, error: Exception) -> Response:
        return error_response(error, request.state.request_id, context.redactor)

    app.add_exception_handler(HTTPException, on_error)
    app.add_exception_handler(RequestValidationError, on_error)
    _include_routers(app)
    mount_ui(app)
    templates: dict[int, str] = {}

    def routes() -> dict[int, str]:
        if not templates:
            for found in iter_route_contexts(app.routes):
                templates[id(found.original_route)] = found.path or "-"
        return templates

    # The one added last runs first.
    app.add_middleware(
        AuthMiddleware,
        settings=lambda: _settings(context),
        tokens=context.tokens,
        clock=context.clock,
        audit=context.audit_auth,
    )
    app.add_middleware(RequestMiddleware, redactor=context.redactor, routes=routes)
    return app


def _settings(context: "Context") -> Settings:
    if context.loaded is None:
        raise RuntimeError("the settings are not loaded")
    return context.loaded.settings


# The listeners.

type _Identify = Callable[[PeerSocket], Awaitable[Connection]]


class _Config(uvicorn.Config):
    def __init__(self, app: ASGIApp, identify_peer: _Identify) -> None:
        super().__init__(
            app,
            http=_PeerProtocol,
            ws="none",
            lifespan="off",
            log_config=None,  # the log file is the only output (spec 8.9)
            access_log=False,
            proxy_headers=False,  # nothing that a client sends may change its address
            server_header=False,
            timeout_keep_alive=_KEEP_ALIVE_S,
            timeout_graceful_shutdown=cast(int, _GRACE_S),  # goes to asyncio.timeout
        )
        self.identify_peer = identify_peer


class _PeerProtocol(H11Protocol):
    """Reads nothing from a connection until its peer is identified."""

    _identifying: asyncio.Task[None] | None = None

    def connection_made(self, transport: asyncio.Transport) -> None:  # type: ignore[override]
        super().connection_made(transport)
        transport.pause_reading()
        self._identifying = self.loop.create_task(self._identify())

    async def _identify(self) -> None:
        sock: PeerSocket = self.transport.get_extra_info("socket")
        connection = await cast(_Config, self.config).identify_peer(sock)
        # Each request gets a copy of this as `scope["state"]`.
        self.app_state = {**self.app_state, "connection": connection}
        self.transport.resume_reading()

    def connection_lost(self, exc: Exception | None) -> None:
        if self._identifying is not None:
            self._identifying.cancel()
        super().connection_lost(exc)


class _Server(uvicorn.Server):
    @contextlib.contextmanager
    def capture_signals(self) -> Iterator[None]:
        yield  # the lifecycle handles the signals


def _bind(family: int, address: Any, name: str) -> socket.socket:
    sock = socket.socket(family, socket.SOCK_STREAM)
    try:
        if family != socket.AF_UNIX:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind(address)
        sock.setblocking(False)
    except OSError as error:
        sock.close()
        # A path that is too long has no error number.
        code = error.errno or errno.ENAMETOOLONG
        raise OSError(code, f"{name}: {os.strerror(code)}") from error
    return sock


def _bind_tcp(host: str, port: int) -> socket.socket:
    host = LOOPBACK if host == "localhost" else host
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    return _bind(family, (host, port), f"port {port}")


def _bind_unix(path: Path) -> tuple[socket.socket, int]:
    """Bind the proxy socket with mode 0600, replacing the one of a process that ended.

    Returns the socket and the inode of its file.
    """
    with contextlib.suppress(FileNotFoundError):
        if not stat.S_ISSOCK(path.lstat().st_mode):
            raise FileExistsError(errno.EEXIST, "the path of the proxy socket is another file")
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as probe:
            probe.settimeout(1)
            try:
                probe.connect(str(path))
            except ConnectionRefusedError:
                path.unlink()
            else:
                raise OSError(errno.EADDRINUSE, "the proxy socket is in use")
    sock = _bind(socket.AF_UNIX, str(path), "the proxy socket")
    path.chmod(0o600)  # nobody can connect yet: it does not listen
    return sock, path.lstat().st_ino


class Listeners:
    """The two running servers."""

    def __init__(self) -> None:
        self._servers: list[_Server] = []
        self._tasks: list[asyncio.Task[None]] = []
        self._path: Path | None = None
        self._inode = 0

    async def start(self, app: ASGIApp, context: "Context", server: ServerSettings) -> None:
        """Bind both sockets, then serve. Raises ``OSError`` when one cannot be bound."""
        sockets = [(ListenerKind.LOCAL, _bind_tcp(server.host, server.port))]
        try:
            if server.proxy_listener == "unix":
                path = Path(server.proxy_socket)
                sock, self._inode = _bind_unix(path)
                self._path = path
                sockets.append((ListenerKind.PROXY, sock))
            else:
                sockets.append((ListenerKind.PROXY, _bind_tcp(LOOPBACK, server.proxy_port)))
        except BaseException:
            sockets[0][1].close()
            raise
        for kind, sock in sockets:
            running = _Server(_Config(app, partial(_identify_for, context, kind)))
            self._servers.append(running)
            self._tasks.append(asyncio.create_task(running.serve([sock]), name=f"{kind} listener"))
        while not all(running.started for running in self._servers):
            for task in self._tasks:
                if task.done():
                    await self.close()
                    raise OSError(errno.EIO, "a listener ended") from task.exception()
            await asyncio.sleep(0.005)
        _log.info("listeners_started port=%d proxy=%s", server.port, server.proxy_listener)

    async def close(self) -> None:
        """Stop accepting, let requests end briefly, then cut every connection."""
        self._remove_socket()  # first, because the caller may cancel the wait
        for running in self._servers:
            running.should_exit = True
        await asyncio.gather(*self._tasks, return_exceptions=True)
        for running in self._servers:
            for connection in list(running.server_state.connections):
                connection.transport.abort()

    def _remove_socket(self) -> None:
        if self._path is not None:
            with contextlib.suppress(FileNotFoundError):
                if self._path.lstat().st_ino == self._inode:
                    self._path.unlink()


async def _identify_for(context: "Context", kind: ListenerKind, sock: PeerSocket) -> Connection:
    return await identify(kind, sock, _settings(context).auth, allowed_pid=context.fake_peer_pid)


async def start_listeners(context: "Context") -> Listeners:
    """Startup step 11."""
    listeners = Listeners()
    await listeners.start(create_app(context), context, _settings(context).server)
    return listeners
