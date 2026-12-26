"""The adapter registry (spec 3.2 step 10 and 4.6)."""

import re
import sys
from collections.abc import AsyncIterator, Callable, Iterator, Sequence
from contextlib import closing
from importlib import import_module
from pathlib import Path
from types import ModuleType
from typing import Any

import httpx
import pytest

from homesentinel.adapters import registry
from homesentinel.adapters.base import AdapterError
from homesentinel.adapters.fixtures import FixtureError, load_scenario
from homesentinel.adapters.registry import ADAPTERS, AdapterEntry, AdapterRegistry, build_registry
from homesentinel.adapters.runner import HealthRecord
from homesentinel.config.schema import Settings
from homesentinel.db.connection import ReadPool, open_read_only, open_read_write
from homesentinel.db.migrate import migrate
from homesentinel.db.repos.integrations import SqlIntegrationStorage
from homesentinel.db.writer import Writer
from homesentinel.runtime.lifecycle import Lifecycle, Options, ServiceState
from homesentinel.runtime.notify import RecordingNotifier
from homesentinel.secrets.memory import MemorySecretStore
from homesentinel.secrets.redact import Redactor
from tests.contract.contract_suite import AdapterContract
from tests.service import listener_environ

ROOT = Path(__file__).parents[2]
META = '{"meta": {"operation": "x"}, '
SSH = META + (
    '"request": {"command": "x", "params": {}},'
    ' "response": {"exit_status": 0, "stdout": "", "stderr": ""}}'
)
HTTP = META + (
    '"request": {"method": "GET", "path": "/", "headers": {}},'
    ' "response": {"status": 200, "headers": {}, "json": {}}}'
)
CONTRACT = """
import pytest
from tests.contract.contract_suite import AdapterContract

class TestPlanted(AdapterContract):
    @pytest.fixture
    def case(self): ...
"""

# The suite over the registry.


SHARED = {name for name in dir(AdapterContract) if name.startswith("test_")}


def ci_markers() -> str:
    """Return the marker expression of the python job, which runs the contract tests."""
    job = (ROOT / "tools/ci.sh").read_text().split("job_python() {")[1].split("\n}")[0]
    (expression,) = re.findall(r'run_pytest -m "([^"]+)"', job)
    return str(expression)


def selected_in_ci(items: list[pytest.Item], session: pytest.Session) -> list[pytest.Item]:
    """Return the items that the hooks of pytest and of this suite leave with the options of CI.

    The options of the current run do not count, or ``-k`` would hide the tests of an adapter.
    """
    config, plugins = session.config, session.config.pluginmanager
    # These work on the tests of the current run, and one of them would save the names of ours.
    stateful = [plugins.get_plugin(name) for name in ("lfplugin", "nfplugin", "stepwiseplugin")]
    modify = plugins.subset_hook_caller(
        "pytest_collection_modifyitems", [plugin for plugin in stateful if plugin]
    )
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(config.option, "markexpr", ci_markers())
        patch.setattr(config.option, "keyword", "")
        patch.setattr(config.option, "deselect", None)
        patch.setattr(config.hook, "pytest_deselected", lambda items: None)  # not in the summary
        modify(session=session, config=config, items=items)
    return items


def has_contract_tests(path: Path, session: pytest.Session) -> bool:
    """Tell whether pytest itself collects all shared cases from this module, and CI runs them."""
    if not path.is_file():
        return False

    def functions(node: pytest.Collector) -> Iterator[pytest.Function]:
        for child in node.collect():
            if isinstance(child, pytest.Collector):
                yield from functions(child)
            elif isinstance(child, pytest.Function):
                yield child

    found: dict[type, set[str]] = {}
    try:
        module = pytest.Module.from_parent(session, path=path)
        for item in selected_in_ci([*functions(module)], session):
            if (
                isinstance(item, pytest.Function)
                and item.cls is not None
                and issubclass(item.cls, AdapterContract)
                and "case" in item._fixtureinfo.name2fixturedefs
                and not any(item.get_closest_marker(name) for name in ("skip", "skipif", "xfail"))
            ):
                found.setdefault(item.cls, set()).add(item.originalname)
    except (Exception, pytest.skip.Exception):  # the suite itself reports a broken module
        return False
    return any(names >= SHARED for names in found.values())


