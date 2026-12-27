"""Startup, shutdown and ``python -m homesentinel serve`` (spec 3.2 and 3.6)."""

import asyncio
import json
import os
import signal
import sqlite3
import stat
import subprocess
import sys
import threading
import time
from collections.abc import Iterator, Sequence
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest

from homesentinel.db.connection import open_read_only, open_read_write
from homesentinel.db.migrate import MIGRATIONS_DIR, migrate
from homesentinel.db.writer import WriteResult
from homesentinel.runtime import lockfile
from homesentinel.runtime.lifecycle import (
    Context,
    Hooks,
    Lifecycle,
    Options,
    ServiceState,
    StartupError,
    run_service,
)
from homesentinel.runtime.notify import OsascriptNotifier, RecordingNotifier
from homesentinel.secrets.memory import MemorySecretStore
from homesentinel.secrets.redact import Redactor
from homesentinel.timeutil import ManualClock
from homesentinel.version import __version__
from tests.service import listener_environ

SITE = '[site]\nsubnet = "10.77.0.0/24"\n[router]\nhost = "10.77.0.1"\n'
NOW = 1_792_332_180_000


class Home:
    def __init__(self, root: Path) -> None:
        self.user = root / "user"
        self.path = root / "hs"
        self.user.mkdir()
        self.path.mkdir(mode=0o700)
        self.settings = self.path / "settings.toml"
        self.settings.write_text(SITE)
        self.settings.chmod(0o600)
        self.database = self.path / "data" / "homesentinel.db"
        self.listeners = listener_environ()
        self.log = self.user / "Library/Logs/HomeSentinel-v2/homesentinel.log"

    @property
    def environ(self) -> dict[str, str]:
        return {
            "HOME": str(self.user),
            "HS_HOME": str(self.path),
            "PATH": os.environ["PATH"],
            **self.listeners,
        }

    def options(self, **more: Any) -> Options:
        values: dict[str, Any] = {
            "environ": self.environ,
            "adapters": "fake",
            "clock": ManualClock(NOW),
            "notifier": RecordingNotifier(),
        }
        return Options(**(values | more))

    def rows(self, query: str) -> list[tuple[Any, ...]]:
        with closing(open_read_only(self.database)) as conn:
            return [tuple(row) for row in conn.execute(query)]

    def json(self, name: str) -> dict[str, Any]:
        value: dict[str, Any] = json.loads((self.path / "run" / name).read_text())
        return value


@pytest.fixture
def home(tmp_path: Path) -> Home:
    return Home(tmp_path)


def command(*arguments: str) -> list[str]:
    return [sys.executable, "-m", "homesentinel", "serve", *arguments]


