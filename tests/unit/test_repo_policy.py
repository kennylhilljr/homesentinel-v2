"""Policies on the content of the repository."""

import ipaddress
import json
import os
import re
import tomllib
from collections.abc import Iterator
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[2]

PRIVATE_NETWORKS = [
    ipaddress.ip_network(net) for net in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")
]
FIXTURE_NETWORK = ipaddress.ip_network("10.77.0.0/24")
IPV4 = re.compile(r"(?<![\w.])(?:[0-9]{1,3}\.){3}[0-9]{1,3}(?![\w]|\.[0-9])")

# Code and configuration that ships or builds the product. Documents may name the fixture subnet.
SHIPPED = ("src", "web", "deploy", ".github")
FIXTURES_ALLOWED = ("web/e2e",)
NOT_SOURCE = {"node_modules", "dist", "web_dist", "__pycache__", "coverage"}


def _files(root: Path, *folders: str) -> Iterator[tuple[str, str]]:
    """Yield the relative path and text of every source file in the folders."""
    for folder in folders:
        for parent, names, files in os.walk(root / folder):
            names[:] = [name for name in names if name not in NOT_SOURCE]
            for name in files:
                path = Path(parent, name)
                yield path.relative_to(root).as_posix(), path.read_text(errors="replace")


def _addresses(text: str) -> Iterator[ipaddress.IPv4Address]:
    for match in IPV4.finditer(text):
        try:
            yield ipaddress.IPv4Address(match.group())
        except ValueError:
            continue


def private_ip_literals(root: Path) -> list[str]:
    return [
        f"{path}: {address}"
        for path, text in _files(root, "src")
        if path != "src/homesentinel/config/schema.py"
        for address in _addresses(text)
        if any(address in network for network in PRIVATE_NETWORKS)
    ]


def misplaced_fixture_addresses(root: Path) -> list[str]:
    return [
        f"{path}: {address}"
        for path, text in _files(root, *SHIPPED)
        if not path.startswith(tuple(f"{folder}/" for folder in FIXTURES_ALLOWED))
        for address in _addresses(text)
        if address in FIXTURE_NETWORK
    ]


def test_at_plat_28_no_private_ip_literal_in_src() -> None:
    assert private_ip_literals(ROOT) == []


def test_at_plat_28_fixture_subnet_only_in_test_folders() -> None:
    assert misplaced_fixture_addresses(ROOT) == []


def _plant(root: Path, path: str, text: str) -> None:
    file = root / path
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(text)


# Private addresses to plant, built here so that the secret scan of the repository stays clean.
HOME, OFFICE, NET = (
    ".".join(part)
    for part in (["192", "168", "1", "1"], ["172", "31", "255", "1"], ["10", "0", "0", "0"])
)


def test_at_plat_28_a_planted_literal_is_found(tmp_path: Path) -> None:
    _plant(tmp_path, "src/homesentinel/a.py", f'HOST = "{HOME}"\nNET = "{NET}/8"\n')
    _plant(tmp_path, "src/homesentinel/b.sql", f"-- see {OFFICE}.\n")
    _plant(tmp_path, "src/homesentinel/config/schema.py", f'EXAMPLE = "{HOME}"\n')
    _plant(
        tmp_path,
        "src/homesentinel/ok.py",
        'A = "127.0.0.1"; B = "192.0.2.1"; C = "172.32.0.1"; D = "1.10.0.0.1"; E = "10.0.0.999"\n',
    )
    assert sorted(private_ip_literals(tmp_path)) == [
        f"src/homesentinel/a.py: {NET}",
        f"src/homesentinel/a.py: {HOME}",
        f"src/homesentinel/b.sql: {OFFICE}",
    ]


def test_at_plat_28_a_misplaced_fixture_address_is_found(tmp_path: Path) -> None:
    bad = ["deploy/x.toml", "src/homesentinel/config/schema.py", "web/src/a.ts"]
    allowed = ["fixtures/a.json", "tests/a.py", "tools/a.py", "web/e2e/settings.e2e.toml"]
    for path in bad + allowed:
        _plant(tmp_path, path, 'router = "10.77.0.1"\n')
    assert sorted(misplaced_fixture_addresses(tmp_path)) == [f"{path}: 10.77.0.1" for path in bad]


TELEMETRY = re.compile(
    r"telemetry|analytics|sentry|posthog|mixpanel|amplitude|datadog|ddtrace|dd-trace|newrelic"
    r"|new-relic|bugsnag|rollbar|honeybadger|airbrake|raygun|logrocket|fullstory|hotjar|heap-api"
    r"|applicationinsights|crashlytics|scarf|segment-|@segment/|statsd|matomo|plausible|elastic-apm"
    r"|logfire"
)


def _python_packages(text: str) -> list[str]:
    return [package["name"] for package in tomllib.loads(text)["package"]]


def _npm_packages(text: str) -> list[str]:
    paths = [path for path in json.loads(text)["packages"] if path]
    return [path.rpartition("node_modules/")[2] for path in paths]


LOCKFILES = {"uv.lock": _python_packages, "web/package-lock.json": _npm_packages}


def telemetry_packages(names: list[str]) -> list[str]:
    return [name for name in names if TELEMETRY.search(name.lower().replace("_", "-"))]


@pytest.mark.parametrize("lockfile", LOCKFILES)
def test_at_plat_75_no_telemetry_package_is_locked(lockfile: str) -> None:
    path = ROOT / lockfile
    if not path.exists():
        pytest.skip(f"{lockfile} does not exist yet")
    names = LOCKFILES[lockfile](path.read_text())
    assert names
    assert telemetry_packages(names) == []


def test_at_plat_75_planted_packages_are_found() -> None:
    python = '[[package]]\nname = "sentry-sdk"\n[[package]]\nname = "httpx"\n'
    npm = json.dumps(
        {
            "packages": {
                "": {},
                "node_modules/react": {},
                "node_modules/a/node_modules/@opentelemetry/api": {},
                "node_modules/@segment/analytics-node": {},
            }
        }
    )
    assert telemetry_packages(_python_packages(python)) == ["sentry-sdk"]
    assert telemetry_packages(_npm_packages(npm)) == [
        "@opentelemetry/api",
        "@segment/analytics-node",
    ]


def test_direct_dependencies_are_exact_and_match_the_lockfile() -> None:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text())
    locked = {
        package["name"]: package["version"]
        for package in tomllib.loads((ROOT / "uv.lock").read_text())["package"]
    }
    for requirement in project["project"]["dependencies"] + project["dependency-groups"]["dev"]:
        name, _, version = requirement.partition("==")
        assert locked[name] == version, requirement
