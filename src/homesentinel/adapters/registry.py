"""The adapter registry: builds real or fake adapters from settings (spec 3.2 step 10, 4.6, 8.7).

Every HTTP client goes through ``AllowlistTransport``, which refuses hosts that no setting names.
"""

import logging
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from importlib import import_module
from operator import attrgetter
from typing import Any
from urllib.parse import urlsplit

import httpx

from homesentinel.adapters.base import Adapter, AdapterError, AdapterSettings
from homesentinel.adapters.fixtures import SshExec
from homesentinel.adapters.runner import AdapterRunner, IntegrationStorage
from homesentinel.config.schema import Settings
from homesentinel.secrets.redact import Redactor
from homesentinel.secrets.store import SecretStore
from homesentinel.timeutil import SYSTEM_CLOCK, Clock

_LOOPBACK = frozenset({"127.0.0.1", "::1", "localhost"})

_log = logging.getLogger(__name__)


@dataclass(frozen=True)
class AdapterEntry:
    """One integration.

    ``module`` is the dotted path of a package with the modules ``adapter`` and ``fake``. Each of
    them has ``create(build: Build) -> Adapter``, which makes no outbound call. The package is
    imported only when its adapter is built.
    """

    name: str
    module: str
    settings: str  # the dotted path of its section, for example "integrations.hiboost"
    required_secrets: tuple[str, ...] = ()  # by field
    only_when_enabled: bool = False  # otherwise a disabled one is built, for the connection test
    primary_only: bool = False  # nothing may contact it in shadow mode, not even to record a read
    fixtures: str = ""  # the folder in `fixtures/`, when it is not the name

    def section(self, settings: Settings) -> Any:
        return attrgetter(self.settings)(settings)


ADAPTERS: tuple[AdapterEntry, ...] = ()
"""Every integration, in the order in which they are built."""


@dataclass(frozen=True)
class Build:
    """What ``create`` gets."""

    settings: Settings
    scenario: str | None = None  # of the fakes
    built: Mapping[str, Adapter] = field(default_factory=dict)
    """The adapters built so far, for one that works through another, as speedtest does."""
    wrap_ssh: Callable[[SshExec], SshExec] = lambda run: run
    """A real adapter passes its SSH exec function through this, so that it can be recorded."""


# The outbound allowlist.


def _normal(host: str) -> str:
    return host.lower().rstrip(".")


def allowed_hosts(settings: Settings) -> frozenset[str]:
    """Return the hosts that the service may contact over HTTP. A fake contacts none."""
    if settings.runtime.adapters == "fake":
        return frozenset()
    hosts = {settings.router.host, urlsplit(settings.deco.local_endpoint).hostname}
    hosts.add(urlsplit(settings.ollama.base_url).hostname)  # validated to be loopback
    if settings.integrations.hiboost.enabled:
        hosts.add(urlsplit(settings.integrations.hiboost.base_url).hostname)
    return _LOOPBACK | {_normal(host) for host in hosts if host}


class AllowlistTransport(httpx.AsyncBaseTransport):
    """Refuses and logs a request to a host outside the allowlist, before a connection is made.

    It is a transport and not an event hook of the client, because an adapter could remove a hook.
    The settings are read for each request, because an integration can be switched while the
    service runs. The error is no ``CallRefused``: such a request is a fault that health must show.
    """

    def __init__(
        self, inner: httpx.AsyncBaseTransport, settings: Callable[[], Settings], integration: str
    ) -> None:
        self._inner = inner
        self._settings = settings
        self._integration = integration

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        if _normal(request.url.host) not in allowed_hosts(self._settings()):
            _log.error(
                "outbound_refused",  # without the host, which can be a name on the home network
                extra={"integration": self._integration, "code": "host_not_allowed"},
            )
            raise AdapterError("host_not_allowed")
        return await self._inner.handle_async_request(request)

    async def aclose(self) -> None:
        await self._inner.aclose()


# Building.


class AdapterRegistry:
    """The built adapters. ``runner`` is the only way to call them."""

    def __init__(self, runner: AdapterRunner) -> None:
        self.runner = runner
        self.adapters: dict[str, Adapter] = {}

    async def close(self) -> None:
        await self.runner.stop()


async def build_registry(
    *,
    settings: Callable[[], Settings],
    storage: IntegrationStorage,
    redactor: Redactor,
    secrets: SecretStore,
    clock: Clock = SYSTEM_CLOCK,
    scenario: str | None = None,
    entries: Sequence[AdapterEntry] | None = None,
    transport: Callable[[str], httpx.AsyncBaseTransport] | None = None,
    wrap_ssh: Callable[[SshExec], SshExec] = lambda run: run,
) -> AdapterRegistry:
    """Build every adapter and restore its health, without an outbound call.

    One that cannot be built is marked ``construct_error``, and the others go on. ``transport``
    replaces the network beneath the allowlist, for recording and replay.
    """
    inner = transport or (lambda _: httpx.AsyncHTTPTransport())
    runner = AdapterRunner(
        storage,
        redactor,
        secrets,
        clock=clock,
        transport=lambda name: AllowlistTransport(inner(name), settings, name),
    )
    registry = AdapterRegistry(runner)
    current = settings()
    fake = current.runtime.adapters == "fake"
    try:
        for entry in ADAPTERS if entries is None else entries:
            section: AdapterSettings = entry.section(current)
            if entry.only_when_enabled and not section.enabled:
                continue
            try:
                module = import_module(f"{entry.module}.{'fake' if fake else 'adapter'}")
                adapter: Adapter = module.create(
                    Build(current, scenario, dict(registry.adapters), wrap_ssh)
                )
                if adapter.name != entry.name:
                    raise ValueError("the adapter has another name than its entry")
            except Exception as error:
                _log.error("adapter_not_built", exc_info=error, extra={"integration": entry.name})
                await runner.add_failed(entry.name, section)
                continue
            # A fake needs no secret to work.
            required = () if fake else entry.required_secrets
            await runner.add(adapter, section, required_secrets=required)
            registry.adapters[entry.name] = adapter
    except BaseException:
        await registry.close()
        raise
    return registry
