"""Record fixtures from a real device, on the owner's Mac only (spec 4.6).

    uv run python tools/record_fixtures.py INTEGRATION --scenario NAME

It runs the real adapter through the adapter runner, on the database of the service. So the login
and request budgets, the backoff and the breaker count this session as well, and the service must
be stopped meanwhile. Nothing is written to `fixtures/` before all of it is sanitized and scanned.

The scenario `probe` runs the probe of the adapter. The module of an adapter adds its own in
`RECORDINGS`, a mapping from the name of a scenario to a `Recording`. One that changes a device is
of the kind `write`, and is refused in shadow mode. A `LAYOUT` in the module tells the sanitizer
which parts of a path and which keys belong to the protocol, and where names of devices are keys.
"""

import argparse
import asyncio
import logging
import os
import sys
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import closing, contextmanager
from importlib import import_module
from pathlib import Path
from typing import Any

import httpx
from scan_secrets import scan_recording

from homesentinel.adapters.base import AdapterError
from homesentinel.adapters.fixtures import (
    FixtureError,
    FixtureRecorder,
    Layout,
    Recording,
    RecordingTransport,
    Sanitizer,
    recording_ssh,
)
from homesentinel.adapters.registry import ADAPTERS, AdapterEntry, build_registry
from homesentinel.config.loader import ConfigError, hs_home, load_settings
from homesentinel.db.connection import ReadPool, open_read_only
from homesentinel.db.repos.integrations import SqlIntegrationStorage
from homesentinel.db.repos.settings import read_overrides
from homesentinel.db.writer import Writer
from homesentinel.runtime.lockfile import AlreadyRunningError, InstanceLock, lock_path
from homesentinel.runtime.logging import JsonFormatter, RedactionFilter
from homesentinel.secrets.keychain import KeychainSecretStore
from homesentinel.secrets.names import KEYCHAIN_SERVICE
from homesentinel.secrets.redact import Redactor
from homesentinel.secrets.store import SecretStore
from homesentinel.version import __version__

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
FIXTURE_SUBNET = "10.77.0.0/24"
_CI_VARIABLES = ("CI", "GITHUB_ACTIONS")


class RecordingError(Exception):
    """The recording did not happen. The message is safe to show."""


def refusal(environ: Mapping[str, str], platform: str) -> str | None:
    """Return why nothing may be recorded here, or None."""
    if any(environ.get(name, "").lower() not in ("", "0", "false") for name in _CI_VARIABLES):
        return "fixtures are never recorded in CI"
    if platform != "darwin":
        return "fixtures are recorded only on the owner's Mac"
    return None


def _scenario(entry: AdapterEntry, name: str) -> Recording:
    module = import_module(f"{entry.module}.adapter")
    known: dict[str, Any] = {"probe": Recording(lambda adapter: adapter.probe(), "read")}
    known |= getattr(module, "RECORDINGS", {})
    if name not in known:
        raise RecordingError(f"{entry.name} has only these scenarios: {', '.join(sorted(known))}")
    recording = known[name]
    if not isinstance(recording, Recording) or recording.kind not in ("read", "write"):
        raise RecordingError(f"the scenario {name} does not say whether it reads or writes")
    return recording


def _layout(entry: AdapterEntry) -> Layout:
    layout = getattr(import_module(f"{entry.module}.adapter"), "LAYOUT", Layout())
    if not isinstance(layout, Layout):
        raise RecordingError(f"the LAYOUT of {entry.name} is not a Layout")
    return layout


