"""Keychain round trip on the owner's Mac (LIVE-04), run after the merge with:

HS_KEYCHAIN_TESTS=1 uv run pytest -m macos tests/integration/test_keychain_macos.py -q

It touches only the service name homesentinel-v2-test and deletes what it created.
"""

import os
import subprocess
from collections.abc import Iterator, Sequence
from uuid import uuid4

import pytest

from homesentinel.secrets.keychain import KeychainSecretStore, ProcessResult
from homesentinel.secrets.names import KEYCHAIN_SERVICE
from homesentinel.secrets.store import MAX_VALUE_BYTES, SecretMissingError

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


@pytest.fixture(autouse=True)
def _clean_up() -> Iterator[None]:
    assert TEST_SERVICE != KEYCHAIN_SERVICE
    try:
        yield
    finally:
        for name in (NAME, OTHER):
            fresh_store().delete(name)
        assert not any(fresh_store().exists(name) for name in (NAME, OTHER))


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
def test_round_trip(value: str) -> None:
    fresh_store().set(NAME, value)
    assert fresh_store().exists(NAME)
    assert fresh_store().get(NAME) == value


def test_update() -> None:
    fresh_store().set(NAME, "one")
    fresh_store().set(NAME, "two")
    assert fresh_store().get(NAME) == "two"


def test_delete_leaves_other_items() -> None:
    fresh_store().set(NAME, "one")
    fresh_store().set(OTHER, "two")
    assert fresh_store().delete(NAME) is True
    assert not fresh_store().exists(NAME)
    assert fresh_store().delete(NAME) is False
    with pytest.raises(SecretMissingError):
        fresh_store().get(NAME)
    assert fresh_store().get(OTHER) == "two"


def test_ps_never_shows_the_value() -> None:
    value = f"HSCANARY-{uuid4()}"
    listings: list[str] = []

    def ps() -> None:
        done = subprocess.run(["ps", "-axww"], capture_output=True, check=True)
        listings.append(done.stdout.decode(errors="replace"))

    def watched(arguments: Sequence[str], stdin: bytes) -> ProcessResult:
        """Run the store's command, and list processes before and after it gets its input."""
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

    KeychainSecretStore(TEST_SERVICE, runner=watched).set(NAME, value)
    assert len(listings) == 2
    for listing in listings:
        assert "/usr/bin/security -i" in listing
        assert value not in listing
        assert value.encode().hex() not in listing.lower()
    assert fresh_store().get(NAME) == value
