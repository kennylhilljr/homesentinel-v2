"""The startup and shutdown sequences of the service (spec 3.2 and 3.6).

The parts that later units build are the fields of ``Hooks``: the audit check (M0-12), the
adapters (M0-09) and the listeners (M0-10). ``Lifecycle`` logs; it does not set up logging.
"""

import asyncio
import logging
import os
import signal
import sqlite3
import stat
import sys
import threading
from collections.abc import Awaitable, Callable, Mapping, Sequence
from contextlib import closing
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Protocol

from homesentinel.config.loader import (
    ConfigError,
    LoadedSettings,
    check_fake_adapters_home,
    hs_home,
    load_settings,
)
from homesentinel.db.connection import ReadPool, open_read_write
from homesentinel.db.migrate import MIGRATIONS_DIR, MigrationError, migrate
from homesentinel.db.repos.alerts import raise_alert
from homesentinel.db.repos.secret_refs import Presence, update_presence
from homesentinel.db.repos.settings import read_overrides
from homesentinel.db.writer import PendingEvent, Publish, WriteOp, Writer, WriteResult
from homesentinel.runtime import lockfile
from homesentinel.runtime.jobs import TailscaleRunner, no_tailscale, register_jobs, run_tailscale
from homesentinel.runtime.logging import set_level
from homesentinel.runtime.notify import Notifier, OsascriptNotifier, RecordingNotifier
from homesentinel.runtime.scheduler import Scheduler, time_zone
from homesentinel.secrets.keychain import KeychainSecretStore
from homesentinel.secrets.memory import MemorySecretStore
from homesentinel.secrets.names import KEYCHAIN_ITEMS, KEYCHAIN_SERVICE, KeychainItem
from homesentinel.secrets.redact import Redactor
from homesentinel.secrets.store import SecretStore, SecretStoreError
from homesentinel.timeutil import SYSTEM_CLOCK, Clock
from homesentinel.version import __version__

EXIT_OK = 0
EXIT_SOFTWARE = 70
EXIT_CANTCREAT = 73
EXIT_TEMPFAIL = 75
EXIT_CONFIG = 78

# Shutdown: the budgets add up to less than SHUTDOWN_LIMIT_S.
SHUTDOWN_LIMIT_S = 9.8
_JOBS_GRACE_S = 4.0
_STREAMS_S = 1.0
_DRAIN_S = 3.0
_ADAPTERS_S = 0.5

RESTORE_HINT = (
    "restore a backup with `hs restore <file>`; the backups are in the backups folder of HS_HOME"
)
_SUBFOLDERS = ("data", "data/oui", "data/archive", "migration", "releases", "run")

_log = logging.getLogger(__name__)


class ServiceState(StrEnum):
    STARTING = "starting"
    RUNNING = "running"
    STOPPING = "stopping"
    STOPPED = "stopped"


class StartupError(Exception):
    """Startup stops with this exit code. The messages hold no secret."""

    def __init__(self, exit_code: int, *messages: str) -> None:
        super().__init__("\n".join(messages))
        self.exit_code = exit_code


class Closable(Protocol):
    async def close(self) -> None: ...


@dataclass
class Context:
    """What the hooks get, filled step by step."""

    home: Path
    clock: Clock
    redactor: Redactor
    scenario: str | None
    state: ServiceState = ServiceState.STARTING
    loaded: LoadedSettings | None = None
    writer: Writer | None = None
    reads: ReadPool | None = None
    secrets: SecretStore | None = None
    scheduler: Scheduler | None = None
    schema_version: int = 0
    missing_secrets: frozenset[str] = frozenset()  # names of items, never values


def _no_audit_check(conn: sqlite3.Connection) -> bool:
    return True


async def _no_adapters(context: Context) -> Sequence[Closable]:
    return ()


async def _no_listeners(context: Context) -> Closable | None:
    return None


async def _no_token_reload(context: Context) -> None:
    _log.info("sighup_ignored")


@dataclass(frozen=True)
class Hooks:
    """The steps that later units fill.

    ``verify_audit`` returns False when the chain of the last entries is broken (step 7).
    ``build_adapters`` builds them and restores their state, without network calls (step 10).
    ``start_listeners`` raises ``OSError`` when a port is in use (step 11); closing what it
    returns also closes the event streams. ``reload_tokens`` runs on SIGHUP.
    """

    verify_audit: Callable[[sqlite3.Connection], bool] = _no_audit_check
    build_adapters: Callable[[Context], Awaitable[Sequence[Closable]]] = _no_adapters
    start_listeners: Callable[[Context], Awaitable[Closable | None]] = _no_listeners
    reload_tokens: Callable[[Context], Awaitable[None]] = _no_token_reload
    publish: Publish | None = None


