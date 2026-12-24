"""Keychain round trip on the owner's Mac (LIVE-04), run after the merge with:

HS_KEYCHAIN_TESTS=1 uv run pytest -m macos tests/integration/test_keychain_macos.py -q

It touches only the service name homesentinel-v2-test, refuses to run if its items already exist,
and deletes what it created.
"""

import os
import subprocess
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from typing import NamedTuple
from uuid import uuid4

import pytest

from homesentinel.secrets.keychain import KeychainSecretStore, ProcessResult, run_process
from homesentinel.secrets.names import KEYCHAIN_SERVICE
from homesentinel.secrets.store import (
    MAX_VALUE_BYTES,
    SecretMissingError,
    SecretStore,
    SecretStoreError,
)

pytestmark = [
    pytest.mark.macos,
    pytest.mark.skipif(
        os.environ.get("HS_KEYCHAIN_TESTS") != "1",
        reason="Keychain tests need HS_KEYCHAIN_TESTS=1",
    ),
]

TEST_SERVICE = "homesentinel-v2-test"
NAME = "router/password"
OTHER = "deco/password"


def fresh_store() -> KeychainSecretStore:
    """Return a store with an empty cache, so that a read reaches the Keychain."""
    return KeychainSecretStore(TEST_SERVICE)


class Items:
    """Writes test items and remembers each one, also when the write fails."""

    def __init__(self, build: Callable[[], SecretStore]) -> None:
        self._build = build
        self.attempted: set[str] = set()

    def set(self, name: str, value: str, store: SecretStore | None = None) -> None:
        assert name in (NAME, OTHER), "only these names were checked to be absent"
        self.attempted.add(name)
        (store or self._build()).set(name, value)


@contextmanager
def created_items(build: Callable[[], SecretStore]) -> Iterator[Items]:
    """Refuse to start over existing items; at the end delete only those the test wrote."""
    existing = [name for name in (NAME, OTHER) if build().exists(name)]
    if existing:
        pytest.fail(f"{TEST_SERVICE} already holds {existing}; check and delete them first")
    items = Items(build)
    try:
        yield items
    finally:
        left = []
        for name in sorted(items.attempted):
            try:
                build().delete(name)
                if build().exists(name):
                    left.append(name)
            except SecretStoreError:
                left.append(name)
        if left:
            pytest.fail(f"could not delete {left} of {TEST_SERVICE}")


@pytest.fixture
def items() -> Iterator[Items]:
    assert TEST_SERVICE != KEYCHAIN_SERVICE
    with created_items(fresh_store) as created:
        yield created


class Sighting(NamedTuple):
    """All that is kept of a process listing, which can hold secrets of other programs."""

    security_runs: bool
    value_shown: bool


def examine(listing: bytes, value: str) -> Sighting:
    data = value.encode()
    return Sighting(
        security_runs=b"/usr/bin/security -i" in listing,
        value_shown=data in listing or data.hex().encode() in listing.lower(),
    )


@pytest.mark.parametrize(
    "value",
    [
        "plain",
        'it\'s "quoted" and `more`',
        "a; quit; b",
        "two\nlines\n",
        "gr\u00fc\u00dfe",
        "back\\slash $HOME",
        "0a0b0c",  # printed like the hex form of a value with newlines
        "616263",
        "x" * MAX_VALUE_BYTES,
    ],
    ids=["plain", "quotes", "semicolons", "newlines", "utf8", "shell", "hex", "hex-text", "long"],
)
def test_round_trip(items: Items, value: str) -> None:
    items.set(NAME, value)
    assert fresh_store().exists(NAME)
    assert fresh_store().get(NAME) == value


def test_update(items: Items) -> None:
    items.set(NAME, "one")
    items.set(NAME, "two")
    assert fresh_store().get(NAME) == "two"


def test_delete_leaves_other_items(items: Items) -> None:
    items.set(NAME, "one")
    items.set(OTHER, "two")
    assert fresh_store().delete(NAME) is True
    assert not fresh_store().exists(NAME)
    assert fresh_store().delete(NAME) is False
    with pytest.raises(SecretMissingError):
        fresh_store().get(NAME)
    assert fresh_store().get(OTHER) == "two"


def test_ps_never_shows_the_value(items: Items) -> None:
    value = f"HSCANARY-{uuid4()}"
    sightings: list[Sighting] = []

    def ps() -> None:
        command = ["ps", "-axww"]
        sightings.append(
            examine(subprocess.run(command, capture_output=True, check=False).stdout, value)
        )

    def watched(arguments: Sequence[str], stdin: bytes) -> ProcessResult:
        """Run the command, and list processes before and after the write gets its input."""
        if "-i" not in arguments:
            return run_process(arguments, stdin)
        with subprocess.Popen(
            arguments, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE
        ) as process:
            ps()
            assert process.stdin is not None
            process.stdin.write(stdin)
            process.stdin.flush()
            ps()  # `security -i` still waits for the end of its input
            stdout, stderr = process.communicate()
        return ProcessResult(process.returncode, stdout, stderr)

    items.set(NAME, value, KeychainSecretStore(TEST_SERVICE, runner=watched))
    seen_running = [sighting.security_runs for sighting in sightings]
    seen_value = [sighting.value_shown for sighting in sightings]
    assert seen_running == [True, True], "ps did not list the running write"
    assert seen_value == [False, False], "ps showed the value"
    assert fresh_store().get(NAME) == value
