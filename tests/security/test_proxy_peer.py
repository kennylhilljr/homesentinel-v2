"""Only the Tailscale daemon may bring an identity (ADR 0007, spec 6.4)."""

import asyncio
import json
import os
import socket
import subprocess
import sys
import tempfile
from collections.abc import Iterator, Sequence
from functools import partial
from pathlib import Path
from typing import Any

import pytest
from uvicorn.server import ServerState

from homesentinel.config.schema import AuthSettings
from homesentinel.runtime import peer
from homesentinel.runtime.app import _Config, _identify_for, _PeerProtocol, create_app
from homesentinel.runtime.lifecycle import FAKE_PEER_PID, Lifecycle, Options, StartupError
from homesentinel.runtime.notify import RecordingNotifier
from homesentinel.runtime.peer import Connection, ListenerKind, PeerProblem
from homesentinel.secrets.redact import Redactor
from tests.service import (
    HOSTNAME,
    IDENTITY,
    KINDS,
    PEER_KINDS,
    Service,
    code,
    running_service,
    service_folder,
)

STATUS = "/api/v1/status"
TEAM = "ABCDE12345"
DAEMON = "/Applications/Example.app/Contents/MacOS/daemon"

# Another process: it sends one request and prints the status and the error code.
CLIENT = """
import http.client, json, socket, sys
family, address, headers = json.loads(sys.argv[1])
sock = socket.socket(getattr(socket, family))
sock.connect(address if isinstance(address, str) else tuple(address))
connection = http.client.HTTPConnection("127.0.0.1")
connection.sock = sock
connection.request("GET", "/api/v1/status", headers=headers)
answer = connection.getresponse()
print(json.dumps([answer.status, json.loads(answer.read()).get("error", {}).get("code")]))
"""


async def ask_from_another_process(service: Service, headers: dict[str, str]) -> list[Any]:
    if service.kind == "unix":
        where: list[Any] = ["AF_UNIX", str(service.socket_path)]
    else:
        where = ["AF_INET", ["127.0.0.1", service.proxy_port]]
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-c",
        CLIENT,
        json.dumps([*where, {"Host": HOSTNAME, **headers}]),
        stdout=asyncio.subprocess.PIPE,
    )
    output, _ = await asyncio.wait_for(process.communicate(), 30)
    found: list[Any] = json.loads(output)
    return found


@pytest.mark.at("AT-PLAT-35")
@pytest.mark.parametrize("kind", PEER_KINDS)
async def test_at_plat_35_another_process_is_unauthenticated(tmp_path: Path, kind: str) -> None:
    async with running_service(tmp_path, kind) as service:
        assert await ask_from_another_process(service, IDENTITY) == [401, "unauthenticated"]
        [failure] = service.audited
        assert failure.reason == PeerProblem.NOT_ALLOWED
        assert failure.peer_pid not in (None, os.getpid())
        async with service.proxy(IDENTITY) as client:  # from the allowed process
            assert (await client.get(STATUS)).status_code == 200


@pytest.mark.at("AT-PLAT-35")
@pytest.mark.parametrize("kind", KINDS)
async def test_at_plat_35_without_settings_nobody_is_trusted(tmp_path: Path, kind: str) -> None:
    async with service_folder(tmp_path, kind) as service:
        del service.environ[FAKE_PEER_PID]
        await service.start()
        async with service.proxy(IDENTITY) as client:
            assert code(await client.get(STATUS)) == (401, "unauthenticated")
        assert [failure.reason for failure in service.audited] == [PeerProblem.NOT_CONFIGURED]


@pytest.mark.parametrize(("allowed", "status"), [(os.getpid(), 200), (1, 401)])
async def test_a_unix_connection_through_the_real_protocol(
    tmp_path: Path, allowed: int, status: int
) -> None:
    """A socket pair needs no file, so this also runs where a sandbox forbids to bind one."""
    async with running_service(tmp_path) as service:
        context = service.context
        context.fake_peer_pid = allowed
        config = _Config(create_app(context), partial(_identify_for, context, ListenerKind.PROXY))
        ours, theirs = socket.socketpair(socket.AF_UNIX)
        await asyncio.get_running_loop().connect_accepted_socket(
            lambda: _PeerProtocol(config, ServerState(), {}), sock=theirs
        )
        reader, writer = await asyncio.open_connection(sock=ours)
        lines = [f"GET {STATUS} HTTP/1.1", f"Host: {HOSTNAME}", "Connection: close"]
        lines += [f"{name}: {value}" for name, value in IDENTITY.items()]
        writer.write("\r\n".join([*lines, "", ""]).encode())
        answer = await asyncio.wait_for(reader.read(), 10)
        assert answer.startswith(f"HTTP/1.1 {status} ".encode())
        writer.close()


