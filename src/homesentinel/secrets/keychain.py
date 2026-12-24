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
_MAX_LINE_BYTES = 4096  # `security -i` runs the rest of a longer line as another command
_READ_ATTEMPTS = 3
_LOGIN_KEYCHAIN = re.compile(r'\s*"(/[^\n]*)"\s*')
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
    """Generic password items under one service name in the login Keychain.

    Each command names that Keychain, because `security` otherwise writes to the default one and
    searches all that are configured.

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
        self._login_keychain: str | None = None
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
            f' -l "{item.label}" -X {data.hex()} {_quoted(self._keychain())}\n'
        ).encode()
        if len(line) > _MAX_LINE_BYTES:
            raise KeychainError(f"the path of the login Keychain is too long to write {item.name}")
        with self._lock:
            self._cache.pop(name, None)
            result = self._runner([SECURITY, "-i"], line)
        if result.status != 0:
            raise _failure("write", item, result)

    def delete(self, name: str) -> bool:
        item = keychain_item(name)
        with self._lock:
            self._cache.pop(name, None)
            return self._run("delete-generic-password", item) is not None

    def exists(self, name: str) -> bool:
        return self._run("find-generic-password", keychain_item(name)) is not None

    def _keychain(self) -> str:
        """Return the path of the login Keychain, which `security` is asked for once."""
        if self._login_keychain is None:
            result = self._runner([SECURITY, "login-keychain"], b"")
            if result.status != 0:
                raise KeychainError(
                    f"cannot find the login Keychain: security exited with status {result.status}"
                )
            match = _LOGIN_KEYCHAIN.fullmatch(result.stdout.decode(errors="replace"))
            if match is None or "\ufffd" in match[1]:
                raise KeychainError("cannot find the login Keychain: unexpected output of security")
            self._login_keychain = match[1]
        return self._login_keychain

    def _run(self, command: str, item: KeychainItem, *options: str) -> ProcessResult | None:
        """Run a command on one item; return None if the item is missing."""
        target = ["-s", self._service, "-a", item.name, *options, self._keychain()]
        result = self._runner([SECURITY, command, *target], b"")
        if result.status == _STATUS_MISSING:
            return None
        if result.status != 0:
            raise _failure(command.partition("-")[0], item, result)
        return result

    def _read(self, item: KeychainItem) -> str:
        for _ in range(_READ_ATTEMPTS):
            data = self._read_bytes(item)
            if data is not None:
                break
        else:
            raise KeychainError(f"no consistent read of the Keychain item {item.name}")
        if not data:
            raise KeychainError(f"the Keychain item is empty: {item.name}")
        try:
            return data.decode()
        except UnicodeDecodeError:
            pass  # raised below, because this exception holds the value
        raise KeychainError(f"the Keychain item is not UTF-8 text: {item.name}")

    def _read_bytes(self, item: KeychainItem) -> bytes | None:
        """Return the stored bytes, or None if two lookups did not agree on them."""
        shown = self._find(item, "-w").stdout.removesuffix(b"\n")
        # `-w` prints a value with any byte outside printable ASCII as hex, without saying so.
        if not _HEX.fullmatch(shown):
            return shown
        decoded = bytes.fromhex(shown.decode("ascii"))
        if not _NOT_PRINTABLE.search(decoded):
            return shown
        # `-g` marks hex. Another process can change the item between the two lookups, so the
        # second one must show the same value.
        marked = self._find(item, "-g").stderr.removesuffix(b"\n")
        if marked == b'password: "' + shown + b'"':
            return shown
        if marked.partition(b"  ")[0] == b"password: 0x" + shown.upper():
            return decoded
        return None

    def _find(self, item: KeychainItem, option: str) -> ProcessResult:
        result = self._run("find-generic-password", item, option)
        if result is None:
            raise SecretMissingError(item.name)
        return result


def _quoted(word: str) -> str:
    """Quote a word for an input line of `security -i`."""
    return '"' + word.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _failure(action: str, item: KeychainItem, result: ProcessResult) -> KeychainError:
    return KeychainError(
        f"cannot {action} the Keychain item {item.name}: security exited with status"
        f" {result.status}"
    )