async def record(
    integration: str,
    scenario: str,
    *,
    environ: Mapping[str, str],
    redactor: Redactor,
    secrets: SecretStore,
    firmware: str | None = None,
    root: Path = FIXTURES,
    entries: Sequence[AdapterEntry] = ADAPTERS,
    network: Callable[[], httpx.AsyncBaseTransport] = httpx.AsyncHTTPTransport,
) -> list[Path]:
    """Record one scenario and return the files."""
    entry = next((entry for entry in entries if entry.name == integration), None)
    if entry is None:
        raise RecordingError("the registry has no such integration")
    recording, layout = _scenario(entry, scenario), _layout(entry)
    home = hs_home(environ)
    database = home / "data" / "homesentinel.db"
    if not database.is_file():
        raise RecordingError("there is no database yet; start the service once")
    lock = InstanceLock(lock_path(home))
    try:
        lock.acquire()
    except AlreadyRunningError:
        raise RecordingError("the service is running; stop it first") from None
    try:
        with closing(open_read_only(database)) as conn:
            overrides = read_overrides(conn)
        settings = load_settings(environ=environ, database=overrides, for_serve=True).settings
        if settings.runtime.adapters != "real":
            raise RecordingError("runtime.adapters must be real")
        if settings.runtime.mode != "primary":  # spec 4.6 and 4.11
            if recording.kind == "write":
                raise RecordingError("shadow mode allows no scenario that writes")
            if entry.primary_only:
                raise RecordingError(f"{integration} may not be contacted in shadow mode")
        assert settings.site.subnet and settings.router.host  # noqa: S101  (for_serve)
        recorder = FixtureRecorder(
            root=root,
            integration=entry.fixtures or integration,
            scenario=scenario,
            sanitizer=Sanitizer(
                redactor,
                integration=integration,
                subnet=settings.site.subnet,
                gateway=settings.router.host,
                fixture_subnet=FIXTURE_SUBNET,
                layout=layout,
            ),
            redactor=redactor,
            scan=scan_recording,
            adapter_version=__version__,
            firmware=firmware,
        )
        if recorder.folder.exists():  # before a login is spent
            raise RecordingError(f"{recorder.folder} exists already; remove it first")
        writer, reads = Writer(database, redact=redactor.event), ReadPool(database)
        writer.start()
        try:
            registry = await build_registry(
                settings=lambda: settings,
                storage=SqlIntegrationStorage(writer, reads),
                redactor=redactor,
                secrets=secrets,
                entries=entries,
                transport=lambda _: RecordingTransport(network(), recorder),
                wrap_ssh=lambda run: recording_ssh(run, recorder),
            )
            try:
                adapter = registry.adapters.get(integration)
                if adapter is None:
                    raise RecordingError("the adapter is disabled or could not be built")
                await registry.runner.call(
                    integration,
                    "record",
                    lambda: recording.run(adapter),
                    recording.kind,
                    manual=True,
                )
            finally:
                await registry.close()
        finally:
            writer.drain()
            reads.close()
        return recorder.save()
    finally:
        lock.release()


@contextmanager
def _redacted_logs(redactor: Redactor) -> Iterator[None]:
    """Make one redacting handler the only one of the process, and put the others back at the end.

    The filter gives a clean copy to its own handler only. Any other handler, of the root or of a
    logger below it, would get the record as it is.
    """
    root = logging.getLogger()
    known = [item for item in root.manager.loggerDict.values() if isinstance(item, logging.Logger)]
    before = [(item, item.handlers[:], item.level, item.propagate) for item in (root, *known)]
    handler = logging.StreamHandler()
    handler.addFilter(RedactionFilter(redactor))
    handler.setFormatter(JsonFormatter())
    for logger in known:
        logger.handlers[:] = []
        logger.setLevel(logging.NOTSET)
        logger.propagate = True
    root.handlers[:] = [handler]
    root.setLevel(logging.WARNING)
    try:
        yield
    finally:
        for logger, handlers, level, propagate in before:
            logger.handlers[:] = handlers
            logger.setLevel(level)
            logger.propagate = propagate


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Record sanitized fixtures from a real device.")
    parser.add_argument("integration")
    parser.add_argument("--scenario", required=True)
    parser.add_argument("--firmware", help="the firmware version, for the meta block")
    arguments = parser.parse_args(argv)
    if reason := refusal(os.environ, sys.platform):
        print(f"record_fixtures: {reason}", file=sys.stderr)
        return 2
    redactor = Redactor()
    try:
        with _redacted_logs(redactor):
            files = asyncio.run(
                record(
                    arguments.integration,
                    arguments.scenario,
                    environ=os.environ,
                    redactor=redactor,
                    secrets=KeychainSecretStore(KEYCHAIN_SERVICE, on_read=redactor.register),
                    firmware=arguments.firmware,
                )
            )
    except (RecordingError, FixtureError, ConfigError, AdapterError) as error:
        print(f"record_fixtures: {error}", file=sys.stderr)
        return 1
    except Exception as error:  # its text could hold what a device sent
        print(f"record_fixtures: failed with {type(error).__name__}", file=sys.stderr)
        return 1
    for path in files:
        print(path)
    print("Read every file before you commit it.", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