async def test_the_peer_is_looked_up_once_and_before_any_header(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    looked: list[int | None] = []
    waiting, release = asyncio.Event(), asyncio.Event()
    identify = peer.identify

    async def slow(*args: Any, **more: Any) -> Connection:
        found = await identify(*args, **more)
        looked.append(found.pid)
        waiting.set()
        await release.wait()
        return found

    monkeypatch.setattr("homesentinel.runtime.app.identify", slow)
    async with running_service(tmp_path) as service, service.proxy(IDENTITY) as client:
        request = asyncio.create_task(client.get(STATUS))
        await waiting.wait()
        await asyncio.sleep(0.05)
        assert not request.done()
        release.set()
        assert (await request).status_code == 200
        assert (await client.get(STATUS)).status_code == 200  # on the same connection
        assert looked == [os.getpid()]


@pytest.mark.parametrize("value", ["", "0", "-1", "one"])
async def test_a_wrong_test_hook_stops_the_start(tmp_path: Path, value: str) -> None:
    async with service_folder(tmp_path) as service:
        service.environ[FAKE_PEER_PID] = value
        with pytest.raises(StartupError) as refused:
            await service.start()
        assert refused.value.exit_code == 78


@pytest.mark.parametrize(("adapters", "used"), [("fake", True), ("real", False)])
def test_the_test_hook_works_only_in_fake_mode(tmp_path: Path, adapters: str, used: bool) -> None:
    service = Service(tmp_path, "unix", tmp_path / "p.sock")
    options = Options(environ=service.environ, adapters=adapters, notifier=RecordingNotifier())
    lifecycle = Lifecycle(options, Redactor())
    found = lifecycle._fake_peer_pid(lifecycle._load({}))
    assert found == (os.getpid() if used else None)


# The check of a real peer. The commands are replaced: the machine that runs the tests need not
# have Tailscale, and LIVE-05 looks at the real daemon.


def configured(**changes: str) -> AuthSettings:
    return AuthSettings(**({"proxy_peer_path": DAEMON, "proxy_peer_team_id": TEAM} | changes))


@pytest.fixture
def daemon(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    facts: dict[str, Any] = {"paths": [DAEMON, DAEMON], "signed": True}
    monkeypatch.setattr(peer, "process_path", lambda pid: facts["paths"].pop(0))
    monkeypatch.setattr(peer, "signed_by_team", lambda pid, team: facts["signed"])
    return facts


def test_the_configured_daemon_is_accepted(daemon: dict[str, Any]) -> None:
    assert peer._problem(7, configured(), None) is None


@pytest.mark.parametrize(
    ("facts", "settings", "pid", "problem"),
    [
        ({}, {"proxy_peer_path": ""}, 7, PeerProblem.NOT_CONFIGURED),
        ({}, {"proxy_peer_team_id": ""}, 7, PeerProblem.NOT_CONFIGURED),
        ({}, {}, None, PeerProblem.UNKNOWN),
        ({"paths": ["/bin/sh"]}, {}, 7, PeerProblem.WRONG_PATH),
        ({"paths": [None]}, {}, 7, PeerProblem.WRONG_PATH),
        ({"signed": False}, {}, 7, PeerProblem.BAD_SIGNATURE),
        ({"paths": [DAEMON, "/bin/sh"]}, {}, 7, PeerProblem.WRONG_PATH),
    ],
)
def test_every_doubt_refuses(
    daemon: dict[str, Any],
    facts: dict[str, Any],
    settings: dict[str, str],
    pid: int | None,
    problem: PeerProblem,
) -> None:
    daemon.update(facts)
    assert peer._problem(pid, configured(**settings), None) is problem


@pytest.mark.parametrize(
    ("verified", "shown", "accepted"),
    [
        (0, f"Identifier=x\nTeamIdentifier={TEAM}\n", True),
        (1, f"TeamIdentifier={TEAM}\n", False),
        (0, "TeamIdentifier=ZZZZZ99999\n", False),
        (0, "TeamIdentifier=not set\n", False),
        (0, f"TeamIdentifier={TEAM}\nTeamIdentifier=ZZZZZ99999\n", False),
        (0, "", False),
    ],
)
def test_the_signature_must_be_valid_and_of_the_team(
    verified: int, shown: str, accepted: bool
) -> None:
    commands: list[Sequence[str]] = []

    def run(command: Sequence[str]) -> subprocess.CompletedProcess[str]:
        commands.append(command)
        code = verified if "--verify" in command else 0
        return subprocess.CompletedProcess(command, code, "", shown)

    assert peer.signed_by_team(7, TEAM, run) is accepted
    assert all(command[-1] == "+7" for command in commands)  # the running code, not a file
    assert f'subject.OU] = "{TEAM}"' in commands[0][2]


async def test_a_failing_check_refuses(monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(*args: Any, **more: Any) -> int:
        raise OSError("gone")

    monkeypatch.setattr(peer, "peer_pid", broken)
    with socket.socket() as sock:
        found = await peer.identify(ListenerKind.PROXY, sock, configured())
    assert not found.verified
    assert found.problem is PeerProblem.CHECK_FAILED


def test_a_local_connection_is_never_verified() -> None:
    assert not Connection(ListenerKind.LOCAL, 7, None).verified


# Finding the process, on the real system.


@pytest.fixture(params=PEER_KINDS)
def accepted(request: pytest.FixtureRequest) -> Iterator[tuple[int, socket.socket]]:
    """A connection from a child process: its id, and the end of the server."""
    connect = (
        "import json, socket, sys\n"
        "family, address = json.loads(sys.argv[1])\n"
        "sock = socket.socket(getattr(socket, family))\n"
        "sock.connect(address if isinstance(address, str) else tuple(address))\n"
        "sys.stdin.read()\n"
    )
    with (
        tempfile.TemporaryDirectory(prefix="hs") as folder,
        socket.socket(socket.AF_UNIX if request.param == "unix" else socket.AF_INET) as server,
    ):
        server.bind(f"{folder}/s" if request.param == "unix" else ("127.0.0.1", 0))
        server.listen()
        server.settimeout(20)
        where = json.dumps([server.family.name, server.getsockname()])
        child = subprocess.Popen([sys.executable, "-c", connect, where], stdin=subprocess.PIPE)
        try:
            sock, _ = server.accept()
            with sock:
                yield child.pid, sock
        finally:
            child.communicate()


def test_the_peer_process_is_found(accepted: tuple[int, socket.socket]) -> None:
    pid, sock = accepted
    assert peer.peer_pid(sock, thorough=False) == pid


@pytest.mark.macos
def test_macos_finds_the_peer_and_its_program(accepted: tuple[int, socket.socket]) -> None:
    pid, sock = accepted
    assert peer.peer_pid(sock, thorough=True) == pid
    path = peer.process_path(pid)
    assert path is not None and Path(path).samefile(Path(sys.executable).resolve())
    assert not peer.signed_by_team(pid, TEAM)
    if sock.family == socket.AF_INET:
        ports = sock.getpeername()[1], sock.getsockname()[1]
        assert peer._lsof_owners(*ports) == {pid}


def test_the_output_of_lsof_is_matched_exactly() -> None:
    lines = "p7\nn127.0.0.1:50->127.0.0.1:60\np8\nn127.0.0.1:60->127.0.0.1:50\np9\nn*:50\n"

    def run(command: Sequence[str]) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(command, 0, lines, "")

    assert peer._lsof_owners(50, 60, run) == {7}


def test_the_tables_of_linux_are_read(tmp_path: Path) -> None:
    ours = "0100007F" if sys.byteorder == "little" else "7F000001"
    rows = [
        "  sl  local_address rem_address st tx rx tr tm retrnsmt uid timeout inode",
        f"   0: {ours}:0032 {ours}:003C 01 0:0 00:0 0 501 0 111 1",
        f"   1: {ours}:003C {ours}:0032 01 0:0 00:0 0 501 0 222 1",
    ]
    (tmp_path / "net").mkdir()
    (tmp_path / "net/tcp").write_text("\n".join(rows) + "\n")
    for pid, inode in ((7, 111), (8, 222)):
        (tmp_path / f"{pid}/fd").mkdir(parents=True)
        (tmp_path / f"{pid}/fd/3").symlink_to(f"socket:[{inode}]")
    (tmp_path / "9").mkdir()  # its descriptors cannot be read
    assert peer._linux_owners(50, 60, tmp_path) == {7}


def test_a_shared_socket_has_no_single_owner(
    monkeypatch: pytest.MonkeyPatch, accepted: tuple[int, socket.socket]
) -> None:
    if accepted[1].family != socket.AF_INET:
        return
    monkeypatch.setattr(peer, "_tcp_owners", lambda *ports: {7, 8})
    assert peer.peer_pid(accepted[1], thorough=True) is None
