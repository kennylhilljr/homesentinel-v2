"""Startup, shutdown and ``python -m homesentinel serve`` (spec 3.2 and 3.6)."""

import asyncio
import json
import os
import signal
import sqlite3
import stat
import subprocess
import sys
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
        self.log = self.user / "Library/Logs/HomeSentinel-v2/homesentinel.log"

    @property
    def environ(self) -> dict[str, str]:
        return {"HOME": str(self.user), "HS_HOME": str(self.path), "PATH": os.environ["PATH"]}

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
    wait_for_log(home, "sighup_ignored", first)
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
    assert not lockfile.is_locked(lockfile.lock_path(home.path))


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
    assert lifecycle.context.scheduler.job_ids == ["db.checkpoint", "security.posture_check"]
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
    async def funnel(arguments: Sequence[str]) -> str:
        site = {"Handlers": {"/": {"Proxy": "http://127.0.0.1:8766"}}}
        return json.dumps({"Web": {"a:443": site}, "AllowFunnel": {"a:443": True}})

    clock = ManualClock(NOW)
    lifecycle = Lifecycle(home.options(clock=clock, tailscale=funnel), Redactor())
    assert await lifecycle.startup()
    scheduler = lifecycle.context.scheduler
    assert scheduler is not None
    clock.advance(10_000)
    await scheduler.tick()
    await scheduler.wait_idle()
    await lifecycle.shutdown("SIGTERM")
    assert home.rows("SELECT job, status FROM job_runs ORDER BY job") == [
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


async def test_an_external_backup_folder_is_left_alone(home: Home, tmp_path: Path) -> None:
    folder = tmp_path / "elsewhere"
    folder.mkdir()
    folder.chmod(0o755)
    other, backup = folder / "notes.txt", folder / "old.db"
    for path in (other, backup):
        path.write_text("x")
        path.chmod(0o644)
    home.settings.write_text(f'{SITE}[backup]\ndir = "{folder}"\n')
    lifecycle = Lifecycle(home.options(), Redactor())
    assert await lifecycle.startup()
    await lifecycle.shutdown("SIGTERM")
    modes = [stat.S_IMODE(path.stat().st_mode) for path in (folder, other, backup)]
    assert modes == [0o755, 0o644, 0o600]
