"""Runs the real service, in this process, for the tests of the API and its listeners."""

import os
import secrets
import socket
import subprocess
import sys
import tempfile
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
import pytest

from homesentinel.api.auth import AuthFailure
from homesentinel.runtime.lifecycle import Context, Hooks, Lifecycle, Options
from homesentinel.runtime.notify import RecordingNotifier
from homesentinel.secrets.memory import MemorySecretStore
from homesentinel.secrets.redact import Redactor
from homesentinel.timeutil import ManualClock

NOW = 1_792_332_180_000
OWNER = "owner@example.invalid"
HOSTNAME = "mac.example-tailnet.ts.net"
ORIGIN = f"https://{HOSTNAME}"
IDENTITY = {"Tailscale-User-Login": OWNER}
SITE = '[site]\nsubnet = "10.77.0.0/24"\n[router]\nhost = "10.77.0.1"\n'
AUTH = f'[auth]\noverlay_allowed_logins = ["{OWNER}"]\noverlay_hostname = "{HOSTNAME}"\n'


def _unix_sockets_forbidden() -> bool:
    """Tell whether this process may not bind a Unix socket, as in the sandbox of an agent."""
    with tempfile.TemporaryDirectory(prefix="hs") as folder, socket.socket(socket.AF_UNIX) as sock:
        try:
            sock.bind(f"{folder}/s")
        except PermissionError:
            return True
    return False


def _lsof_sees_us(whole_system: bool) -> bool:
    """Tell whether ``lsof`` shows a TCP connection of this very process.

    A sandbox can hide the sockets of every process, and then no code can find who owns one. This
    asks the system tool itself, so an error in ``runtime/peer.py`` does not turn into a skip.
    """
    if sys.platform != "darwin":
        return True
    with (
        socket.create_server(("127.0.0.1", 0)) as server,
        socket.create_connection(server.getsockname()) as client,
    ):
        place = f"-iTCP@127.0.0.1:{client.getsockname()[1]}"
        only = [] if whole_system else ["-a", "-p", str(os.getpid())]
        done = subprocess.run(
            ["/usr/sbin/lsof", "-nP", *only, place, "-Fp"],
            capture_output=True,
            text=True,
            timeout=30,
        )
    return f"p{os.getpid()}" in done.stdout.splitlines()


# The CI jobs on GitHub must always run these tests, so there a refusal is a failure.
_MAY_SKIP = not os.environ.get("GITHUB_ACTIONS")
_NO_UNIX = _unix_sockets_forbidden()
needs_unix_sockets = pytest.mark.skipif(
    _MAY_SKIP and _NO_UNIX, reason="the sandbox of this process forbids Unix sockets"
)
needs_tcp_owners = pytest.mark.skipif(
    _MAY_SKIP and not _lsof_sees_us(True), reason="the system hides who owns a TCP connection"
)
needs_socket_list = pytest.mark.skipif(
    _MAY_SKIP and not _lsof_sees_us(False), reason="the system hides the sockets of a process"
)
KINDS = [pytest.param("unix", marks=needs_unix_sockets), "tcp"]
# For the tests in which the peer must be found, not only refused.
PEER_KINDS = [KINDS[0], pytest.param("tcp", marks=needs_tcp_owners)]
DEFAULT_KIND = "tcp" if _NO_UNIX else "unix"  # as in the settings, where that is possible


def free_ports(count: int) -> list[int]:
    sockets = [socket.socket() for _ in range(count)]
    try:
        for sock in sockets:
            sock.bind(("127.0.0.1", 0))
        return [sock.getsockname()[1] for sock in sockets]
    finally:
        for sock in sockets:
            sock.close()


def listener_environ(kind: str = "tcp", socket_path: Path | None = None) -> dict[str, str]:
    """Settings that keep a test away from the default ports and from a long socket path."""
    port, proxy_port = free_ports(2)
    environ = {
        "HS__SERVER__PORT": str(port),
        "HS__SERVER__PROXY_PORT": str(proxy_port),
        "HS__SERVER__PROXY_LISTENER": f'"{kind}"',
    }
    if socket_path is not None:
        environ["HS__SERVER__PROXY_SOCKET"] = f'"{socket_path}"'
    return environ


