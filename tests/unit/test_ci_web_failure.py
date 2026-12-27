"""A failing frontend unit test fails tools/ci.sh (dashboard FR-36.27).

The script runs in a scratch repository with a stand-in npm, so nothing changes in this one.
"""

import json
import os
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[2]
UNIT_TESTS = "--prefix web run test -- --run --coverage"


def _ci(folder: Path, npm_fails_on: str, *arguments: str) -> tuple[int, list[str], str]:
    repo, stubs, log = folder / "repo", folder / "bin", folder / "log"
    (repo / "tools").mkdir(parents=True)
    (repo / "web").mkdir()
    (repo / "tools/ci.sh").write_text((ROOT / "tools/ci.sh").read_text())
    stubs.mkdir()
    bodies = {
        "npm": 'echo "$*" >> "$NPM_LOG"\n[ "$*" != "$NPM_FAILS_ON" ]',
        "uv": "exit 0",
        "uname": "echo Linux",
    }
    for name, body in bodies.items():
        (stubs / name).write_text(f"#!/bin/sh\n{body}\n")
        (stubs / name).chmod(0o755)
    log.write_text("")
    done = subprocess.run(
        ["bash", "tools/ci.sh", *arguments],
        cwd=repo,
        env={
            "PATH": f"{stubs}{os.pathsep}/usr/bin{os.pathsep}/bin",
            "NPM_LOG": str(log),
            "NPM_FAILS_ON": npm_fails_on,
        },
        capture_output=True,
        text=True,
        check=False,
    )
    return done.returncode, log.read_text().splitlines(), done.stdout


@pytest.mark.at("AT-UI-39")
@pytest.mark.parametrize("arguments", [[], ["--job", "web"]])
def test_at_ui_39_a_failing_frontend_unit_test_fails_ci(
    tmp_path: Path, arguments: list[str]
) -> None:
    code, steps, output = _ci(tmp_path, UNIT_TESTS, *arguments)
    assert code != 0
    assert steps[-1] == UNIT_TESTS
    assert "ci.sh: passed" not in output


@pytest.mark.at("AT-UI-39")
def test_at_ui_39_the_same_run_passes_when_the_unit_tests_pass(tmp_path: Path) -> None:
    code, steps, output = _ci(tmp_path, "nothing fails")
    assert code == 0
    assert UNIT_TESTS in steps
    assert "ci.sh: passed" in output


@pytest.mark.at("AT-UI-39")
def test_at_ui_39_the_test_script_cannot_hide_a_failure() -> None:
    """The stand-in replaces the script, so the script itself must pass on the result of Vitest."""
    package = json.loads((ROOT / "web/package.json").read_text())
    assert package["scripts"]["test"] == (
        "TMPDIR=./node_modules VITEST_SKIP_INSTALL_CHECKS=1 vitest"
    )
    assert "passWithNoTests" not in (ROOT / "web/vitest.config.ts").read_text()


def test_every_frontend_package_comes_from_the_registry() -> None:
    """A copy of a package in this repository could not be reviewed or audited like the others."""
    package = json.loads((ROOT / "web/package.json").read_text())
    lock = json.loads((ROOT / "web/package-lock.json").read_text())
    wanted = package["dependencies"] | package["devDependencies"]
    assert [name for name, version in wanted.items() if not version[0].isdigit()] == []
    assert [
        name
        for name, entry in lock["packages"].items()
        if name  # the empty name is the project itself
        and not entry.get("inBundle")
        and not (
            entry.get("resolved", "").startswith("https://registry.npmjs.org/")
            and entry.get("integrity", "").startswith("sha512-")
        )
    ] == []
