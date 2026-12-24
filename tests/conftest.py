"""Rules for every test: acceptance ids in JUnit output, no network, no unasked live check."""

import ipaddress
import os
import re
import sys
from collections.abc import Generator
from typing import Any

import pytest

_AT_ID = re.compile(r"AT-[A-Z]+-[0-9]{2,}")
_LIVE = os.environ.get("HS_LIVE") == "1"
_RESOLVERS = {"socket.getaddrinfo", "socket.gethostbyname", "socket.gethostbyaddr"}
_SENDERS = {"socket.connect", "socket.sendto", "socket.sendmsg"}

_guard_active = True


class NetworkRefusedError(RuntimeError):
    """Not an OSError, so that code which handles connection errors cannot hide it."""


def _ip(host: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    try:
        return ipaddress.ip_address(host)
    except ValueError:
        return None


def _network_guard(event: str, args: tuple[Any, ...]) -> None:
    """Refuse traffic beyond loopback, and name lookups, which would leave through DNS.

    An audit hook sees every socket of this process, whichever library opened it. It does not
    see child processes.
    """
    if not _guard_active:
        return
    if event in _RESOLVERS:
        host = args[0]
        if isinstance(host, bytes):
            host = host.decode("ascii", "replace")
        # Resolving an address literal sends nothing; connecting to it is checked below.
        if not host or host == "localhost" or _ip(host) is not None:
            return
        raise NetworkRefusedError(f"network guard: refused to look up {host!r}")
    if event in _SENDERS:
        address = args[1]
        # Unix socket paths are not tuples; an already connected socket sends to None.
        if not isinstance(address, tuple):
            return
        ip = _ip(str(address[0]))
        if address[0] == "localhost" or (ip is not None and ip.is_loopback):
            return
        raise NetworkRefusedError(f"network guard: refused to reach {address!r}")


sys.addaudithook(_network_guard)


@pytest.hookimpl(wrapper=True)
def pytest_runtest_protocol(item: pytest.Item) -> Generator[None, object, object]:
    """Lift the guard for a live check that the owner asked for with HS_LIVE=1."""
    global _guard_active
    _guard_active = not (_LIVE and item.get_closest_marker("live"))
    try:
        return (yield)
    finally:
        _guard_active = True


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    for item in items:
        if item.get_closest_marker("live") and not _LIVE:
            item.add_marker(pytest.mark.skip(reason="live checks need HS_LIVE=1"))
        ids = [at_id for mark in item.iter_markers("at") for at_id in mark.args]
        bad = [at_id for at_id in ids if not _AT_ID.fullmatch(str(at_id))]
        if bad:
            raise pytest.UsageError(f"{item.nodeid}: not an acceptance test id: {bad}")
        if ids:
            item.user_properties.append(("at_ids", " ".join(ids)))
