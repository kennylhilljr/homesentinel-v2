"""The listening sockets of the service (spec 8.7 and 8.8)."""

import asyncio
import os
import signal
import socket
import stat
import subprocess
import sys
import tempfile
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

from homesentinel.runtime.lifecycle import StartupError
from tests.service import (
    IDENTITY,
    KINDS,
    SITE,
    listener_environ,
    needs_socket_list,
    needs_unix_sockets,
    running_service,
    service_folder,
)


def _lsof(pid: int, *options: str) -> list[str]:
    done = subprocess.run(
        ["lsof", "-nP", "-a", "-p", str(pid), *options, "-Fn"], capture_output=True, text=True
    )
    return [line[1:] for line in done.stdout.splitlines() if line.startswith("n")]


def _proc(pid: int, table: str, state: str) -> list[str]:
    """Return the local addresses in a table of /proc whose socket belongs to the process."""
    inodes = {
        os.readlink(entry) for entry in Path(f"/proc/{pid}/fd").iterdir() if entry.is_symlink()
    }
    found = []
    for line in Path(f"/proc/{pid}/net/{table}").read_text().splitlines()[1:]:
        row = line.split()
        if row[3] != state or f"socket:[{row[9]}]" not in inodes:
            continue
        address, port = row[1].split(":")
        words = [bytes.fromhex(address[at : at + 8])[::-1] for at in range(0, len(address), 8)]
        family = socket.AF_INET if len(words) == 1 else socket.AF_INET6
        found.append(f"{socket.inet_ntop(family, b''.join(words))}:{int(port, 16)}")
    return found


def tcp_listeners(pid: int) -> list[str]:
    if sys.platform == "darwin":
        return sorted(_lsof(pid, "-iTCP", "-sTCP:LISTEN"))
    return sorted(_proc(pid, "tcp", "0A") + _proc(pid, "tcp6", "0A"))


def udp_sockets(pid: int) -> list[str]:
    if sys.platform == "darwin":
        return _lsof(pid, "-iUDP")
    return _proc(pid, "udp", "07") + _proc(pid, "udp6", "07")


@pytest.fixture
def short() -> Iterator[Path]:
    with tempfile.TemporaryDirectory(prefix="hs") as folder:
        yield Path(folder)


@pytest.mark.at("AT-PLAT-01")
@needs_socket_list
@pytest.mark.parametrize("kind", KINDS)
def test_at_plat_01_the_only_listeners(tmp_path: Path, short: Path, kind: str) -> None:
    home = tmp_path / "hs"
    home.mkdir(mode=0o700)
    (home / "settings.toml").write_text(SITE)
    path = short / "p.sock"
    listeners = listener_environ(kind, path)
    environ = {"HOME": str(tmp_path), "HS_HOME": str(home), "PATH": os.environ["PATH"]}
    log = tmp_path / "Library/Logs/HomeSentinel-v2/homesentinel.log"
    process = subprocess.Popen(
        [sys.executable, "-m", "homesentinel", "serve", "--adapters", "fake"],
        env=environ | listeners,
    )
    try:
        deadline = time.monotonic() + 20
        while not (log.exists() and "service_running" in log.read_text()):
            assert process.poll() is None and time.monotonic() < deadline
            time.sleep(0.05)
        expected = [f"127.0.0.1:{listeners['HS__SERVER__PORT']}"]
        if kind == "tcp":
            expected.append(f"127.0.0.1:{listeners['HS__SERVER__PROXY_PORT']}")
        assert tcp_listeners(process.pid) == sorted(expected)
        assert [name for name in udp_sockets(process.pid) if not name.startswith("127.")] == []
        assert path.exists() == (kind == "unix")
        process.send_signal(signal.SIGTERM)
        assert process.wait(timeout=10) == 0
        assert not path.exists()
    finally:
        process.kill()
        process.wait()


@needs_socket_list
def test_the_socket_list_sees_a_wide_listener() -> None:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        sock.listen()
        assert f"127.0.0.1:{sock.getsockname()[1]}" in tcp_listeners(os.getpid())


@needs_unix_sockets
async def test_the_proxy_socket_is_private_and_replaces_a_stale_one(tmp_path: Path) -> None:
    async with service_folder(tmp_path, "unix") as service:
        with socket.socket(socket.AF_UNIX) as stale:  # closed without removing its file
            stale.bind(str(service.socket_path))
        await service.start()
        mode = service.socket_path.stat().st_mode
        assert stat.S_ISSOCK(mode) and stat.S_IMODE(mode) == 0o600
        async with service.proxy(IDENTITY) as client:
            assert (await client.get("/api/v1/status")).status_code == 200


@needs_unix_sockets
async def test_a_socket_in_use_or_another_file_is_left_alone(tmp_path: Path) -> None:
    async with service_folder(tmp_path, "unix") as service:
        with socket.socket(socket.AF_UNIX) as other:
            other.bind(str(service.socket_path))
            other.listen()
            with pytest.raises(StartupError, match="in use") as refused:
                await service.start()
            assert refused.value.exit_code == 70
            assert service.socket_path.exists()
        service.socket_path.unlink()
        service.socket_path.write_text("precious")
        with pytest.raises(StartupError, match="another file"):
            await service.start()
        assert service.socket_path.read_text() == "precious"


async def test_a_port_in_use_stops_with_70_and_frees_the_rest(tmp_path: Path) -> None:
    async with service_folder(tmp_path, "tcp") as service:
        with socket.socket() as other:
            other.bind(("127.0.0.1", service.proxy_port))
            other.listen()
            with pytest.raises(StartupError, match=f"port {service.proxy_port}") as refused:
                await service.start()
            assert refused.value.exit_code == 70
        await service.start()


async def test_a_path_that_is_too_long_is_named(tmp_path: Path) -> None:
    async with service_folder(tmp_path, "unix") as service:
        service.environ["HS__SERVER__PROXY_SOCKET"] = f'"{tmp_path / ("x" * 120)}"'
        with pytest.raises(StartupError, match="the proxy socket: File name too long"):
            await service.start()


async def test_an_open_connection_does_not_hold_up_the_shutdown(tmp_path: Path) -> None:
    async with running_service(tmp_path) as service:
        reader, writer = await asyncio.open_connection("127.0.0.1", service.port)
        writer.write(b"GET /api/v1/healthz HTTP/1.1\r\nHost: ")  # a request that never ends
        await writer.drain()
        began = time.monotonic()
        await service.stop()
        assert time.monotonic() - began < 3
        assert await asyncio.wait_for(reader.read(), 5) == b""
        writer.close()