class Service:
    """A home folder and the service that runs on it."""

    def __init__(self, root: Path, kind: str, socket_path: Path) -> None:
        self.home = root / "hs"
        self.home.mkdir(mode=0o700, exist_ok=True)
        self.kind = kind
        self.socket_path = socket_path
        self.clock = ManualClock(NOW)
        self.cli_token = f"hs_cli_{secrets.token_urlsafe(32)}"
        self.mcp_token = f"hs_mcp_{secrets.token_urlsafe(32)}"
        self.store = MemorySecretStore(
            {"platform/cli_token": self.cli_token, "platform/mcp_token": self.mcp_token}
        )
        self.audited: list[AuthFailure] = []
        self.redactor = Redactor()
        self.environ = {
            "HOME": str(root),
            "HS_HOME": str(self.home),
            "HS_FAKE_PEER_PID": str(os.getpid()),
            **listener_environ(kind, socket_path),
        }
        self.settings(AUTH)
        self.lifecycle: Lifecycle | None = None

    def settings(self, text: str) -> None:
        path = self.home / "settings.toml"
        path.write_text(SITE + text)
        path.chmod(0o600)

    @property
    def port(self) -> int:
        return int(self.environ["HS__SERVER__PORT"])

    @property
    def proxy_port(self) -> int:
        return int(self.environ["HS__SERVER__PROXY_PORT"])

    @property
    def context(self) -> Context:
        assert self.lifecycle is not None
        return self.lifecycle.context

    async def start(self, **options: Any) -> None:
        async def audit(context: Context, failure: AuthFailure) -> None:
            assert context.writer is not None
            self.audited.append(failure)

        values: dict[str, Any] = {
            "environ": self.environ,
            "adapters": "fake",
            "clock": self.clock,
            "notifier": RecordingNotifier(),
            "secret_store": self.store,
            "hooks": Hooks(audit_auth=audit),
        }
        self.lifecycle = Lifecycle(Options(**(values | options)), self.redactor)
        assert await self.lifecycle.startup()

    async def stop(self) -> None:
        if self.lifecycle is not None:
            lifecycle, self.lifecycle = self.lifecycle, None
            await lifecycle.shutdown("SIGTERM")
            assert lifecycle.clean

    def local(self, token: str | None = None) -> httpx.AsyncClient:
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        return httpx.AsyncClient(
            base_url=f"http://127.0.0.1:{self.port}", headers=headers, trust_env=False
        )

    def proxy(self, headers: Mapping[str, str] | None = None) -> httpx.AsyncClient:
        """A client that connects as ``tailscale serve`` does."""
        uds = str(self.socket_path) if self.kind == "unix" else None
        return httpx.AsyncClient(
            base_url=f"http://127.0.0.1:{self.proxy_port}",
            headers={"Host": HOSTNAME, **(headers or {})},
            transport=httpx.AsyncHTTPTransport(uds=uds),
        )


@asynccontextmanager
async def service_folder(root: Path, kind: str = DEFAULT_KIND) -> AsyncIterator[Service]:
    """Prepare a service, which the test starts, and stop it at the end."""
    # The folders of pytest can be longer than a socket path may be.
    with tempfile.TemporaryDirectory(prefix="hs") as short:
        service = Service(root, kind, Path(short) / "p.sock")
        try:
            yield service
        finally:
            await service.stop()


@asynccontextmanager
async def running_service(root: Path, kind: str = DEFAULT_KIND) -> AsyncIterator[Service]:
    async with service_folder(root, kind) as service:
        await service.start()
        yield service


def code(response: httpx.Response) -> tuple[int, str]:
    """Return the status and the error code, after checking the shape of the envelope."""
    body = response.json()
    assert set(body) == {"error"}
    assert set(body["error"]) == {"code", "message", "details", "request_id"}
    assert body["error"]["request_id"] == response.headers["X-Request-Id"]
    return response.status_code, body["error"]["code"]