@pytest.fixture
def start(home: Home) -> Iterator[Any]:
    processes: list[subprocess.Popen[str]] = []

    def start(*arguments: str) -> subprocess.Popen[str]:
        process = subprocess.Popen(
            command(*(arguments or ("--adapters", "fake"))),
            env=home.environ,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        processes.append(process)
        return process

    yield start
    for process in processes:
        process.kill()
        process.communicate()


def wait_for_log(home: Home, text: str, process: subprocess.Popen[str]) -> None:
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        if home.log.exists() and text in home.log.read_text():
            return
        assert process.poll() is None, process.communicate()[1]
        time.sleep(0.05)
    pytest.fail(f"no {text!r} in the log")


def serve(home: Home, *arguments: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        command(*arguments), env=home.environ, capture_output=True, text=True, timeout=30
    )


@pytest.mark.at("AT-PLAT-02", "AT-PLAT-41")
def test_a_second_start_is_refused_and_sigterm_stops_cleanly(home: Home, start: Any) -> None:
    first = start()
    wait_for_log(home, "service_running", first)
    assert lockfile.lock_path(home.path).read_text() == f"{first.pid}\n"
    counted = home.json("crash-counter.json")

    for _ in range(4):  # which must not count as crashes
        second = serve(home, "--adapters", "fake")
        assert second.returncode == 75
        assert "another instance is running" in second.stderr
    assert home.json("crash-counter.json") == counted
    assert not lockfile.refusal_path(home.path).exists()

    first.send_signal(signal.SIGHUP)
    wait_for_log(home, "tokens_reloaded", first)
    started = time.monotonic()
    first.send_signal(signal.SIGTERM)
    assert first.wait(timeout=10) == 0
    assert time.monotonic() - started < 10
    assert home.json("crash-counter.json") == {"starts": []}
    assert [row[0] for row in home.rows("SELECT type FROM events ORDER BY id")] == [
        "system.started",
        "system.stopping",
    ]
    for path in (home.path / "data", home.path / "run", home.path / "backups"):
        assert stat.S_IMODE(path.stat().st_mode) == 0o700
    assert stat.S_IMODE(home.database.stat().st_mode) == 0o600
    third = start()  # the lock is free again
    wait_for_log(home, f"service_running version={__version__} pid={third.pid}", third)
    third.send_signal(signal.SIGINT)
    assert third.wait(timeout=10) == 0


@pytest.mark.at("AT-PLAT-41")
async def test_at_plat_41_committed_writes_survive_a_shutdown_during_a_batch(home: Home) -> None:
    lifecycle = Lifecycle(home.options(), Redactor())
    assert await lifecycle.startup()
    writer = lifecycle.context.writer
    assert writer is not None

    def insert(conn: sqlite3.Connection) -> Any:
        time.sleep(0.01)
        conn.execute("INSERT INTO job_runs (job, started_at, status) VALUES ('batch', 1, 'ok')")
        return WriteResult(None)

    futures = [writer.submit(insert) for _ in range(50)]
    await lifecycle.shutdown("SIGTERM")
    committed = sum(1 for future in futures if future.done() and future.exception() is None)
    assert committed == 50
    assert home.rows("SELECT COUNT(*) FROM job_runs WHERE job = 'batch'") == [(50,)]
    assert lifecycle.context.state is ServiceState.STOPPED


@pytest.mark.at("AT-PLAT-03")
def test_at_plat_03_a_corrupted_database_is_refused(home: Home) -> None:
    home.database.parent.mkdir()
    home.database.write_bytes(b"this is not a database" * 500)
    done = serve(home, "--adapters", "fake")
    assert done.returncode == 70
    assert "hs restore" in done.stderr
    note = home.json("startup-refused.json")
    assert note["reason"] == "integrity_failure"
    assert "hs restore" in note["hint"]
    assert "notification_requested" in home.log.read_text()


@pytest.mark.at("AT-PLAT-86")
@pytest.mark.parametrize(
    ("settings", "missing"),
    [
        ('[router]\nhost = "10.77.0.1"\n', ["site.subnet"]),
        ('[site]\nsubnet = "10.77.0.0/24"\n', ["router.host"]),
        ("", ["site.subnet", "router.host"]),
    ],
)
def test_at_plat_86_a_missing_required_key(home: Home, settings: str, missing: list[str]) -> None:
    home.settings.write_text(settings)
    done = serve(home)  # the real adapters: it stops before it would use any
    assert done.returncode == 78
    for key in missing:
        assert f"{key} is not set; add it to {home.settings}" in done.stderr
    assert not home.database.exists()


@pytest.mark.at("AT-PLAT-32")
def test_at_plat_32_the_service_refuses_another_python(home: Home) -> None:
    shim = (
        "import runpy, sys; sys.argv = ['homesentinel', 'serve'];"
        " sys.version_info = (3, 11, 0, 'final', 0);"
        " runpy.run_module('homesentinel', run_name='__main__')"
    )
    done = subprocess.run(
        [sys.executable, "-c", shim], env=home.environ, capture_output=True, text=True, timeout=30
    )
    assert done.returncode == 1
    assert "needs Python 3.12" in done.stderr


@pytest.mark.parametrize("hs_home", [None, "default"])
def test_fake_mode_refuses_the_default_home(home: Home, hs_home: str | None) -> None:
    default = home.user / "Library/Application Support/HomeSentinel-v2"
    environ = home.environ
    del environ["HS_HOME"]
    if hs_home:
        environ["HS_HOME"] = str(default)
    done = subprocess.run(
        command("--adapters", "fake"), env=environ, capture_output=True, text=True, timeout=30
    )
    assert done.returncode == 78
    assert "set HS_HOME" in done.stderr
    assert not default.exists()


class Crash(RuntimeError):
    pass


async def crash(context: Context) -> Sequence[Any]:
    raise Crash


@pytest.mark.at("AT-PLAT-39")
async def test_at_plat_39_the_fourth_start_holds(home: Home) -> None:
    clock, notifier = ManualClock(NOW), RecordingNotifier()
    options = home.options(clock=clock, notifier=notifier, hooks=Hooks(build_adapters=crash))
    for _ in range(3):
        with pytest.raises(Crash):
            await run_service(options, Redactor())
        clock.advance(30_000)
    assert not notifier.sent

    assert await run_service(options, Redactor()) == 0
    assert home.json("startup-refused.json")["reason"] == "crash_loop"
    assert len(notifier.sent) == 1
    clock.advance(3_600_000)  # the hold stays, also after the window
    assert await run_service(options, Redactor()) == 0

    lockfile.clear_hold(home.path)  # what `hs service start` does
    assert not lockfile.refusal_path(home.path).exists()
    lifecycle = Lifecycle(home.options(clock=clock), Redactor())
    assert await lifecycle.startup()
    await lifecycle.shutdown("SIGTERM")


@pytest.mark.at("AT-PLAT-39")
def test_at_plat_39_the_held_service_exits_0(home: Home) -> None:
    (home.path / "run").mkdir()
    now = time.time_ns() // 1_000_000
    counter = lockfile.counter_path(home.path)
    counter.write_text(json.dumps({"starts": [now - 90_000, now - 60_000, now - 30_000]}))
    done = serve(home, "--adapters", "fake")
    assert done.returncode == 0
    assert home.json("startup-refused.json")["reason"] == "crash_loop"
    assert not home.database.exists()


def test_old_crashes_do_not_count(tmp_path: Path) -> None:
    (tmp_path / "run").mkdir()
    for at in (0, 1, 2):
        lockfile.record_start(tmp_path, at)
    assert lockfile.record_start(tmp_path, lockfile.WINDOW_MS + 2) == 1


def old_database(home: Home, folder: Path) -> Path:
    """A database at version 1, and a migrations folder with one more file."""
    folder.mkdir()
    (folder / "0001_init.sql").write_bytes((MIGRATIONS_DIR / "0001_init.sql").read_bytes())
    home.database.parent.mkdir()
    with closing(open_read_write(home.database)) as conn:
        migrate(conn, home.path / "backups", migrations_dir=folder)
    (folder / "0002_more.sql").write_text("CREATE TABLE more (n INTEGER);\n")
    return folder


@pytest.mark.at("AT-PLAT-84")
async def test_at_plat_84_startup_backs_up_before_migrating(home: Home, tmp_path: Path) -> None:
    migrations = old_database(home, tmp_path / "migrations")
    lifecycle = Lifecycle(home.options(migrations_dir=migrations), Redactor())
    assert await lifecycle.startup()
    await lifecycle.shutdown("SIGTERM")
    [backup] = (home.path / "backups").iterdir()
    assert backup.name.startswith("pre-upgrade-1-2-")
    assert stat.S_IMODE(backup.stat().st_mode) == 0o600
    with closing(open_read_only(backup)) as conn:
        assert conn.execute("SELECT MAX(version) FROM schema_migrations").fetchone()[0] == 1
    assert home.rows("SELECT MAX(version) FROM schema_migrations") == [(2,)]


@pytest.mark.at("AT-PLAT-84")
async def test_at_plat_84_a_changed_checksum_refuses(home: Home, tmp_path: Path) -> None:
    migrations = old_database(home, tmp_path / "migrations")
    with (migrations / "0001_init.sql").open("a") as file:
        file.write("-- changed\n")
    with pytest.raises(StartupError) as refused:
        await Lifecycle(home.options(migrations_dir=migrations), Redactor()).startup()
    assert refused.value.exit_code == 70
    assert home.rows("SELECT MAX(version) FROM schema_migrations") == [(1,)]
    lockfile.InstanceLock(lockfile.lock_path(home.path)).acquire()  # it is free again


def prepared(home: Home, *statements: str) -> None:
    home.database.parent.mkdir()
    with closing(open_read_write(home.database)) as conn:
        migrate(conn, home.path / "backups")
        for statement in statements:
            conn.execute(statement)


async def test_database_overrides_are_applied_after_the_migrations(home: Home) -> None:
    prepared(home, "INSERT INTO settings VALUES ('runtime.mode', '\"primary\"', 1, 'test')")
    lifecycle = Lifecycle(home.options(), Redactor())
    assert await lifecycle.startup()
    assert lifecycle.context.loaded is not None
    assert lifecycle.context.loaded.settings.runtime.mode == "primary"
    await lifecycle.shutdown("SIGTERM")


async def test_secret_status_follows_existence_only(home: Home) -> None:
    rows = [
        ("router/password", "router", "password", "verified"),
        ("router/ssh_password", "router", "ssh_password", "present"),
        ("deco/password", "deco", "password", "missing"),
        ("hiboost/password", "hiboost", "password", "present"),
        ("alarmcom/password", "alarmcom", "password", "present"),
    ]
    prepared(
        home,
        *(
            "INSERT INTO secret_refs (name, integration, field, status, source)"  # noqa: S608
            f" VALUES ('{name}', '{integration}', '{field}', '{status}', 'owner')"
            for name, integration, field, status in rows
        ),
    )
    read: list[str] = []
    store = MemorySecretStore(
        {"router/password": "x", "deco/password": "y", "alarmcom/password": "z"},
        on_read=lambda name, value: read.append(name),
    )
    lifecycle = Lifecycle(home.options(secret_store=store), Redactor())
    assert await lifecycle.startup()
    missing = lifecycle.context.missing_secrets
    await lifecycle.shutdown("SIGTERM")
    assert read == []
    assert dict(home.rows("SELECT name, status FROM secret_refs")) == {
        "router/password": "verified",
        "router/ssh_password": "missing",
        "deco/password": "present",
        "hiboost/password": "dormant",
        "alarmcom/password": "dormant",
    }
    assert "router/ssh_password" in missing
    assert not {"hiboost/password", "alarmcom/password", "alarmcom/twofa_cookie"} & missing


async def test_hooks_run_in_order_and_a_broken_audit_chain_does_not_block(home: Home) -> None:
    calls: list[str] = []

    class Part:
        def __init__(self, name: str) -> None:
            self.name = name

        async def close(self) -> None:
            calls.append(f"close {self.name}")

    def audit(conn: sqlite3.Connection) -> bool:
        calls.append("audit")
        return False

    async def adapters(context: Context) -> Sequence[Part]:
        calls.append(f"adapters {context.state}")
        return [Part("adapters")]

    async def listeners(context: Context) -> Part:
        calls.append(f"listeners {context.state}")
        return Part("listeners")

    hooks = Hooks(verify_audit=audit, build_adapters=adapters, start_listeners=listeners)
    lifecycle = Lifecycle(home.options(hooks=hooks), Redactor())
    assert await lifecycle.startup()
    assert lifecycle.context.scheduler is not None
    assert lifecycle.context.scheduler.job_ids == [
        "db.checkpoint",
        "security.posture_check",
        "audit.anchor",
    ]
    await lifecycle.shutdown("SIGTERM")
    assert calls == [
        "audit",
        "adapters starting",
        "listeners starting",
        "close listeners",
        "close adapters",
    ]
    assert home.rows("SELECT type FROM alerts") == [("audit_chain_broken",)]


async def test_a_port_in_use_stops_with_70(home: Home) -> None:
    async def busy(context: Context) -> None:
        raise OSError(48, "Address already in use")

    with pytest.raises(StartupError) as stopped:
        await Lifecycle(home.options(hooks=Hooks(start_listeners=busy)), Redactor()).startup()
    assert stopped.value.exit_code == 70


async def test_an_unusable_home_stops_with_73(home: Home) -> None:
    (home.path / "data").write_text("a file where a folder belongs")
    with pytest.raises(StartupError) as stopped:
        await Lifecycle(home.options(), Redactor()).startup()
    assert stopped.value.exit_code == 73


async def test_the_posture_check_runs_at_startup_and_the_checkpoint_works(home: Home) -> None:
    port = home.listeners["HS__SERVER__PORT"]

    async def funnel(arguments: Sequence[str]) -> str:
        site = {"Handlers": {"/": {"Proxy": f"http://127.0.0.1:{port}"}}}
        return json.dumps({"Web": {"a:443": site}, "AllowFunnel": {"a:443": True}})

    clock = ManualClock(NOW)
    lifecycle = Lifecycle(home.options(clock=clock, tailscale=funnel), Redactor())
    assert await lifecycle.startup()
    scheduler = lifecycle.context.scheduler
    assert scheduler is not None
    await scheduler.tick()
    await scheduler.wait_idle()  # the catch-up runs; audit.anchor has only 10 s of this clock
    clock.advance(10_000)
    await scheduler.tick()
    await scheduler.wait_idle()
    await lifecycle.shutdown("SIGTERM")
    assert home.rows("SELECT job, status FROM job_runs ORDER BY job") == [
        ("audit.anchor", "ok"),
        ("db.checkpoint", "ok"),
        ("security.posture_check", "ok"),
    ]
    assert home.rows("SELECT type, severity FROM alerts") == [("funnel_detected", "critical")]


async def test_osascript_gets_the_texts_as_arguments(tmp_path: Path) -> None:
    program, seen = tmp_path / "osascript", tmp_path / "seen"
    program.write_text(f'#!/bin/sh\nprintf "%s\\n" "$@" > "{seen}"\n')
    program.chmod(0o700)
    await OsascriptNotifier(str(program)).notify('a "title"', "a message")
    lines = seen.read_text().splitlines()
    assert lines[-2:] == ['a "title"', "a message"]
    assert 'a "title"' not in "".join(lines[:-2])
    await OsascriptNotifier(str(tmp_path / "absent")).notify("t", "m")  # does not raise
    await asyncio.sleep(0)


async def test_only_our_own_backups_are_narrowed(home: Home, tmp_path: Path) -> None:
    folder, outside = tmp_path / "elsewhere", tmp_path / "outside.json"
    folder.mkdir()
    folder.chmod(0o755)
    ours = [
        folder / "pre-upgrade-1-2-20261018T140300.000Z.db",
        folder / "pre-cutover-20261018T140300Z.manifest.json",
    ]
    others = [folder / "notes.txt", folder / "inventory.json", folder / "photos.db", outside]
    for path in ours + others:
        path.write_text("x")
        path.chmod(0o644)
    (folder / "pre-cutover-20261018T140301Z.manifest.json").symlink_to(outside)
    home.settings.write_text(f'{SITE}[backup]\ndir = "{folder}"\n')
    lifecycle = Lifecycle(home.options(), Redactor())
    assert await lifecycle.startup()
    await lifecycle.shutdown("SIGTERM")
    assert stat.S_IMODE(folder.stat().st_mode) == 0o755
    assert {stat.S_IMODE(path.stat().st_mode) for path in ours} == {0o600}
    assert {stat.S_IMODE(path.stat().st_mode) for path in others} == {0o644}


@pytest.mark.parametrize("extra", ["", "[unknown]\nkey = 1\n"])
def test_fake_mode_from_the_file_leaves_the_default_home_alone(home: Home, extra: str) -> None:
    run = home.user / "Library/Application Support/HomeSentinel-v2/run"
    run.mkdir(parents=True)
    counter = run / "crash-counter.json"
    counter.write_text('{"starts": [1]}')
    home.settings.write_text(f'{SITE}[runtime]\nadapters = "fake"\n{extra}')
    environ = home.environ | {"HS_SETTINGS": str(home.settings)}
    del environ["HS_HOME"]
    done = subprocess.run(command(), env=environ, capture_output=True, text=True, timeout=30)
    assert done.returncode == 78
    assert "set HS_HOME" in done.stderr
    assert counter.read_text() == '{"starts": [1]}'
    assert list(run.iterdir()) == [counter]
    assert list(run.parent.iterdir()) == [run]


def crashed_twice(home: Home, now: int) -> None:
    (home.path / "run").mkdir(exist_ok=True)
    counter = lockfile.counter_path(home.path)
    counter.write_text(json.dumps({"starts": [now - 60_000, now - 30_000]}))


async def test_a_start_during_the_crash_count_of_another_is_no_crash(
    home: Home, monkeypatch: pytest.MonkeyPatch
) -> None:
    crashed_twice(home, NOW)
    record, codes = lockfile.record_start, []

    def contend() -> None:
        with pytest.raises(StartupError) as refused:
            asyncio.run(Lifecycle(home.options(), Redactor()).startup())
        codes.append(refused.value.exit_code)

    def record_start(folder: Path, now_ms: int) -> int:
        monkeypatch.setattr(lockfile, "record_start", record)
        thread = threading.Thread(target=contend)  # between the lock and the count
        thread.start()
        thread.join()
        return record(folder, now_ms)

    monkeypatch.setattr(lockfile, "record_start", record_start)
    first = Lifecycle(home.options(), Redactor())
    assert await first.startup()
    assert codes == [75]
    assert home.json("crash-counter.json") == {"starts": [NOW - 60_000, NOW - 30_000, NOW]}
    with pytest.raises(lockfile.AlreadyRunningError):
        lockfile.clear_hold(home.path, wait_s=0)
    await first.shutdown("SIGTERM")
    assert home.json("crash-counter.json") == {"starts": [NOW - 60_000, NOW - 30_000]}


def test_of_processes_that_start_together_one_runs(home: Home, tmp_path: Path) -> None:
    crashed_twice(home, time.time_ns() // 1_000_000)
    script = tmp_path / "together.py"
    script.write_text(
        "import sys, time\n"
        "from pathlib import Path\n"
        "import homesentinel.runtime.lifecycle\n"
        "from homesentinel.__main__ import main\n"
        "Path(sys.argv[1]).touch()\n"
        "while not Path(sys.argv[2]).exists(): time.sleep(0.001)\n"
        "sys.exit(main(['serve', '--adapters', 'fake']))\n"
    )
    go = tmp_path / "go"
    ready = [tmp_path / f"ready{n}" for n in range(5)]
    processes = [
        subprocess.Popen(
            [sys.executable, str(script), str(path), str(go)],
            env=home.environ,
            stderr=subprocess.DEVNULL,
        )
        for path in ready
    ]
    try:
        deadline = time.monotonic() + 30
        while not all(path.exists() for path in ready):
            assert time.monotonic() < deadline
            time.sleep(0.01)
        go.touch()
        while sum(process.poll() is None for process in processes) > 1:
            assert time.monotonic() < deadline
            time.sleep(0.01)
        [winner] = [process for process in processes if process.poll() is None]
        wait_for_log(home, f"pid={winner.pid}", winner)  # type: ignore[arg-type]
        assert {process.poll() for process in processes} == {None, 75}
        assert len(home.json("crash-counter.json")["starts"]) == 3
        assert not lockfile.refusal_path(home.path).exists()
        winner.send_signal(signal.SIGTERM)
        assert winner.wait(timeout=10) == 0
        assert len(home.json("crash-counter.json")["starts"]) == 2
    finally:
        for process in processes:
            process.kill()
            process.wait()


async def test_a_write_that_outlives_the_shutdown_makes_it_unclean(home: Home) -> None:
    lifecycle = Lifecycle(home.options(shutdown_limit_s=1.0), Redactor())
    assert await lifecycle.startup()
    writer = lifecycle.context.writer
    assert writer is not None
    started, release = threading.Event(), threading.Event()

    def slow(conn: sqlite3.Connection) -> WriteResult[None]:
        started.set()
        release.wait(20)
        return WriteResult(None)

    try:
        writer.submit(slow)
        assert await asyncio.to_thread(started.wait, 5)
        began = time.monotonic()
        await lifecycle.shutdown("SIGTERM")
        assert time.monotonic() - began < 1.5
        assert not lifecycle.clean
        assert lifecycle.context.state is ServiceState.STOPPING
        assert home.json("crash-counter.json") == {"starts": [NOW]}
        with pytest.raises(lockfile.AlreadyRunningError):
            lockfile.InstanceLock(lockfile.lock_path(home.path)).acquire()
    finally:
        release.set()
        await asyncio.to_thread(writer.drain)


SLOW_START = """
import asyncio, sys, time
from homesentinel.runtime.lifecycle import Hooks, Options, run_service
from homesentinel.secrets.redact import Redactor

def verify_audit(conn):
    print("checking", flush=True)
    time.sleep(float(sys.argv[1]))
    return True

async def build_adapters(context):
    print("built", flush=True)
    return ()

hooks = Hooks(verify_audit=verify_audit, build_adapters=build_adapters)
options = Options(adapters="fake", hooks=hooks, shutdown_limit_s=float(sys.argv[2]))
sys.exit(asyncio.run(run_service(options, Redactor())))
"""


@pytest.mark.parametrize(
    ("step_s", "limit_s", "code", "crashes"),
    [
        pytest.param("1", "9", 0, 0, id="stops at the next step"),
        pytest.param("60", "1", 1, 1, id="ends at the limit"),
    ],
)
def test_sigterm_during_a_slow_startup_step(
    home: Home, step_s: str, limit_s: str, code: int, crashes: int
) -> None:
    process = subprocess.Popen(
        [sys.executable, "-c", SLOW_START, step_s, limit_s],
        env=home.environ,
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        assert process.stdout is not None
        assert process.stdout.readline() == "checking\n"
        process.send_signal(signal.SIGTERM)
        assert process.wait(timeout=10) == code
        assert process.stdout.read() == ""  # no later step ran
        assert len(home.json("crash-counter.json")["starts"]) == crashes
    finally:
        process.kill()
        process.communicate()


@pytest.mark.parametrize("link", ["symlink_to", "hardlink_to"])
async def test_a_linked_lock_file_is_refused(home: Home, tmp_path: Path, link: str) -> None:
    document = tmp_path / "document"
    document.write_text("precious")
    (home.path / "run").mkdir()
    getattr(lockfile.lock_path(home.path), link)(document)
    with pytest.raises(StartupError) as refused:
        await Lifecycle(home.options(), Redactor()).startup()
    assert refused.value.exit_code == 73
    assert document.read_text() == "precious"


def test_a_linked_run_file_is_replaced_and_not_followed(tmp_path: Path) -> None:
    document = tmp_path / "document"
    document.write_text("precious")
    (tmp_path / "run").mkdir()
    lockfile.counter_path(tmp_path).symlink_to(document)
    lockfile.record_start(tmp_path, NOW)
    assert document.read_text() == "precious"
    assert not lockfile.counter_path(tmp_path).is_symlink()
    assert [path.name for path in (tmp_path / "run").iterdir()] == ["crash-counter.json"]


def failing_write(broken: str) -> Any:
    write = lockfile._write_json

    def write_json(path: Path, value: object) -> None:
        if path.name == broken:
            raise PermissionError(13, "Permission denied", str(path))
        write(path, value)

    return write_json


async def test_a_hold_is_honored_when_the_counter_cannot_be_written(
    home: Home, monkeypatch: pytest.MonkeyPatch
) -> None:
    (home.path / "run").mkdir()
    lockfile.write_refusal(home.path, lockfile.CRASH_LOOP, NOW, "")
    monkeypatch.setattr(lockfile, "_write_json", failing_write("crash-counter.json"))
    assert not await Lifecycle(home.options(), Redactor()).startup()
    assert not home.database.exists()


@pytest.mark.parametrize("broken", ["crash-counter.json", "startup-refused.json"])
async def test_no_start_without_a_working_crash_guard(
    home: Home, monkeypatch: pytest.MonkeyPatch, broken: str
) -> None:
    crashed_twice(home, NOW)
    lockfile.record_start(home.path, NOW - 1)
    monkeypatch.setattr(lockfile, "_write_json", failing_write(broken))
    with pytest.raises(StartupError) as refused:
        await Lifecycle(home.options(), Redactor()).startup()
    assert refused.value.exit_code == 73
    assert not home.database.exists()