def registry_problems(
    entries: Sequence[AdapterEntry], session: pytest.Session, root: Path = ROOT
) -> list[str]:
    """Return what each registered adapter lacks for the contract suite."""
    problems = []
    for entry in entries:
        for part in ("adapter", "fake"):
            try:
                create = import_module(f"{entry.module}.{part}").create
            except (ImportError, AttributeError):
                problems.append(f"{entry.name}: no {part}")
                continue
            if not callable(create):
                problems.append(f"{entry.name}: no {part}")
        try:
            scenarios = [p for p in (root / "fixtures" / (entry.fixtures or entry.name)).iterdir()]
            if not scenarios:
                raise FixtureError
            for scenario in scenarios:
                load_scenario(scenario)
        except (OSError, FixtureError):
            problems.append(f"{entry.name}: no usable fixtures")
        # That module runs the shared cases against the adapter and its fake.
        if not has_contract_tests(root / "tests/contract" / f"test_{entry.name}.py", session):
            problems.append(f"{entry.name}: no contract tests")
    return problems


@pytest.mark.at("AT-PLAT-60")
def test_at_plat_60_every_registered_adapter_is_covered(request: pytest.FixtureRequest) -> None:
    assert registry_problems(ADAPTERS, request.session) == []


def test_entries_are_consistent() -> None:
    assert len({entry.name for entry in ADAPTERS}) == len(ADAPTERS)
    for entry in ADAPTERS:
        assert entry.section(Settings()).enabled in (True, False)


class Planted:
    """An adapter that makes no call."""

    def __init__(self, name: str) -> None:
        self.name = name
        self.stopped = False

    async def start(self, ctx: Any) -> None:
        self.ctx = ctx

    async def stop(self) -> None:
        self.stopped = True

    async def login(self) -> None: ...

    async def probe(self) -> None:
        await self.ctx.http.get("http://127.0.0.1/")

    async def capabilities(self) -> list[Any]:
        return []


type Plant = Callable[..., AdapterEntry]


@pytest.fixture
def plant(monkeypatch: pytest.MonkeyPatch) -> Plant:
    """Return a function that adds a package with an adapter and an entry for it."""

    def plant(name: str, *parts: str, create: Any = None, **more: Any) -> AdapterEntry:
        package = f"planted_{name}"
        monkeypatch.setitem(sys.modules, package, ModuleType(package))
        for part in parts:
            module = ModuleType(f"{package}.{part}")
            module.create = create or (lambda build: Planted(name))  # type: ignore[attr-defined]
            monkeypatch.setitem(sys.modules, module.__name__, module)
        return AdapterEntry(name, package, **({"settings": name} | more))

    return plant


@pytest.mark.at("AT-PLAT-60")
def test_at_plat_60_an_adapter_without_a_fake_or_fixtures_fails(
    plant: Plant, tmp_path: Path, request: pytest.FixtureRequest
) -> None:
    session = request.session
    contract = tmp_path / "tests/contract/test_deco.py"
    contract.parent.mkdir(parents=True)
    contract.write_text(CONTRACT)
    scenario = tmp_path / "fixtures/deco/basic"

    without_fake = plant("deco", "adapter")
    assert registry_problems([without_fake], session, tmp_path) == [
        "deco: no fake",
        "deco: no usable fixtures",
    ]
    entry = plant("deco", "adapter", "fake")
    scenario.mkdir(parents=True)
    assert registry_problems([entry], session, tmp_path) == ["deco: no usable fixtures"]
    unusable = [
        "{}",
        META + '"request": {}, "response": {}}',
        SSH.replace('"exit_status": 0, ', ""),
        SSH.replace('"meta": {"operation": "x"}', '"meta": {}'),
        HTTP.replace("200", '"200"'),
        HTTP.replace('"path": "/", ', ""),
    ]
    for text in unusable:
        (scenario / "001-x.json").write_text(text)
        assert registry_problems([entry], session, tmp_path) == ["deco: no usable fixtures"], text
    for text in (SSH, HTTP):
        (scenario / "001-x.json").write_text(text)
        assert registry_problems([entry], session, tmp_path) == []

    contract.unlink()
    assert registry_problems([entry], session, tmp_path) == ["deco: no contract tests"]


