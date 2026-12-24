"""The macOS login Keychain, through ``/usr/bin/security`` (spec 8.4).

Items that ``security`` creates trust ``security``, so reading them needs no prompt, whichever
Python runs this code.
"""

import re
import subprocess
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from threading import Lock

from homesentinel.secrets.names import KeychainItem, keychain_item
from homesentinel.secrets.store import (
    ReadHook,
    SecretMissingError,
    SecretStoreError,
    encode_value,
)

SECURITY = "/usr/bin/security"
TIMEOUT_S = 30.0  # a locked Keychain can make `security` wait for an answer that never comes

_STATUS_MISSING = 44
_SERVICE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
_HEX = re.compile(rb"(?:[0-9a-f]{2})+")
_NOT_PRINTABLE = re.compile(rb"[^ -~]")


class KeychainError(SecretStoreError):
    """``security`` failed. Its output is left out, because it can hold a value."""


@dataclass(frozen=True)
class ProcessResult:
    status: int
    stdout: bytes = field(repr=False)
    stderr: bytes = field(repr=False)


type ProcessRunner = Callable[[Sequence[str], bytes], ProcessResult]
"""Runs a program, given its argument list and its standard input."""


def run_process(arguments: Sequence[str], stdin: bytes) -> ProcessResult:
    """Run a program without a shell."""
    try:
        done = subprocess.run(  # noqa: S603
            arguments, input=stdin, capture_output=True, timeout=TIMEOUT_S, check=False
        )
    except subprocess.TimeoutExpired:
        pass  # raised below, because this exception holds the output
    except OSError as error:
        raise KeychainError(f"cannot start {arguments[0]}: {error.strerror}") from error
    else:
        return ProcessResult(done.returncode, done.stdout, done.stderr)
    raise KeychainError(f"{arguments[0]} did not finish within {TIMEOUT_S:g} s")


class KeychainSecretStore:
    """Generic password items under one service name.

    Values stay in memory after the first read. A change by another process is seen only by a new
    store.
    """

    def __init__(
        self,
        service: str,
        *,
        on_read: ReadHook | None = None,
        runner: ProcessRunner = run_process,
    ) -> None:
        if not _SERVICE.fullmatch(service):
            raise ValueError(f"not a usable Keychain service name: {service!r}")
        self._service = service
        self._on_read = on_read
        self._runner = runner
        self._cache: dict[str, str] = {}
        self._lock = Lock()  # keeps a read from caching a value that a write just replaced

    def get(self, name: str) -> str:
        item = keychain_item(name)
        with self._lock:
            value = self._cache.get(name)
            if value is None:
                value = self._cache[name] = self._read(item)
        if self._on_read is not None:
            self._on_read(name, value)
        return value

    def set(self, name: str, value: str) -> None:
        item = keychain_item(name)
        data = encode_value(value)
        # No `quit` line: `security` does not know it, and would exit with that error instead of
        # the status of the write. The end of the input ends it.
        line = (
            f"add-generic-password -U -s {self._service} -a {item.name}"
            f' -l "{item.label}" -X {data.hex()}\n'
        )
        with self._lock:
            self._cache.pop(name, None)
            result = self._runner([SECURITY, "-i"], line.encode("ascii"))
        if result.status != 0:
            raise _failure("write", item, result)

    def delete(self, name: str) -> bool:
        item = keychain_item(name)
        with self._lock:
            self._cache.pop(name, None)
            return self._run("delete-generic-password", item) is not None

    def exists(self, name: str) -> bool:
        return self._run("find-generic-password", keychain_item(name)) is not None

    def _run(self, command: str, item: KeychainItem, *options: str) -> ProcessResult | None:
        """Run a command on one item; return None if the item is missing."""
        result = self._runner(
            [SECURITY, command, "-s", self._service, "-a", item.name, *options], b""
        )
        if result.status == _STATUS_MISSING:
            return None
        if result.status != 0:
            raise _failure(command.partition("-")[0], item, result)
        return result

    def _read(self, item: KeychainItem) -> str:
        result = self._run("find-generic-password", item, "-w")
        if result is None:
            raise SecretMissingError(item.name)
        data = result.stdout.removesuffix(b"\n")
        # `-w` prints a value with any byte outside printable ASCII as hex, without saying so.
        if _HEX.fullmatch(data):
            decoded = bytes.fromhex(data.decode("ascii"))
            if _NOT_PRINTABLE.search(decoded) and self._is_shown_as_hex(item):
                data = decoded
        if not data:
            raise KeychainError(f"the Keychain item is empty: {item.name}")
        try:
            return data.decode()
        except UnicodeDecodeError:
            pass  # raised below, because this exception holds the value
        raise KeychainError(f"the Keychain item is not UTF-8 text: {item.name}")

    def _is_shown_as_hex(self, item: KeychainItem) -> bool:
        """Tell hex output from a value that is itself hex digits: `-g` marks the difference."""
        result = self._run("find-generic-password", item, "-g")
        if result is None:
            raise SecretMissingError(item.name)
        if result.stderr.startswith(b"password: 0x"):
            return True
        if result.stderr.startswith(b'password: "'):
            return False
        raise KeychainError(f"unexpected output of security for {item.name}")


def _failure(action: str, item: KeychainItem, result: ProcessResult) -> KeychainError:
    return KeychainError(
        f"cannot {action} the Keychain item {item.name}: security exited with status"
        f" {result.status}"
    )
