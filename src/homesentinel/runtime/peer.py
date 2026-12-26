"""Who is at the other end of a connection (spec 6.4, ADR 0007).

The peer process is looked up once per connection, before a header is read. On the proxy listener
it must also be the Tailscale daemon: its executable path and its code signature must be the ones
in the settings. Every doubt means "not verified", so access fails closed.
"""

import asyncio
import ctypes
import logging
import os
import re
import socket
import struct
import subprocess
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from enum import StrEnum
from functools import cache
from pathlib import Path
from typing import Any, Protocol

from homesentinel.config.schema import AuthSettings

LOOPBACK = "127.0.0.1"
CODESIGN = "/usr/bin/codesign"
LSOF = "/usr/sbin/lsof"
_COMMAND_TIMEOUT_S = 5.0

_log = logging.getLogger(__name__)


class ListenerKind(StrEnum):
    LOCAL = "local"
    PROXY = "proxy"


class PeerProblem(StrEnum):
    """Why a peer is not verified."""

    NOT_CONFIGURED = "peer_not_configured"
    UNKNOWN = "peer_unknown"
    NOT_ALLOWED = "peer_not_allowed"  # by the test hook
    WRONG_PATH = "peer_path_mismatch"
    BAD_SIGNATURE = "peer_signature_invalid"
    CHECK_FAILED = "peer_check_failed"


@dataclass(frozen=True)
class Connection:
    """What the service knows about a connection before it reads a header."""

    listener: ListenerKind
    pid: int | None = None
    problem: PeerProblem | None = PeerProblem.UNKNOWN  # None: a verified proxy peer

    @property
    def verified(self) -> bool:
        return self.listener is ListenerKind.PROXY and self.problem is None


class PeerSocket(Protocol):
    """The part of a socket that asyncio lets a protocol use."""

    @property
    def family(self) -> int: ...
    def getsockopt(self, level: int, option: int, size: int, /) -> bytes: ...
    def getpeername(self) -> Any: ...
    def getsockname(self) -> Any: ...


type Runner = Callable[[Sequence[str]], subprocess.CompletedProcess[str]]


def _run(arguments: Sequence[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603  (fixed programs, no shell)
        arguments,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        errors="replace",
        timeout=_COMMAND_TIMEOUT_S,
        check=False,
    )


# Finding the peer. Each function blocks, so async code calls it on a worker thread.


def peer_pid(sock: PeerSocket, *, thorough: bool) -> int | None:
    """Return the process at the other end, or None when it cannot be told.

    ``thorough`` allows the slow fallback, which starts a program.
    """
    if sock.family == socket.AF_UNIX:
        return _unix_peer_pid(sock)
    if sock.family != socket.AF_INET:
        return None
    host, port = sock.getpeername()
    if host != LOOPBACK or sock.getsockname()[0] != LOOPBACK:
        return None
    owners = _tcp_owners(port, sock.getsockname()[1])
    if not owners and thorough and sys.platform == "darwin":
        owners = _lsof_owners(port, sock.getsockname()[1])
    # A socket that several processes share does not tell which one of them sends.
    return owners.pop() if len(owners) == 1 else None


def _unix_peer_pid(sock: PeerSocket) -> int | None:
    if sys.platform == "darwin":
        level, local_peerpid = 0, 2  # SOL_LOCAL and LOCAL_PEERPID of <sys/un.h>
        pid = struct.unpack("i", sock.getsockopt(level, local_peerpid, 4))[0]
    elif sys.platform == "linux":
        pid = struct.unpack("3i", sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))[0]
    else:
        return None
    return int(pid) or None


def _tcp_owners(client_port: int, server_port: int) -> set[int]:
    """Return the processes that hold the client end of a loopback connection."""
    if sys.platform == "darwin":
        return _darwin_owners(client_port, server_port)
    if sys.platform == "linux":
        return _linux_owners(client_port, server_port)
    return set()


# From <libproc.h> and <sys/proc_info.h>.
_PROC_ALL_PIDS = 1
_PROC_PIDLISTFDS = 1
_PROC_PIDFDSOCKETINFO = 3
_PROX_FDTYPE_SOCKET = 2
_SOCKINFO_TCP = 2
_PATH_MAX = 4096
_FD_SIZE = 8  # struct proc_fdinfo: the descriptor and its type
_SOCKET_SIZE = 792  # struct socket_fdinfo, with these offsets in it
_FAMILY_AT, _KIND_AT, _PORTS_AT, _REMOTE_AT, _LOCAL_AT = 184, 256, 264, 308, 324


@cache
def _libproc() -> ctypes.CDLL:
    return ctypes.CDLL("/usr/lib/libproc.dylib", use_errno=True)