HEAD = "class TestPlanted(AdapterContract):\n"


@pytest.mark.at("AT-PLAT-60")
@pytest.mark.parametrize(
    ("text", "counts"),
    [
        (CONTRACT, True),
        (CONTRACT.replace("    @pytest", "@pytest").replace("    def case(self)", "def case()")
         .replace(HEAD, "") + HEAD + "    pass", True),
        ("# class TestDeco(AdapterContract)", False),
        (CONTRACT.replace("class TestPlanted", "class Planted"), False),
        (CONTRACT.replace("def case", "def other"), False),
        ("from tests.contract.contract_suite import AdapterContract", False),
        (CONTRACT.replace(HEAD, HEAD + "    __test__ = False\n"), False),
        (CONTRACT + "\n__test__ = False", False),
        (CONTRACT.replace(HEAD, HEAD + "    def __init__(self): ...\n"), False),
        (CONTRACT.replace(HEAD, HEAD + f"    {min(SHARED)} = None\n"), False),
        (CONTRACT + "\npytestmark = pytest.mark.skip", False),
        (CONTRACT + "\npytestmark = pytest.mark.live", False),
        (CONTRACT + "\npytestmark = pytest.mark.macos", False),
        (CONTRACT + "\npytestmark = pytest.mark.slow", True),
        (CONTRACT + "\npytest.skip('no', allow_module_level=True)", False),
        (CONTRACT.replace("fixture", "fixture(params=[])"), False),
        (CONTRACT + "\nraise ValueError", False),
    ],
)  # fmt: skip
@pytest.mark.filterwarnings("ignore::pytest.PytestCollectionWarning")
def test_at_plat_60_only_collected_cases_count(
    tmp_path: Path, request: pytest.FixtureRequest, text: str, counts: bool
) -> None:
    path = tmp_path / "test_deco.py"  # a new folder each time, because pytest caches modules
    path.write_text(text)
    assert has_contract_tests(path, request.session) is counts


# Building.


@pytest.fixture
async def storage(tmp_path: Path) -> AsyncIterator[SqlIntegrationStorage]:
    path = tmp_path / "hs.db"
    with closing(open_read_write(path)) as conn:
        migrate(conn, tmp_path / "backups")
    writer, pool = Writer(path), ReadPool(path, size=1)
    writer.start()
    yield SqlIntegrationStorage(writer, pool)
    pool.close()
    assert writer.drain()


type Builder = Callable[..., Any]


@pytest.fixture
def build(storage: SqlIntegrationStorage) -> Builder:
    async def build(
        entries: Sequence[AdapterEntry], *, adapters: str = "real", **more: Any
    ) -> AdapterRegistry:
        settings = Settings.model_validate({"runtime": {"adapters": adapters}})
        return await build_registry(
            settings=lambda: settings,
            storage=storage,
            redactor=Redactor(),
            secrets=MemorySecretStore(),
            entries=entries,
            **more,
        )

    return build


async def test_the_mode_chooses_the_module(plant: Plant, build: Builder) -> None:
    seen: list[Any] = []

    def create(build: Any) -> Planted:
        seen.append((build.scenario, sorted(build.built)))
        return Planted("router" if not build.built else "arp")

    entries = [
        plant("router", "fake", create=create, required_secrets=("password",)),
        plant("arp", "fake", create=create),
    ]
    built = await build(entries, adapters="fake", scenario="e2e")
    assert seen == [("e2e", []), ("e2e", ["router"])]
    # A fake works without the secret.
    assert (await built.runner.health("router")).last_error_code is None
    adapters = list(built.adapters.values())
    await built.close()
    assert all(adapter.stopped for adapter in adapters)

    built = await build(entries)  # there is no real one
    assert built.adapters == {}
    assert (await built.runner.health("router")).last_error_code == "construct_error"


