"""The Keychain store against a fake `security`, and the behavior that both stores share.

No test here starts the real program.
"""

import importlib.util
import shlex
import subprocess
import sys
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

import pytest

from homesentinel.secrets import keychain
from homesentinel.secrets.keychain import KeychainError, KeychainSecretStore, ProcessResult
from homesentinel.secrets.memory import MemorySecretStore
from homesentinel.secrets.store import (
    MAX_VALUE_BYTES,
    ReadHook,
    SecretMissingError,
    SecretStore,
    SecretStoreError,
)

SERVICE = "homesentinel-v2-test"
NAME = "router/password"
SECURITY = "/usr/bin/security"
LOGIN = "/Users/owner/Library/Keychains/login.keychain-db"

VALUES = [
    "plain",
    'it\'s "quoted" and `more` $HOME',
    "a; quit; b",
    "two\nlines\n",
    "\n",
    " spaces around ",
    "back\\slash",
    "gr\u00fc\u00dfe \U0001f511",
    "nul\0byte",
    "-w",
    "abc123",  # hex digits, and the bytes they spell are not text
    "0a0b0c",
    "616263",
    "password: 0x41",
    "0" * MAX_VALUE_BYTES,
    "\u00e9" * (MAX_VALUE_BYTES // 2),
]


class FakeSecurity:
    """Acts like `security` as observed on macOS, and records every call."""

    def __init__(self) -> None:
        self.login = LOGIN
        self.items: dict[tuple[str, str, str], bytes] = {}
        self.calls: list[tuple[list[str], bytes]] = []
        self.failure: ProcessResult | None = None

    def __call__(self, arguments: Sequence[str], stdin: bytes) -> ProcessResult:
        self.calls.append((list(arguments), stdin))
        if self.failure:
            return self.failure
        assert arguments[0] == SECURITY
        if list(arguments[1:]) == ["-i"]:
            return self._interactive(stdin)
        assert stdin == b""
        return self._command(list(arguments[1:]))

    def _interactive(self, stdin: bytes) -> ProcessResult:
        result = ProcessResult(0, b"", b"")
        for line in stdin.splitlines(keepends=True):
            assert len(line) <= 4096, "security would split this line"
            result = self._command(shlex.split(line.decode("ascii")))
        return result  # the status of the last command

    def _command(self, words: list[str]) -> ProcessResult:
        command, *rest = words
        if command == "login-keychain":
            assert not rest
            return ProcessResult(0, f'    "{self.login}"\n'.encode(), b"")
        options: dict[str, str] = {}
        while len(rest) > 1 or rest[0].startswith("-"):
            flag = rest.pop(0)
            options[flag] = "" if flag in ("-U", "-w", "-g") else rest.pop(0)
        if command not in (
            "add-generic-password",
            "find-generic-password",
            "delete-generic-password",
        ):
            return ProcessResult(1, b"", b"unknown command")
        key = (rest[0], options.pop("-s"), options.pop("-a"))
        if command == "add-generic-password":
            assert options.keys() == {"-U", "-l", "-X"}
            self.items[key] = bytes.fromhex(options["-X"])
            return ProcessResult(0, b"", b"")
        if key not in self.items:
            return ProcessResult(44, b"", b"could not be found")
        if command == "delete-generic-password":
            assert not options
            del self.items[key]
            return ProcessResult(0, b"attributes\n", b"")
        value = self.items[key]
        text = all(0x20 <= byte <= 0x7E for byte in value)
        if "-w" in options:
            return ProcessResult(0, (value if text else value.hex().encode()) + b"\n", b"")
        if "-g" in options:
            shown = b'"%b"' % value if text else b'0x%b  "..."' % value.hex().upper().encode()
            return ProcessResult(0, b"attributes\n", b"password: " + shown + b"\n")
        return ProcessResult(0, b"attributes\n", b"")


@pytest.fixture(autouse=True)
def _never_the_real_program(monkeypatch: pytest.MonkeyPatch) -> None:
    real = subprocess.run

    def guarded(arguments: Sequence[str], **options: Any) -> Any:
        assert arguments[0] != SECURITY, "a unit test started the real security program"
        return real(arguments, **options)

    monkeypatch.setattr(subprocess, "run", guarded)


@pytest.fixture
def security() -> FakeSecurity:
    return FakeSecurity()


@pytest.fixture
def store(security: FakeSecurity) -> KeychainSecretStore:
    return KeychainSecretStore(SERVICE, runner=security)


# Behavior that both stores share

type Build = Callable[[ReadHook | None], SecretStore]


@pytest.fixture(params=["keychain", "memory"])
def build(request: pytest.FixtureRequest, security: FakeSecurity) -> Build:
    if request.param == "memory":
        return lambda hook: MemorySecretStore(on_read=hook)
    return lambda hook: KeychainSecretStore(SERVICE, on_read=hook, runner=security)


@pytest.mark.parametrize("value", VALUES)
def test_round_trip(build: Build, value: str) -> None:
    store = build(None)
    store.set(NAME, value)
    assert store.get(NAME) == value
    assert store.get(NAME) == value


def test_update_replaces_the_value(build: Build) -> None:
    store = build(None)
    for value in ("one", "two"):
        store.set(NAME, value)
        assert store.get(NAME) == value


def test_delete_and_missing(build: Build) -> None:
    store = build(None)
    store.set(NAME, "one")
    assert store.exists(NAME)
    assert store.get(NAME) == "one"
    assert store.delete(NAME) is True
    assert not store.exists(NAME)
    assert store.delete(NAME) is False
    with pytest.raises(SecretMissingError, match=NAME):
        store.get(NAME)


def test_items_are_separate(build: Build) -> None:
    store = build(None)
    store.set(NAME, "one")
    store.set("deco/password", "two")
    store.delete(NAME)
    assert store.get("deco/password") == "two"


def test_the_hook_gets_each_value_read(build: Build) -> None:
    seen: list[tuple[str, str]] = []
    store = build(lambda name, value: seen.append((name, value)))
    store.set(NAME, "one")
    store.exists(NAME)
    with pytest.raises(SecretMissingError):
        store.get("deco/password")
    assert seen == []
    store.get(NAME)
    store.get(NAME)
    store.set(NAME, "two")
    store.get(NAME)
    assert seen == [(NAME, "one"), (NAME, "one"), (NAME, "two")]


def test_a_failing_hook_withholds_the_value(build: Build) -> None:
    def fail(name: str, value: str) -> None:
        raise RuntimeError("no redactor")

    store = build(fail)
    store.set(NAME, "one")
    for _ in range(2):
        with pytest.raises(RuntimeError, match="no redactor"):
            store.get(NAME)


def test_unknown_names_are_refused(build: Build) -> None:
    store = build(None)
    for call in (store.get, store.exists, store.delete, lambda name: store.set(name, "x")):
        with pytest.raises(SecretStoreError, match="not a registered secret"):
            call('router/x" -w y')


@pytest.mark.parametrize(
    "value",
    ["", "x" * (MAX_VALUE_BYTES + 1), "\u00e9" * (MAX_VALUE_BYTES // 2 + 1), "canary\ud800"],
)
def test_unusable_values_are_refused_and_not_shown(build: Build, value: str) -> None:
    store = build(None)
    store.set(NAME, "old")
    with pytest.raises(SecretStoreError) as caught:
        store.set(NAME, value)
    assert caught.value.__context__ is None
    if value:
        assert value[:6] not in str(caught.value)
    assert store.get(NAME) == "old"


# The Keychain store alone


def test_exact_commands(security: FakeSecurity, store: KeychainSecretStore) -> None:
    store.exists(NAME)
    store.set(NAME, "s3cret")
    store.get(NAME)
    store.delete(NAME)
    item = ["-s", SERVICE, "-a", NAME]
    assert security.calls == [
        ([SECURITY, "login-keychain"], b""),
        ([SECURITY, "find-generic-password", *item, LOGIN], b""),
        (
            [SECURITY, "-i"],
            b"add-generic-password -U -s homesentinel-v2-test -a router/password"
            b' -l "HomeSentinel v2 router/password" -X 733363726574'
            b' "/Users/owner/Library/Keychains/login.keychain-db"\n',
        ),
        ([SECURITY, "find-generic-password", *item, "-w", LOGIN], b""),
        ([SECURITY, "delete-generic-password", *item, LOGIN], b""),
    ]


@pytest.mark.parametrize("value", VALUES)
def test_no_argument_holds_the_value(
    security: FakeSecurity, store: KeychainSecretStore, value: str
) -> None:
    store.set(NAME, value)
    store.get(NAME)
    fixed = {SECURITY, "-i", "login-keychain", "find-generic-password", "-s", SERVICE}
    fixed |= {"-a", NAME, "-w", "-g", LOGIN}
    assert {argument for arguments, _ in security.calls for argument in arguments} <= fixed


def test_the_longest_name_and_service_leave_room_for_the_longest_value(
    security: FakeSecurity,
) -> None:
    security.login = "/Users/" + "u" * 200 + "/Library/Keychains/login.keychain-db"
    store = KeychainSecretStore("s" * 64, runner=security)
    store.set("router/ssh_key_passphrase", "x" * MAX_VALUE_BYTES)
    assert store.get("router/ssh_key_passphrase") == "x" * MAX_VALUE_BYTES


def test_values_are_cached_until_the_item_changes(
    security: FakeSecurity, store: KeychainSecretStore
) -> None:
    store.set(NAME, "one")
    store.get(NAME)
    count = len(security.calls)
    assert store.get(NAME) == "one"
    assert len(security.calls) == count
    store.set(NAME, "two")
    assert store.get(NAME) == "two"
    assert len(security.calls) == count + 2


def test_a_failed_write_drops_the_cached_value(
    security: FakeSecurity, store: KeychainSecretStore
) -> None:
    store.set(NAME, "one")
    store.get(NAME)
    security.failure = ProcessResult(1, b"", b"")
    with pytest.raises(KeychainError):
        store.set(NAME, "two")
    with pytest.raises(KeychainError):
        store.get(NAME)


def test_a_missing_item_is_looked_up_again(
    security: FakeSecurity, store: KeychainSecretStore
) -> None:
    with pytest.raises(SecretMissingError):
        store.get(NAME)
    security.items[LOGIN, SERVICE, NAME] = b"set by another process"
    assert store.get(NAME) == "set by another process"


def test_service_names_are_separate(security: FakeSecurity, store: KeychainSecretStore) -> None:
    store.set(NAME, "one")
    assert not KeychainSecretStore("another", runner=security).exists(NAME)


@pytest.mark.parametrize("service", ["", "-x", 'a" b', "a b", "a\n", "s" * 65])
def test_bad_service_names_are_refused(service: str) -> None:
    with pytest.raises(ValueError, match="service name"):
        KeychainSecretStore(service)


@pytest.mark.parametrize("status", [1, 36, 51, 128, -9])
def test_other_failures_are_errors_without_the_output(
    security: FakeSecurity, store: KeychainSecretStore, status: int
) -> None:
    store.exists(NAME)  # finds the login Keychain
    security.failure = ProcessResult(status, b"canary", b"canary")
    calls = (store.get, store.exists, store.delete, lambda name: store.set(name, "canary"))
    for call in calls:
        with pytest.raises(KeychainError, match=f"status {status}$") as caught:
            call(NAME)
        assert not isinstance(caught.value, SecretMissingError)
        assert "canary" not in str(caught.value)
    assert "canary" not in repr(security.failure)


def test_status_44_on_a_write_is_a_failure(
    security: FakeSecurity, store: KeychainSecretStore
) -> None:
    store.exists(NAME)  # finds the login Keychain
    security.failure = ProcessResult(44, b"", b"")
    with pytest.raises(KeychainError, match="status 44"):
        store.set(NAME, "one")


@pytest.mark.parametrize("stored", [b"", b"\xff\xfecanary"])
def test_items_that_hold_no_text_are_errors(
    security: FakeSecurity, store: KeychainSecretStore, stored: bytes
) -> None:
    security.items[LOGIN, SERVICE, NAME] = stored
    with pytest.raises(KeychainError) as caught:
        store.get(NAME)
    assert caught.value.__context__ is None


def test_every_command_targets_the_login_keychain(
    security: FakeSecurity, store: KeychainSecretStore
) -> None:
    other = ("/Users/owner/other.keychain", SERVICE, NAME)
    security.items[other] = b"0f0f"
    assert not store.exists(NAME)
    assert store.delete(NAME) is False
    with pytest.raises(SecretMissingError):
        store.get(NAME)
    store.set(NAME, "0a0b0c")  # its read needs the second lookup
    assert store.get(NAME) == "0a0b0c"
    assert store.delete(NAME) is True
    assert security.items == {other: b"0f0f"}
    commands = [arguments for arguments, _ in security.calls if "generic-password" in arguments[1]]
    assert {"-w", "-g"} <= {word for arguments in commands for word in arguments}
    assert {arguments[-1] for arguments in commands} == {LOGIN}
    assert sum(arguments[1] == "login-keychain" for arguments, _ in security.calls) == 1


def test_the_keychain_path_is_quoted_on_the_input_line(security: FakeSecurity) -> None:
    security.login = "/Volumes/a \\ \"b\"; quit 'c'/login.keychain-db"
    store = KeychainSecretStore(SERVICE, runner=security)
    store.set(NAME, "one")
    assert security.items == {(security.login, SERVICE, NAME): b"one"}
    assert store.get(NAME) == "one"


@pytest.mark.parametrize(
    "result",
    [
        ProcessResult(1, b'    "/a"\n', b""),
        ProcessResult(0, b"", b""),
        ProcessResult(0, b'    "relative"\n', b""),
        ProcessResult(0, b'    "/a"\n    "/b"\n', b""),
        ProcessResult(0, b'    "/a\xff"\n', b""),
    ],
)
def test_without_a_login_keychain_nothing_else_runs(
    security: FakeSecurity, store: KeychainSecretStore, result: ProcessResult
) -> None:
    security.failure = result
    for call in (store.get, store.exists, store.delete, lambda name: store.set(name, "x")):
        with pytest.raises(KeychainError, match="login Keychain"):
            call(NAME)
    assert {tuple(arguments) for arguments, _ in security.calls} == {(SECURITY, "login-keychain")}


def test_a_line_that_security_would_split_is_not_sent(security: FakeSecurity) -> None:
    security.login = "/" + "x" * 1000
    store = KeychainSecretStore(SERVICE, runner=security)
    with pytest.raises(KeychainError, match="too long"):
        store.set(NAME, "x" * MAX_VALUE_BYTES)
    assert [arguments[1] for arguments, _ in security.calls] == ["login-keychain"]


@pytest.mark.parametrize(
    ("first", "second"),
    [(b"0a0b0c", b"new\nvalue"), (b"new\nvalue", b"0a0b0c"), (b"a\n", b"b\n"), (b"0a", b"0b")],
)
def test_a_change_between_the_two_lookups_gives_the_new_value(
    security: FakeSecurity, first: bytes, second: bytes
) -> None:
    def runner(arguments: Sequence[str], stdin: bytes) -> ProcessResult:
        if "-g" in arguments:
            security.items[LOGIN, SERVICE, NAME] = second
        return security(arguments, stdin)

    security.items[LOGIN, SERVICE, NAME] = first
    store = KeychainSecretStore(SERVICE, runner=runner)
    assert store.get(NAME) == second.decode()
    assert store.get(NAME) == second.decode()


def test_an_item_that_keeps_changing_is_an_error_and_is_not_cached(security: FakeSecurity) -> None:
    changing = True

    def runner(arguments: Sequence[str], stdin: bytes) -> ProcessResult:
        if changing and "find-generic-password" in arguments:
            security.items[LOGIN, SERVICE, NAME] = b"0a" if "-w" in arguments else b"canary\n"
        return security(arguments, stdin)

    store = KeychainSecretStore(SERVICE, runner=runner)
    with pytest.raises(KeychainError, match="consistent") as caught:
        store.get(NAME)
    assert "canary" not in str(caught.value)
    changing = False
    assert store.get(NAME) == "canary\n"


def test_unexpected_output_of_the_second_read_is_an_error(security: FakeSecurity) -> None:
    def runner(arguments: Sequence[str], stdin: bytes) -> ProcessResult:
        result = security(arguments, stdin)
        return ProcessResult(0, b"", b"canary") if "-g" in arguments else result

    store = KeychainSecretStore(SERVICE, runner=runner)
    store.set(NAME, "0a0b0c")
    with pytest.raises(KeychainError, match="consistent") as caught:
        store.get(NAME)
    assert "canary" not in str(caught.value)


# The real process runner, with Python in place of `security`


def test_run_process_passes_arguments_and_stdin_without_a_shell() -> None:
    code = (
        "import sys; sys.stdout.write(sys.argv[1] + sys.stdin.read());"
        " sys.stderr.write('e'); sys.exit(44)"
    )
    result = keychain.run_process([sys.executable, "-c", code, "$HOME;`id`"], b" in")
    assert (result.status, result.stdout, result.stderr) == (44, b"$HOME;`id` in", b"e")


def test_run_process_gives_up_after_the_time_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(keychain, "TIMEOUT_S", 0.2)
    code = "import time; print('canary', flush=True); time.sleep(30)"
    with pytest.raises(KeychainError, match="did not finish") as caught:
        keychain.run_process([sys.executable, "-c", code], b"canary")
    assert caught.value.__context__ is None
    assert "canary" not in str(caught.value)


def test_run_process_reports_a_program_that_cannot_start() -> None:
    with pytest.raises(KeychainError, match="cannot start /nonexistent/security"):
        keychain.run_process(["/nonexistent/security"], b"")


# The helpers of the test on the owner's Mac, which CI skips


@pytest.fixture(scope="module")
def mac_test() -> Any:
    path = Path(__file__).parents[2] / "integration/test_keychain_macos.py"
    spec = importlib.util.spec_from_file_location("keychain_macos_helpers", path)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_mac_test_refuses_to_run_over_existing_items(mac_test: Any) -> None:
    store = MemorySecretStore({"deco/password": "old"})
    with (
        pytest.raises(pytest.fail.Exception, match="deco/password"),
        mac_test.created_items(lambda: store),
    ):
        pytest.fail("the test body ran")
    assert store.get("deco/password") == "old"


def test_mac_test_deletes_only_what_it_tried_to_create(mac_test: Any) -> None:
    class HalfBroken(MemorySecretStore):
        def set(self, name: str, value: str) -> None:
            super().set(name, value)
            raise KeychainError("failed after the write")

    store = HalfBroken()
    with (
        pytest.raises(KeychainError, match="after the write"),
        mac_test.created_items(lambda: store) as items,
    ):
        MemorySecretStore.set(store, "deco/password", "made by someone else")
        items.set(NAME, "one")
    assert not store.exists(NAME)
    assert store.get("deco/password") == "made by someone else"


def test_mac_test_keeps_no_process_listing(mac_test: Any) -> None:
    listing = b"1 app --token private\n2 /usr/bin/security -i\n"
    assert mac_test.examine(listing, "canary") == (True, False)
    assert mac_test.examine(b"1 app --token private\n", "canary") == (False, False)
    assert mac_test.examine(listing + b"3 x canary\n", "canary") == (True, True)
    assert mac_test.examine(listing + b"3 x 63616E617279\n", "canary") == (True, True)
    assert "private" not in repr(mac_test.examine(listing, "canary"))