@dataclass(frozen=True, kw_only=True)
class Options:
    """What the command line, or a test, chooses. ``None`` means: decide from the settings."""

    environ: Mapping[str, str] = field(default_factory=lambda: dict(os.environ))
    adapters: str | None = None
    scenario: str | None = None
    hooks: Hooks = field(default_factory=Hooks)
    clock: Clock = SYSTEM_CLOCK
    migrations_dir: Path = MIGRATIONS_DIR
    notifier: Notifier | None = None
    secret_store: SecretStore | None = None
    tailscale: TailscaleRunner | None = None


def _say(message: str) -> None:
    """Tell launchd's error log, and the log file, why the service does not start."""
    _log.error("%s", message)
    print(f"homesentinel: {message}", file=sys.stderr, flush=True)


class Lifecycle:
    """One start and one shutdown of the service."""

    def __init__(self, options: Options, redactor: Redactor) -> None:
        self._options = options
        environ = dict(options.environ)
        if options.adapters is not None:
            environ["HS__RUNTIME__ADAPTERS"] = f'"{options.adapters}"'
        self._environ = environ
        self.context = Context(
            home=hs_home(environ),
            clock=options.clock,
            redactor=redactor,
            scenario=options.scenario,
        )
        self._lock = lockfile.InstanceLock(lockfile.lock_path(self.context.home))
        self._started_ms: int | None = None
        self._adapters: Sequence[Closable] = ()
        self._listeners: Closable | None = None

    async def startup(self) -> bool:
        """Run steps 0 to 13. Returns False when the start is held, to exit with 0.

        Raises ``StartupError``. Everything opened is closed again before anything is raised.
        """
        try:
            return await self._startup()
        except BaseException:
            await self._release()
            self._lock.release()
            raise

    async def _startup(self) -> bool:
        context = self.context
        os.umask(0o077)
        # Before anything is written: fake mode never touches the real HS_HOME.
        self._check_fake_home(self._chosen_adapters())

        if not await self._guard_crash_loop():  # step 0
            return False
        loaded = self._load({})  # step 1
        self._check_fake_home(loaded.settings.runtime.adapters)
        self._prepare_folders(loaded)  # step 2
        self._acquire_lock()  # step 3
        loaded, audit_ok = await self._open_database(loaded)  # steps 4 to 7
        context.loaded = loaded
        set_level(loaded.settings.server.log_level)
        await self._start_writer(loaded)  # step 8
        assert context.writer is not None  # noqa: S101  (started above)
        if not audit_ok:
            await context.writer.write(
                raise_alert(
                    type="audit_chain_broken",
                    severity="critical",
                    dedupe_key="audit_chain_broken:audit_log",
                    title="The audit log chain is broken",
                    clock=context.clock,
                )
            )
        await self._resolve_secrets(loaded)  # step 9
        self._adapters = await self._options.hooks.build_adapters(context)  # step 10
        try:
            self._listeners = await self._options.hooks.start_listeners(context)  # step 11
        except OSError as error:
            raise StartupError(
                EXIT_SOFTWARE, f"cannot start the listeners: {error.strerror}"
            ) from error
        await self._start_scheduler(loaded)  # step 12
        context.state = ServiceState.RUNNING  # step 13
        lockfile.remove_refusal(context.home)
        await context.writer.write(
            self._event(
                "system.started",
                version=__version__,
                mode=loaded.settings.runtime.mode,
                schema_version=context.schema_version,
            )
        )
        _log.info("service_running version=%s pid=%d", __version__, os.getpid())
        return True

    async def shutdown(self, reason: str) -> None:
        """Stop within the limit (spec 3.6) and record a clean shutdown."""
        context = self.context
        context.state = ServiceState.STOPPING
        _log.info("service_stopping reason=%s", reason)
        if context.writer is not None:
            try:
                await asyncio.wait_for(
                    context.writer.write(self._event("system.stopping", reason=reason)), 0.5
                )
            except Exception as error:
                _log.warning("stopping_event_not_stored error=%s", type(error).__name__)
        await self._release()
        if self._started_ms is not None:
            lockfile.record_clean_shutdown(context.home, self._started_ms)
        self._lock.release()
        context.state = ServiceState.STOPPED
        _log.info("service_stopped")

    async def _release(self) -> None:
        """Close whatever is open, in the order of spec 3.6 steps 2 to 5."""
        context = self.context
        if context.scheduler is not None:
            await context.scheduler.stop(_JOBS_GRACE_S)
            context.scheduler = None
        if self._listeners is not None:
            await self._close([self._listeners], _STREAMS_S)
            self._listeners = None
        if context.writer is not None:
            if not await asyncio.to_thread(context.writer.drain, _DRAIN_S):
                _log.warning("writer_not_drained")
            context.writer = None
        if context.reads is not None:
            context.reads.close()
            context.reads = None
        await self._close(self._adapters, _ADAPTERS_S)
        self._adapters = ()

    async def _close(self, parts: Sequence[Closable], timeout_s: float) -> None:
        if not parts:
            return
        tasks = [asyncio.ensure_future(part.close()) for part in parts]
        done, left = await asyncio.wait(tasks, timeout=timeout_s)
        for task in left:
            task.cancel()
        for task in done:
            if task.exception() is not None:
                _log.warning("close_failed error=%s", type(task.exception()).__name__)

    def _check_fake_home(self, adapters: str) -> None:
        try:
            check_fake_adapters_home(adapters, self._environ)
        except ConfigError as error:
            raise StartupError(EXIT_CONFIG, *error.problems) from None

    def _chosen_adapters(self) -> str:
        """What the command line or the environment chose, before the settings are loaded."""
        return self._environ.get("HS__RUNTIME__ADAPTERS", "").strip("\"'")

    def _notifier(self) -> Notifier:
        if self._options.notifier is not None:
            return self._options.notifier
        loaded = self.context.loaded
        adapters = (
            loaded.settings.runtime.adapters if loaded is not None else self._chosen_adapters()
        )
        return RecordingNotifier() if adapters == "fake" else OsascriptNotifier()

    async def _guard_crash_loop(self) -> bool:
        home, now = self.context.home, self.context.clock.now_ms()
        try:
            (home / "run").mkdir(mode=0o700, parents=True, exist_ok=True)
            # A second start beside a running instance is no crash; step 3 refuses it.
            if lockfile.is_locked(lockfile.lock_path(home)):
                return True
            count = lockfile.record_start(home, now)
            self._started_ms = now
            held = lockfile.refusal_reason(home) == lockfile.CRASH_LOOP
            if not held and count < lockfile.HOLD_AT_START:
                return True
            hint = "start the service again with `hs service start`"
            if lockfile.refusal_reason(home) == "integrity_failure":
                hint += f"; the database failed its check before this: {RESTORE_HINT}"
            lockfile.write_refusal(home, lockfile.CRASH_LOOP, now, hint)
        except OSError as error:
            # Step 2 reports a folder that cannot be used.
            _log.warning("crash_counter_unavailable error=%s", error.strerror)
            return True
        _say("startup is held after repeated crashes; `hs service start` clears the hold")
        await self._notifier().notify(
            "HomeSentinel stopped", "It crashed repeatedly. Start it with: hs service start"
        )
        return False

    def _load(self, overrides: Mapping[str, object]) -> LoadedSettings:
        try:
            return load_settings(environ=self._environ, database=overrides, for_serve=True)
        except ConfigError as error:
            raise StartupError(EXIT_CONFIG, *error.problems) from None

    def _prepare_folders(self, loaded: LoadedSettings) -> None:
        """Create the folders of ``HS_HOME`` and narrow their modes (spec 8.8)."""
        home = self.context.home
        folders = [home, *(home / name for name in _SUBFOLDERS)]
        backups = Path(loaded.settings.backup.dir)
        try:
            # A backup folder that the owner keeps elsewhere keeps the mode it has.
            if backups.is_relative_to(home):
                folders.append(backups)
            else:
                backups.mkdir(mode=0o700, parents=True, exist_ok=True)
            for folder in folders:
                folder.mkdir(mode=0o700, parents=True, exist_ok=True)
                mode = stat.S_IMODE(folder.stat().st_mode)
                if mode & 0o077:
                    _log.warning("folder_mode_narrowed folder=%s", folder)
                    folder.chmod(0o700)
            database = home / "data" / "homesentinel.db"
            files = [database, Path(f"{database}-wal"), Path(f"{database}-shm")]
            # Only backups and manifests: the folder may hold other files of the owner.
            files.extend(path for path in backups.iterdir() if path.suffix in (".db", ".json"))
            for path in files:
                if path.is_file() and stat.S_IMODE(path.stat().st_mode) & 0o177:
                    _log.warning("file_mode_narrowed file=%s", path.name)
                    path.chmod(0o600)
            if loaded.path.is_file() and stat.S_IMODE(loaded.path.stat().st_mode) & 0o177:
                _log.warning("settings_file_mode_is_wider_than_0600")
        except OSError as error:
            raise StartupError(
                EXIT_CANTCREAT, f"cannot prepare {error.filename}: {error.strerror}"
            ) from error

    def _acquire_lock(self) -> None:
        try:
            self._lock.acquire()
        except lockfile.AlreadyRunningError as error:
            # It lost a race for the lock after step 0, so it was no start of the service.
            if self._started_ms is not None:
                lockfile.record_clean_shutdown(self.context.home, self._started_ms)
            raise StartupError(EXIT_TEMPFAIL, str(error)) from None
        except OSError as error:
            raise StartupError(
                EXIT_CANTCREAT, f"cannot use the lock file: {error.strerror}"
            ) from error

    async def _open_database(self, loaded: LoadedSettings) -> tuple[LoadedSettings, bool]:
        """Steps 4 to 7, on a connection that is closed before the writer opens its own."""
        path = self.context.home / "data" / "homesentinel.db"
        try:
            conn = open_read_write(path)
        except sqlite3.Error as error:
            await self._refuse_database(error)
        with closing(conn):
            try:
                problems = [row[0] for row in conn.execute("PRAGMA quick_check")]
            except sqlite3.Error as error:
                await self._refuse_database(error)
            if problems != ["ok"]:
                await self._refuse_database(None)
            try:
                if conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0]:  # step 5
                    _log.warning("wal_checkpoint_busy")
            except sqlite3.Error as error:
                _log.warning("wal_checkpoint_failed error=%s", type(error).__name__)
            try:
                result = migrate(  # step 6
                    conn,
                    Path(loaded.settings.backup.dir),
                    migrations_dir=self._options.migrations_dir,
                    clock=self.context.clock,
                )
            except MigrationError as error:
                raise StartupError(EXIT_SOFTWARE, str(error)) from error
            self.context.schema_version = result.to_version
            try:
                overrides = read_overrides(conn)
            except ValueError as error:
                raise StartupError(EXIT_CONFIG, str(error)) from None
            except sqlite3.Error as error:
                raise StartupError(EXIT_SOFTWARE, "cannot read the settings table") from error
            loaded = self._load(overrides)
            try:
                audit_ok = self._options.hooks.verify_audit(conn)  # step 7
            except Exception as error:
                _log.error("audit_check_failed", exc_info=error)
                audit_ok = False
        return loaded, audit_ok

    async def _refuse_database(self, error: sqlite3.Error | None) -> None:
        """Note why the database cannot be used, notify, and exit with 70 (step 4)."""
        damaged = not isinstance(error, sqlite3.OperationalError)
        reason = "integrity_failure" if damaged else "database_unavailable"
        what = "failed its integrity check" if damaged else "cannot be opened"
        try:
            lockfile.write_refusal(
                self.context.home, reason, self.context.clock.now_ms(), RESTORE_HINT
            )
        except OSError as failure:
            _log.warning("refusal_not_written error=%s", failure.strerror)
        await self._notifier().notify("HomeSentinel cannot start", f"The database {what}.")
        raise StartupError(EXIT_SOFTWARE, f"the database {what}; {RESTORE_HINT}") from error

    async def _start_writer(self, loaded: LoadedSettings) -> None:
        context = self.context
        path = context.home / "data" / "homesentinel.db"
        writer = Writer(path, publish=self._options.hooks.publish, redact=context.redactor.event)
        try:
            writer.start()
            context.writer = writer
            context.reads = ReadPool(path)
        except (sqlite3.Error, OSError, RuntimeError) as error:
            raise StartupError(EXIT_SOFTWARE, "cannot start the database writer") from error

    async def _resolve_secrets(self, loaded: LoadedSettings) -> None:
        """Look which items exist, without reading any (step 9)."""
        context, settings = self.context, loaded.settings
        assert context.writer is not None  # noqa: S101  (started in step 8)
        store = self._options.secret_store
        if store is None and settings.runtime.adapters == "fake":
            store = MemorySecretStore(on_read=context.redactor.register)
        elif store is None:
            store = KeychainSecretStore(KEYCHAIN_SERVICE, on_read=context.redactor.register)
        context.secrets = store
        enabled = {
            "deco": settings.deco.enabled,
            "hiboost": settings.integrations.hiboost.enabled,
        }

        def look(item: KeychainItem) -> Presence:
            if item.is_dormant(enabled=enabled.get(item.integration, True)):
                return Presence.DORMANT
            return Presence.PRESENT if store.exists(item.name) else Presence.MISSING

        found: dict[str, Presence] = {}
        failed: list[str] = []
        for name, item in KEYCHAIN_ITEMS.items():
            try:
                found[name] = await asyncio.to_thread(look, item)
            except SecretStoreError as error:
                _log.error("keychain_lookup_failed", exc_info=error)
                failed.append(name)
                break  # a locked Keychain would make every further item wait as long
        context.missing_secrets = frozenset(
            name for name, presence in found.items() if presence is Presence.MISSING
        )
        if context.missing_secrets:
            _log.warning("keychain_items_missing names=%s", sorted(context.missing_secrets))
        await context.writer.write(update_presence(found))
        if failed:
            await context.writer.write(
                raise_alert(
                    type="keychain_access_failed",
                    severity="critical",
                    dedupe_key="keychain_access_failed:keychain",
                    title="The Keychain cannot be read",
                    clock=context.clock,
                )
            )

    async def _start_scheduler(self, loaded: LoadedSettings) -> None:
        context, settings = self.context, loaded.settings
        assert context.writer is not None and context.reads is not None  # noqa: S101
        scheduler = Scheduler(
            clock=context.clock,
            writer=context.writer,
            reads=context.reads,
            zone=time_zone(settings.runtime.timezone),
        )
        fake = settings.runtime.adapters == "fake"
        register_jobs(
            scheduler,
            writer=context.writer,
            server=settings.server,
            clock=context.clock,
            tailscale=self._options.tailscale or (no_tailscale if fake else run_tailscale),
        )
        context.scheduler = scheduler
        await scheduler.start()

    def _event(self, kind: str, **payload: object) -> "WriteOp[None]":
        now = self.context.clock.now_ms()

        def op(conn: sqlite3.Connection) -> WriteResult[None]:
            event = PendingEvent(
                type=kind,
                occurred_at=now,
                severity="info",
                subject_kind="system",
                payload=payload,
            )
            return WriteResult(None, [event])

        return op


