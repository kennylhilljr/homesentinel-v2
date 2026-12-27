"""The startup and shutdown sequences of the service (spec 3.2 and 3.6).

The parts that a test can replace are the fields of ``Hooks``. ``Lifecycle`` logs; it does not set
up logging.
"""

import asyncio
import logging
import os
import re
import signal
import sqlite3
import stat
import sys
import threading
from collections.abc import Awaitable, Callable, Mapping, Sequence
from contextlib import closing
from dataclasses import dataclass, field
from enum import StrEnum
from functools import partial
from pathlib import Path
from typing import NoReturn, Protocol

from homesentinel.adapters.registry import build_registry
from homesentinel.adapters.runner import AdapterRunner
from homesentinel.api.auth import AuditFailure, AuthFailure, Tokens, failure_entry
from homesentinel.config.loader import (
    ConfigError,
    LoadedSettings,
    check_fake_adapters_home,
    chosen_adapters,
    hs_home,
    load_settings,
)
from homesentinel.config.schema import Settings
from homesentinel.db.connection import ReadPool, open_read_write
from homesentinel.db.migrate import MIGRATIONS_DIR, MigrationError, migrate
from homesentinel.db.repos.alerts import raise_alert
from homesentinel.db.repos.audit import append_op, verify_recent
from homesentinel.db.repos.integrations import SqlIntegrationStorage
from homesentinel.db.repos.secret_refs import Presence, update_presence
from homesentinel.db.repos.settings import read_overrides
from homesentinel.db.writer import CommittedEvent, Publish, WriteOp, Writer, WriteResult
from homesentinel.domain.events import EventBus, new_event
from homesentinel.runtime import lockfile
from homesentinel.runtime.app import start_listeners
from homesentinel.runtime.jobs import TailscaleRunner, no_tailscale, register_jobs, run_tailscale
from homesentinel.runtime.logging import set_level
from homesentinel.runtime.notify import Notifier, OsascriptNotifier, RecordingNotifier
from homesentinel.runtime.scheduler import CANCEL_LIMIT_S, Scheduler, time_zone
from homesentinel.secrets.keychain import KeychainSecretStore
from homesentinel.secrets.memory import MemorySecretStore
from homesentinel.secrets.names import KEYCHAIN_ITEMS, KEYCHAIN_SERVICE, KeychainItem
from homesentinel.secrets.redact import Redactor
from homesentinel.secrets.store import SecretStore, SecretStoreError
from homesentinel.timeutil import SYSTEM_CLOCK, Clock
from homesentinel.version import __version__

EXIT_OK = 0
EXIT_UNCLEAN = 1
EXIT_SOFTWARE = 70
EXIT_CANTCREAT = 73
EXIT_TEMPFAIL = 75
EXIT_CONFIG = 78

# Shutdown. The limit counts from the signal; the writer gets what the other parts leave of it.
SHUTDOWN_LIMIT_S = 9.8
_JOBS_GRACE_S = 4.0
_STREAMS_S = 1.0
_ADAPTERS_S = 0.5
_DRAIN_RESERVE_S = 4.0  # kept back from the wait for jobs
_MARGIN_S = 0.3

RESTORE_HINT = (
    "restore a backup with `hs restore <file>`; the backups are in the backups folder of HS_HOME"
)
_SUBFOLDERS = ("data", "data/oui", "data/archive", "migration", "releases", "run")

# The test hook of spec 6.4: the process that may send identity headers. Only fake mode reads it.
FAKE_PEER_PID = "HS_FAKE_PEER_PID"

# The backups of this service (spec 3.2 step 6, migration spec 4.1 and 8.2) and their manifests.
# The folder may hold other files of the owner. M1-12 adds the names of the nightly backups.
_BACKUP_NAME = re.compile(
    r"pre-(?:upgrade-[0-9]+-[0-9]+|migration-import|cutover)"
    r"-[0-9]{8}T[0-9]{6}(?:\.[0-9]{3})?Z(?:\.db|\.manifest\.json)"
)

_log = logging.getLogger(__name__)


async def _audit_nothing(failure: AuthFailure) -> None:
    """The middleware has logged the failure already."""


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


class _StopRequested(Exception):
    """SIGTERM or SIGINT came during startup."""