def _darwin_owners(client_port: int, server_port: int) -> set[int]:
    """Read the socket lists of ``proc_pidinfo``. It shows only processes of the same user."""
    lib = _libproc()
    size = lib.proc_listpids(_PROC_ALL_PIDS, 0, None, 0)
    pids = (ctypes.c_int * (size // 4 + 64))()  # room for processes that start meanwhile
    count = lib.proc_listpids(_PROC_ALL_PIDS, 0, pids, ctypes.sizeof(pids)) // 4
    wanted = (socket.htons(client_port), socket.htons(server_port))
    return {pid for pid in pids[: max(count, 0)] if pid > 0 and _darwin_holds(lib, pid, wanted)}


def _darwin_holds(lib: ctypes.CDLL, pid: int, wanted: tuple[int, int]) -> bool:
    size = lib.proc_pidinfo(pid, _PROC_PIDLISTFDS, ctypes.c_uint64(0), None, 0)
    if size <= 0:
        return False
    listed = ctypes.create_string_buffer(size + 32 * _FD_SIZE)
    size = lib.proc_pidinfo(pid, _PROC_PIDLISTFDS, ctypes.c_uint64(0), listed, len(listed))
    info = ctypes.create_string_buffer(_SOCKET_SIZE)
    loopback = socket.inet_aton(LOOPBACK)
    for descriptor, kind in struct.iter_unpack("iI", listed.raw[: max(size, 0) // 8 * 8]):
        if kind != _PROX_FDTYPE_SOCKET:
            continue
        got = lib.proc_pidfdinfo(pid, descriptor, _PROC_PIDFDSOCKETINFO, info, _SOCKET_SIZE)
        if got != _SOCKET_SIZE:
            continue
        raw = info.raw
        if (
            struct.unpack_from("i", raw, _FAMILY_AT)[0] != socket.AF_INET
            or struct.unpack_from("i", raw, _KIND_AT)[0] != _SOCKINFO_TCP
        ):
            continue
        remote, local = struct.unpack_from("ii", raw, _PORTS_AT)
        if (
            (local & 0xFFFF, remote & 0xFFFF) == wanted
            and raw[_REMOTE_AT : _REMOTE_AT + 4] == loopback
            and raw[_LOCAL_AT : _LOCAL_AT + 4] == loopback
        ):
            return True
    return False


def _lsof_owners(client_port: int, server_port: int, run: Runner = _run) -> set[int]:
    found = run([LSOF, "-nP", f"-iTCP@{LOOPBACK}:{client_port}", "-Fpn"])
    wanted = f"n{LOOPBACK}:{client_port}->{LOOPBACK}:{server_port}"
    owners, pid = set(), 0
    for line in found.stdout.splitlines():
        if line.startswith("p"):
            pid = int(line[1:])
        elif line == wanted:
            owners.add(pid)
    return owners


def _linux_owners(client_port: int, server_port: int, proc: Path = Path("/proc")) -> set[int]:
    def address(port: int) -> str:
        return f"{struct.unpack('=I', socket.inet_aton(LOOPBACK))[0]:08X}:{port:04X}"

    wanted = [address(client_port), address(server_port)]
    rows = [line.split() for line in (proc / "net/tcp").read_text().splitlines()[1:]]
    inodes = {f"socket:[{row[9]}]" for row in rows if row[1:3] == wanted and row[9] != "0"}
    owners = set()
    for folder in proc.iterdir() if inodes else ():
        if not folder.name.isdigit():
            continue
        try:
            if any(os.readlink(entry) in inodes for entry in (folder / "fd").iterdir()):
                owners.add(int(folder.name))
        except OSError:  # it ended, or it belongs to another user
            continue
    return owners


# Checking the peer.


def process_path(pid: int) -> str | None:
    """Return the path of the executable that the process runs."""
    if sys.platform != "darwin":
        return None  # only the test hook can verify a peer there
    buffer = ctypes.create_string_buffer(_PATH_MAX)
    size = _libproc().proc_pidpath(pid, buffer, _PATH_MAX)
    return os.fsdecode(buffer.value) if size > 0 else None


def signed_by_team(pid: int, team_id: str, run: Runner = _run) -> bool:
    """Tell whether the running code has a valid signature of this Apple team.

    Outside the App Store the certificate names the team. Apple signs App Store builds itself,
    and the team is then only in the signature, so that is compared in both cases.
    """
    requirement = (
        "anchor apple generic and"
        f' (certificate leaf[subject.OU] = "{team_id}"'
        " or certificate leaf[field.1.2.840.113635.100.6.1.9] exists)"
    )
    target = f"+{pid}"
    if run([CODESIGN, "--verify", f"-R={requirement}", target]).returncode != 0:
        return False
    shown = run([CODESIGN, "--display", "--verbose=2", target])
    teams = re.findall(r"^TeamIdentifier=(.*)$", shown.stderr, re.MULTILINE)
    return shown.returncode == 0 and teams == [team_id]


def _problem(pid: int | None, auth: AuthSettings, allowed_pid: int | None) -> PeerProblem | None:
    if allowed_pid is not None:
        return None if pid == allowed_pid else PeerProblem.NOT_ALLOWED
    if not auth.proxy_peer_path or not auth.proxy_peer_team_id:
        return PeerProblem.NOT_CONFIGURED
    if pid is None:
        return PeerProblem.UNKNOWN
    if process_path(pid) != auth.proxy_peer_path:
        return PeerProblem.WRONG_PATH
    if not signed_by_team(pid, auth.proxy_peer_team_id):
        return PeerProblem.BAD_SIGNATURE
    # The process id may have passed to another program during the check.
    return None if process_path(pid) == auth.proxy_peer_path else PeerProblem.WRONG_PATH


async def identify(
    listener: ListenerKind,
    sock: PeerSocket,
    auth: AuthSettings,
    *,
    allowed_pid: int | None = None,
) -> Connection:
    """Find the peer, and on the proxy listener verify it. Never raises.

    ``allowed_pid`` is the test hook: it replaces the check of path and signature. The lifecycle
    sets it only in fake mode.
    """
    proxy = listener is ListenerKind.PROXY

    def look() -> Connection:
        pid = peer_pid(sock, thorough=proxy)
        return Connection(listener, pid, _problem(pid, auth, allowed_pid) if proxy else None)

    try:
        return await asyncio.to_thread(look)
    except Exception as error:  # the peer may be gone already
        _log.warning("peer_check_failed listener=%s error=%s", listener, type(error).__name__)
        return Connection(listener, None, PeerProblem.CHECK_FAILED)