def _broken(build: Any) -> Planted:
    raise RuntimeError("no")


@pytest.mark.parametrize("fault", ["raises", "missing", "misnamed"])
async def test_an_adapter_that_cannot_be_built_does_not_stop_the_others(
    plant: Plant, build: Builder, fault: str
) -> None:
    bad = {
        "raises": lambda: plant("deco", "adapter", create=_broken),
        "missing": lambda: plant("deco"),
        "misnamed": lambda: plant("deco", "adapter", create=lambda build: Planted("arp")),
    }[fault]()
    built = await build([bad, plant("arp", "adapter")])
    assert list(built.adapters) == ["arp"]
    assert (await built.runner.health("deco")).last_error_code == "construct_error"
    assert (await built.runner.health("arp")).last_error_code is None
    with pytest.raises(AdapterError, match="construct_error"):
        await built.runner.call("deco", "probe", lambda: Planted("deco").probe(), "read")
    await built.close()


async def test_an_optional_integration_is_built_only_when_enabled(
    plant: Plant, build: Builder
) -> None:
    section = {"settings": "integrations.hiboost"}
    built = await build([plant("hiboost", "adapter", only_when_enabled=True, **section)])
    assert built.adapters == {}
    with pytest.raises(KeyError):
        await built.runner.health("hiboost")
    built = await build([plant("hiboost", "adapter", **section)])  # for the connection test
    assert (await built.runner.health("hiboost")).enabled is False


async def test_a_failure_of_the_database_closes_what_was_built(
    plant: Plant, build: Builder, storage: SqlIntegrationStorage, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = Planted("arp")
    save = storage.save_health

    async def failing(record: HealthRecord) -> None:
        if record.integration == "deco":
            raise OSError
        await save(record)

    monkeypatch.setattr(storage, "save_health", failing)
    entries = [plant("arp", "adapter", create=lambda build: first), plant("deco", "adapter")]
    with pytest.raises(OSError):
        await build(entries)
    assert first.stopped


async def test_every_client_uses_the_given_network(plant: Plant, build: Builder) -> None:
    network = httpx.MockTransport(lambda _: httpx.Response(200))
    asked: list[str] = []

    def transport(name: str) -> httpx.AsyncBaseTransport:
        asked.append(name)
        return network

    built = await build([plant("arp", "adapter")], transport=transport)
    await built.runner.call("arp", "probe", built.adapters["arp"].probe, "read")
    assert asked == ["arp"]
    await built.close()


# Startup step 10.


async def test_the_service_starts_with_a_broken_adapter(
    plant: Plant, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    good = Planted("arp")
    entries = (
        plant("deco", "fake", create=_broken),
        plant("arp", "fake", create=lambda build: good),
    )
    monkeypatch.setattr(registry, "ADAPTERS", entries)
    home = tmp_path / "hs"
    home.mkdir()
    (home / "settings.toml").write_text(
        '[site]\nsubnet = "10.77.0.0/24"\n[router]\nhost = "10.77.0.1"\n'
    )
    environ = {"HOME": str(tmp_path), "HS_HOME": str(home), **listener_environ()}
    options = Options(environ=environ, adapters="fake", notifier=RecordingNotifier())
    lifecycle = Lifecycle(options, Redactor())
    assert await lifecycle.startup()
    assert lifecycle.context.state is ServiceState.RUNNING
    assert lifecycle.context.adapters is not None
    await lifecycle.shutdown("SIGTERM")
    assert lifecycle.clean and good.stopped
    assert lifecycle.context.adapters is None
    with closing(open_read_only(home / "data/homesentinel.db")) as conn:
        rows = conn.execute(
            "SELECT integration, state, last_error_code FROM integration_health"
            " WHERE last_error_code IS NOT NULL"
        )
        assert [tuple(row) for row in rows] == [("deco", "disabled", "construct_error")]