class _DatabaseRefused(Exception):
    """Step 4 failed: the database is damaged, or it cannot be opened."""

    def __init__(self, *, damaged: bool) -> None:
        super().__init__()
        self.damaged = damaged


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
    bus: EventBus | None = None
    secrets: SecretStore | None = None
    adapters: AdapterRunner | None = None
    scheduler: Scheduler | None = None
    schema_version: int = 0
    missing_secrets: frozenset[str] = frozenset()  # names of items, never values
    started_at: int = 0  # ms
    tokens: Tokens = field(default_factory=Tokens)
    fresh_secrets: Callable[[], SecretStore] | None = None  # a store that has cached nothing
    fake_peer_pid: int | None = None  # set only in fake mode
    audit_auth: AuditFailure = _audit_nothing


def _verify_audit(conn: sqlite3.Connection) -> bool:
    found = verify_recent(conn)
    if not found.ok:
        _log.error("audit_chain_broken first_bad_seq=%d", found.first_bad_seq)
    return found.ok


async def _audit_auth(context: Context, failure: AuthFailure) -> None:
    assert context.writer is not None  # noqa: S101  (the listeners start after it)
    await context.writer.write(append_op(failure_entry(failure), context.redactor))


async def _build_adapters(context: Context) -> Sequence[Closable]:
    loaded, secrets = context.loaded, context.secrets
    assert loaded is not None and secrets is not None  # noqa: S101  (steps 1 and 9)
    assert context.writer is not None and context.reads is not None  # noqa: S101  (step 8)

    def settings() -> Settings:
        return (context.loaded or loaded).settings

    registry = await build_registry(
        settings=settings,
        storage=SqlIntegrationStorage(context.writer, context.reads, context.clock),
        redactor=context.redactor,
        secrets=secrets,
        clock=context.clock,
        scenario=context.scenario,
    )
    context.adapters = registry.runner
    return (registry,)


def _same(store: SecretStore) -> SecretStore:
    return store


async def _load_tokens(context: Context) -> None:
    """Read both API tokens from the store, past the cache of ``context.secrets``."""
    if context.fresh_secrets is not None:
        await asyncio.to_thread(context.tokens.load, context.fresh_secrets())


async def _start_listeners(context: Context) -> Closable:
    await _load_tokens(context)
    return await start_listeners(context)


async def _reload_tokens(context: Context) -> None:
    if context.fresh_secrets is None:  # the start reads them later anyway
        _log.info("sighup_ignored")
        return
    await _load_tokens(context)
    if context.bus is not None:
        context.bus.revoke()  # a stream that an old token opened ends too (spec 8.2)
    _log.info("tokens_reloaded")


@dataclass(frozen=True)
class Hooks:
    """The steps that later units fill.

    ``verify_audit`` returns False when the chain of the last entries is broken (step 7). It runs
    on a worker thread, with the connection of that thread.
    ``build_adapters`` builds them and restores their state, without network calls (step 10).
    ``start_listeners`` raises ``OSError`` when a port is in use (step 11); closing what it
    returns also closes the event streams. ``reload_tokens`` runs on SIGHUP.
    ``audit_auth`` records a refused request in the audit log.
    """

    verify_audit: Callable[[sqlite3.Connection], bool] = _verify_audit
    build_adapters: Callable[[Context], Awaitable[Sequence[Closable]]] = _build_adapters
    start_listeners: Callable[[Context], Awaitable[Closable | None]] = _start_listeners
    reload_tokens: Callable[[Context], Awaitable[None]] = _reload_tokens
    audit_auth: Callable[[Context, AuthFailure], Awaitable[None]] = _audit_auth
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
    shutdown_limit_s: float = SHUTDOWN_LIMIT_S