async def run_service(options: Options, redactor: Redactor) -> int:
    """Start, wait for SIGTERM or SIGINT, shut down, and return the exit code."""
    loop = asyncio.get_running_loop()
    stop: asyncio.Future[str] = loop.create_future()
    lifecycle = Lifecycle(options, redactor)
    reloads: set[asyncio.Future[None]] = set()
    watchdog = threading.Timer(SHUTDOWN_LIMIT_S, os._exit, (1,))
    watchdog.daemon = True

    def request_stop(reason: str) -> None:
        if not stop.done():
            # The last resort for a part that blocks the loop or never returns.
            watchdog.start()
            stop.set_result(reason)

    def request_reload() -> None:
        task = asyncio.ensure_future(options.hooks.reload_tokens(lifecycle.context))
        reloads.add(task)
        task.add_done_callback(reloads.discard)

    handled = (signal.SIGTERM, signal.SIGINT, signal.SIGHUP)
    for number in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(number, request_stop, number.name)
    loop.add_signal_handler(signal.SIGHUP, request_reload)
    # Once started, the watchdog is never cancelled: it also covers the end of the event loop,
    # which waits for tasks and worker threads. It is a daemon, so it keeps no process alive.
    try:
        if not await lifecycle.startup():
            return EXIT_OK
        await lifecycle.shutdown(await stop)
        return EXIT_OK
    except StartupError as error:
        for message in str(error).split("\n"):
            _say(message)
        return error.exit_code
    finally:
        for number in handled:
            loop.remove_signal_handler(number)