def _narrow_file(path: Path) -> None:
    """Take the access of others from a regular file, without following a link."""
    try:
        found = path.lstat()
    except FileNotFoundError:
        return
    if not stat.S_ISREG(found.st_mode) or not stat.S_IMODE(found.st_mode) & 0o177:
        return
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        os.fchmod(descriptor, 0o600)
    finally:
        os.close(descriptor)
    _log.warning("file_mode_narrowed file=%s", path.name)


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
        self.context.audit_auth = partial(options.hooks.audit_auth, self.context)
        self._lock = lockfile.InstanceLock(lockfile.lock_path(self.context.home))
        self._started_ms: int | None = None
        self._adapters: Sequence[Closable] = ()
        self._listeners: Closable | None = None
        self._contended = False  # another instance holds the lock
        self._stop_reason: str | None = None
        self._deadline: float | None = None  # of the shutdown, on the clock of the loop
        self.clean = True  # False when the writer still ran at the end of the shutdown

    def request_stop(self, reason: str) -> None:
        """Ask a startup in progress to stop at its next step, and start the shutdown limit."""
        self._stop_reason = reason
        self._deadline = asyncio.get_running_loop().time() + self._options.shutdown_limit_s

    def _check_stop(self) -> None:
        if self._stop_reason is not None:
            raise _StopRequested

    async def startup(self) -> bool:
        """Run steps 0 to 13. Returns False when the start is held, or a stop was requested.

        Raises ``StartupError``. Everything opened is closed again before anything is raised.
        """
        try:
            return await self._startup()
        except _StopRequested:
            await self.shutdown(self._stop_reason or "")
            return False
        except BaseException:
            if await self._release():
                self._lock.release()
            raise

    async def _startup(self) -> bool:
        context = self.context
        context.started_at = context.clock.now_ms()
        os.umask(0o077)
        # Before anything is written: fake mode never touches the real HS_HOME.
        self._check_fake_home(chosen_adapters(self._environ))

        if not await self._guard_crash_loop():  # step 0
            return False
        self._check_stop()
        loaded = self._load({})  # step 1
        self._check_fake_home(loaded.settings.runtime.adapters)
        self._prepare_folders(loaded)  # step 2
        if self._contended:  # step 3; the lock was tried in step 0
            raise StartupError(EXIT_TEMPFAIL, "another instance is running")
        loaded, audit_ok = await self._open_database(loaded)  # steps 4 to 7
        self._check_stop()
        context.loaded = loaded
        set_level(loaded.settings.server.log_level)
        context.fake_peer_pid = self._fake_peer_pid(loaded)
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
        self._check_stop()
        await self._resolve_secrets(loaded)  # step 9
        self._check_stop()
        self._adapters = await self._options.hooks.build_adapters(context)  # step 10
        self._check_stop()
        try:
            self._listeners = await self._options.hooks.start_listeners(context)  # step 11
        except OSError as error:
            raise StartupError(
                EXIT_SOFTWARE, f"cannot start the listeners: {error.strerror or error}"
            ) from error
        self._check_stop()
        await self._start_scheduler(loaded)  # step 12
        self._check_stop()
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
        """Stop within the limit (spec 3.6) and record a clean shutdown.

        If a write still runs at the end, ``clean`` becomes False and the lock stays with this
        process, which must then exit: that ends the write, which SQLite rolls back.
        """
        context = self.context
        announce = context.state is ServiceState.RUNNING
        context.state = ServiceState.STOPPING
        if self._deadline is None:
            self.request_stop(reason)
        _log.info("service_stopping reason=%s", reason)
        if announce and context.writer is not None:
            event = asyncio.ensure_future(
                context.writer.write(self._event("system.stopping", reason=reason))
            )
            # Not cancelled after the wait: it stays in the queue, which is drained below.
            await asyncio.wait({event}, timeout=0.5)
            event.add_done_callback(self._stopping_event_done)
        if not await self._release():
            self.clean = False
            return
        if self._started_ms is not None:
            try:
                lockfile.record_clean_shutdown(context.home, self._started_ms)
            except OSError as error:
                _log.warning("clean_shutdown_not_recorded error=%s", error.strerror)
        self._lock.release()
        context.state = ServiceState.STOPPED
        _log.info("service_stopped")

    def _stopping_event_done(self, event: asyncio.Future[None]) -> None:
        if not event.cancelled() and event.exception() is not None:
            _log.warning("stopping_event_not_stored error=%s", type(event.exception()).__name__)

    async def _release(self) -> bool:
        """Close whatever is open, in the order of spec 3.6 steps 2 to 5.

        Returns False when the writer did not stop in time and may still be writing.
        """
        context, loop = self.context, asyncio.get_running_loop()
        deadline = self._deadline or loop.time() + self._options.shutdown_limit_s

        def left(reserve_s: float) -> float:
            return max(deadline - loop.time() - reserve_s, 0.05)

        drained = True
        if context.scheduler is not None:
            await context.scheduler.stop(
                min(_JOBS_GRACE_S, left(_DRAIN_RESERVE_S)),
                min(CANCEL_LIMIT_S, left(_ADAPTERS_S + _MARGIN_S)),
            )
            context.scheduler = None
        if context.bus is not None:
            context.bus.close()  # the streams end; their clients resume later
        if self._listeners is not None:
            await self._close([self._listeners], min(_STREAMS_S, left(_ADAPTERS_S)))
            self._listeners = None
        if context.writer is not None:
            reserve = _MARGIN_S + (_ADAPTERS_S if self._adapters else 0)
            drained = await asyncio.to_thread(context.writer.drain, left(reserve))
            if drained:
                context.writer = None
            else:
                _log.error("writer_not_drained")
        if context.reads is not None:
            context.reads.close()
            context.reads = None
        await self._close(self._adapters, min(_ADAPTERS_S, left(_MARGIN_S)))
        self._adapters = ()
        context.adapters = None
        return drained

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

    def _fake_peer_pid(self, loaded: LoadedSettings) -> int | None:
        given = self._environ.get(FAKE_PEER_PID)
        if given is None:
            return None
        if loaded.settings.runtime.adapters != "fake":
            _log.warning("fake_peer_pid_ignored")
            return None
        if not given.isascii() or not given.isdigit() or int(given) == 0:
            raise StartupError(EXIT_CONFIG, f"{FAKE_PEER_PID} must be a process id")
        return int(given)

    def _check_fake_home(self, adapters: str) -> None:
        try:
            check_fake_adapters_home(adapters, self._environ)
        except ConfigError as error:
            raise StartupError(EXIT_CONFIG, *error.problems) from None

    def _notifier(self) -> Notifier:
        if self._options.notifier is not None:
            return self._options.notifier
        loaded = self.context.loaded
        adapters = (
            loaded.settings.runtime.adapters
            if loaded is not None
            else chosen_adapters(self._environ)
        )
        return RecordingNotifier() if adapters == "fake" else OsascriptNotifier()

    async def _guard_crash_loop(self) -> bool:
        """Step 0. It takes the lock of step 3, which protects the crash counter too."""
        home, now = self.context.home, self.context.clock.now_ms()
        try:
            (home / "run").mkdir(mode=0o700, parents=True, exist_ok=True)
            try:
                self._lock.acquire()
            except lockfile.AlreadyRunningError:
                # A second start beside a running instance is no crash; step 3 refuses it.
                self._contended = True
                return True
            previous = lockfile.refusal_reason(home)
            if previous != lockfile.CRASH_LOOP:
                count = lockfile.record_start(home, now)
                self._started_ms = now
                if count < lockfile.HOLD_AT_START:
                    return True
                hint = "start the service again with `hs service start`"
                if previous == "integrity_failure":
                    hint += f"; the database failed its check before this: {RESTORE_HINT}"
                lockfile.write_refusal(home, lockfile.CRASH_LOOP, now, hint)
        except OSError as error:
            # Without the counter there is no crash protection, so the service does not start.
            raise StartupError(
                EXIT_CANTCREAT, f"cannot use the files in {home / 'run'}: {error.strerror}"
            ) from error
        self._lock.release()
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
            files.extend(path for path in backups.iterdir() if _BACKUP_NAME.fullmatch(path.name))
            for path in files:
                _narrow_file(path)
            if loaded.path.is_file() and stat.S_IMODE(loaded.path.stat().st_mode) & 0o177:
                _log.warning("settings_file_mode_is_wider_than_0600")
        except OSError as error:
            raise StartupError(
                EXIT_CANTCREAT, f"cannot prepare {error.filename}: {error.strerror}"
            ) from error

    async def _open_database(self, loaded: LoadedSettings) -> tuple[LoadedSettings, bool]:
        """Steps 4 to 7, on a worker thread, so that signals are seen meanwhile."""
        try:
            return await asyncio.to_thread(self._use_database, loaded)
        except _DatabaseRefused as refused:
            await self._refuse_database(refused.damaged)

    def _use_database(self, loaded: LoadedSettings) -> tuple[LoadedSettings, bool]:
        """Check and migrate, on a connection that closes before the writer opens its own."""
        path = self.context.home / "data" / "homesentinel.db"
        try:
            with closing(open_read_write(path)) as conn:
                self._check_stop()
                if [row[0] for row in conn.execute("PRAGMA quick_check")] != ["ok"]:  # step 4
                    raise _DatabaseRefused(damaged=True)
                self._check_stop()
                return self._bring_up_to_date(conn, loaded)
        except sqlite3.Error as error:
            damaged = not isinstance(error, sqlite3.OperationalError)
            raise _DatabaseRefused(damaged=damaged) from error

    def _bring_up_to_date(
        self, conn: sqlite3.Connection, loaded: LoadedSettings
    ) -> tuple[LoadedSettings, bool]:
        try:
            if conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0]:  # step 5
                _log.warning("wal_checkpoint_busy")
        except sqlite3.Error as error:
            _log.warning("wal_checkpoint_failed error=%s", type(error).__name__)
        self._check_stop()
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
        self._check_stop()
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

    async def _refuse_database(self, damaged: bool) -> NoReturn:
        """Note why the database cannot be used, notify, and exit with 70 (step 4)."""
        reason = "integrity_failure" if damaged else "database_unavailable"
        what = "failed its integrity check" if damaged else "cannot be opened"
        try:
            lockfile.write_refusal(
                self.context.home, reason, self.context.clock.now_ms(), RESTORE_HINT
            )
        except OSError as failure:
            _log.warning("refusal_not_written error=%s", failure.strerror)
        await self._notifier().notify("HomeSentinel cannot start", f"The database {what}.")
        raise StartupError(EXIT_SOFTWARE, f"the database {what}; {RESTORE_HINT}")

    async def _start_writer(self, loaded: LoadedSettings) -> None:
        context = self.context
        path = context.home / "data" / "homesentinel.db"
        bus = context.bus = EventBus()
        also = self._options.hooks.publish

        def publish(events: Sequence[CommittedEvent]) -> None:  # on the writer thread
            bus.publish(events)
            if also is not None:
                also(events)

        writer = Writer(path, publish=publish, redact=context.redactor.event)

        def start() -> None:  # on a worker thread: it can wait for a lock of SQLite
            writer.start()
            context.writer = writer
            context.reads = ReadPool(path)

        try:
            await asyncio.to_thread(start)
        except (sqlite3.Error, OSError, RuntimeError) as error:
            raise StartupError(EXIT_SOFTWARE, "cannot start the database writer") from error

    async def _resolve_secrets(self, loaded: LoadedSettings) -> None:
        """Look which items exist, without reading any (step 9)."""
        context, settings = self.context, loaded.settings
        assert context.writer is not None  # noqa: S101  (started in step 8)
        store = self._options.secret_store
        if store is None and settings.runtime.adapters == "fake":
            store = MemorySecretStore(on_read=context.redactor.register)
        if store is None:
            # It keeps what it has read, so only a new one sees the change of another process.
            context.fresh_secrets = partial(
                KeychainSecretStore, KEYCHAIN_SERVICE, on_read=context.redactor.register
            )
            store = context.fresh_secrets()
        else:
            context.fresh_secrets = partial(_same, store)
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
            self._check_stop()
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
            reads=context.reads,
            server=settings.server,
            clock=context.clock,
            tailscale=self._options.tailscale or (no_tailscale if fake else run_tailscale),
        )
        context.scheduler = scheduler
        await scheduler.start()

    def _event(self, kind: str, **payload: object) -> "WriteOp[None]":
        now = self.context.clock.now_ms()

        def op(conn: sqlite3.Connection) -> WriteResult[None]:
            return WriteResult(None, [new_event(kind, occurred_at=now, payload=payload)])

        return op


async def run_service(options: Options, redactor: Redactor) -> int:
    """Start, wait for SIGTERM or SIGINT, shut down, and return the exit code."""
    loop = asyncio.get_running_loop()
    stop: asyncio.Future[str] = loop.create_future()
    lifecycle = Lifecycle(options, redactor)
    reloads: set[asyncio.Future[None]] = set()
    watchdog = threading.Timer(options.shutdown_limit_s, os._exit, (EXIT_UNCLEAN,))
    watchdog.daemon = True

    def request_stop(reason: str) -> None:
        if not stop.done():
            # The last resort for a part that blocks the loop or never returns.
            watchdog.start()
            lifecycle.request_stop(reason)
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
        if await lifecycle.startup():
            await lifecycle.shutdown(await stop)
        if lifecycle.clean:
            return EXIT_OK
        _say("a database write did not end in time; the process exits without a clean shutdown")
        return EXIT_UNCLEAN
    except StartupError as error:
        for message in str(error).split("\n"):
            _say(message)
        return error.exit_code
    finally:
        for number in handled:
            loop.remove_signal_handler(number)
