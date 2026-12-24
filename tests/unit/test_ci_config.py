"""The CI workflow, tools/ci.sh and the rules of tests/conftest.py."""

import asyncio
import os
import re
import shutil
import socket
import subprocess
import sys
import tomllib
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[2]
JOBS = ["python", "web", "e2e", "docs-truth", "macos"]


def workflow() -> str:
    """Return the text of ci.yml, or of the patch that adds it while the owner has not."""
    path = ROOT / ".github/workflows/ci.yml"
    if path.exists():
        return path.read_text()
    patch = (ROOT / "docs/handover/ci-workflow.patch").read_text()
    body = patch.partition("\n@@ ")[2].splitlines()[1:]
    return "".join(f"{line[1:]}\n" for line in body if line.startswith("+"))


def workflow_jobs() -> dict[str, str]:
    parts = re.split(r"^  ([a-z0-9-]+):\n", workflow().partition("\njobs:\n")[2], flags=re.M)
    return dict(zip(parts[1::2], parts[2::2], strict=True))


# Workflow


def test_at_plat_30_every_job_has_a_time_limit() -> None:
    jobs = workflow_jobs()
    assert sorted(jobs) == sorted(JOBS)
    for name, body in jobs.items():
        limits = re.findall(r"^    timeout-minutes: ([0-9]+)$", body, flags=re.M)
        assert [int(limit) <= 10 for limit in limits] == [True], name


def test_at_plat_79_runs_on_main_and_on_pull_requests() -> None:
    triggers = workflow().partition("\non:\n")[2].partition("\n\n")[0]
    assert triggers == "  push:\n    branches: [main]\n  pull_request:"


def test_at_plat_79_every_workflow_job_runs_its_pipeline_job() -> None:
    for name, body in workflow_jobs().items():
        assert re.findall(r"^      - run: (.+)$", body, flags=re.M) == [
            f"bash tools/ci.sh --job {name}"
        ]
        assert "continue-on-error" not in body
        assert not re.search(r"^ +if:", body, flags=re.M)


def test_at_plat_80_workflow_uses_both_pin_files() -> None:
    assert re.fullmatch(r"3\.12\.[0-9]+\n", (ROOT / ".python-version").read_text())
    assert re.fullmatch(r"22\.[0-9]+\.[0-9]+\n", (ROOT / ".nvmrc").read_text())
    text = workflow()
    # uv reads .python-version by itself, unless one of these overrides it.
    assert not re.search(r"python-version:|UV_PYTHON|setup-python", text)
    assert not re.search(r"node-version:", text)
    for name, body in workflow_jobs().items():
        assert ("astral-sh/setup-uv@" in body) == (name != "web")
        assert ("node-version-file: .nvmrc" in body) == (name in ("web", "e2e"))


# tools/ci.sh, run in a scratch repository with stand-ins that record each command

PYTEST = "uv run pytest -m not macos and not live --cov=homesentinel --cov-fail-under=85"
PYTHON_STEPS = [
    "uv sync --frozen",
    "uv run ruff check .",
    "uv run ruff format --check .",
    "uv run mypy --strict src",
    PYTEST,
]
WEB_STEPS = [
    "npm --prefix web ci",
    "npm --prefix web run lint",
    "npm --prefix web run typecheck",
    "npm --prefix web run test -- --run --coverage",
    "npm --prefix web run build",
]
E2E_STEPS = [
    "uv sync --frozen",
    "npm --prefix web ci",
    "npm --prefix web run build",
    "uv run python tools/build_web.py",
    "npx playwright install --with-deps chromium webkit",
    "npx playwright test",
]
DOCS_STEPS = [
    "uv sync --frozen",
    "uv run python tools/gen_openapi.py --check",
    "uv run python tools/gen_reference.py --check",
    "uv run python tools/check_docs_truth.py",
    "uv run python tools/scan_secrets.py .",
]
MACOS_STEPS = ["uv sync --frozen", "uv run pytest -m macos and not live -q"]

JOB_STEPS = {
    "python": PYTHON_STEPS,
    "web": WEB_STEPS,
    "e2e": E2E_STEPS,
    "docs-truth": DOCS_STEPS,
    "macos": MACOS_STEPS,
}


class Pipeline:
    def __init__(self, folder: Path) -> None:
        self.repo = folder / "repo"
        self.bin = folder / "bin"
        self.log = folder / "log"
        self.add("tools/ci.sh", (ROOT / "tools/ci.sh").read_text())
        self.bin.mkdir()
        for name in ("uv", "npm", "npx"):
            self.stand_in(
                name,
                f'line="{name} $*"\necho "$line" >> "$CI_LOG"\n'
                'case "$line" in *"$FAIL_ON"*) exit "$FAIL_CODE" ;; esac',
            )
        self.stand_in("uname", "echo Linux")

    def stand_in(self, name: str, body: str) -> None:
        script = self.bin / name
        script.write_text(f"#!/bin/sh\n{body}\n")
        script.chmod(0o755)

    def add(self, path: str, text: str = "") -> None:
        file = self.repo / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(text)

    def add_everything(self) -> None:
        self.add("web/e2e/overview.spec.ts")
        for tool in ("build_web", "gen_openapi", "gen_reference", "check_docs_truth"):
            self.add(f"tools/{tool}.py")
        self.add("tools/scan_secrets.py")

    def run(
        self, *arguments: str, fail_on: str = "nothing fails", code: int = 1
    ) -> tuple[int, list[str], str]:
        self.log.write_text("")
        env = {
            "PATH": f"{self.bin}{os.pathsep}/usr/bin{os.pathsep}/bin",
            "CI_LOG": str(self.log),
            "FAIL_ON": fail_on,
            "FAIL_CODE": str(code),
        }
        done = subprocess.run(
            ["bash", "tools/ci.sh", *arguments],
            cwd=self.repo,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        return done.returncode, self.log.read_text().splitlines(), done.stdout


@pytest.fixture
def pipeline(tmp_path: Path) -> Pipeline:
    return Pipeline(tmp_path)


def test_at_plat_79_ci_script_runs_every_step(pipeline: Pipeline) -> None:
    pipeline.add_everything()
    linux = PYTHON_STEPS + WEB_STEPS + E2E_STEPS + DOCS_STEPS
    code, steps, output = pipeline.run()
    assert (code, steps) == (0, linux)
    assert "not on macOS" in output
    pipeline.stand_in("uname", "echo Darwin")
    assert pipeline.run()[:2] == (0, linux + MACOS_STEPS)


def test_at_plat_79_backend_run_covers_the_security_and_contract_suites() -> None:
    """The contract suite, socket test and canary scan are pytest folders under tests/."""
    options = tomllib.loads((ROOT / "pyproject.toml").read_text())["tool"]["pytest"]["ini_options"]
    assert options["testpaths"] == ["tests"]
    assert not {"norecursedirs", "collect_ignore"} & options.keys()
    assert not [option for option in options["addopts"] if "ignore" in option]


@pytest.mark.parametrize(("job", "expected"), list(JOB_STEPS.items()))
def test_one_job_runs_only_its_steps(pipeline: Pipeline, job: str, expected: list[str]) -> None:
    pipeline.add_everything()
    assert pipeline.run("--job", job)[:2] == (0, expected)


def test_python_only_runs_the_python_job(pipeline: Pipeline) -> None:
    pipeline.add_everything()
    assert pipeline.run("--python-only")[:2] == (0, PYTHON_STEPS)


def test_missing_parts_pass_with_a_notice(pipeline: Pipeline) -> None:
    code, steps, output = pipeline.run()
    assert (code, steps) == (0, [*PYTHON_STEPS, "uv sync --frozen"])
    for part in ("web/ does", "web/e2e has", "gen_openapi", "gen_reference", "scan_secrets"):
        assert re.search(rf"^notice: .*{part}", output, flags=re.M), part


def test_e2e_is_skipped_while_it_has_no_spec_files(pipeline: Pipeline) -> None:
    pipeline.add("web/e2e/settings.e2e.toml")
    code, steps, output = pipeline.run("--job", "e2e")
    assert (code, steps) == (0, [])
    assert "no spec files" in output


@pytest.mark.parametrize(
    ("job", "step"), [(job, step) for job, steps in JOB_STEPS.items() for step in steps]
)
def test_a_failing_step_fails_and_stops_its_job(pipeline: Pipeline, job: str, step: str) -> None:
    pipeline.add_everything()
    code, steps, output = pipeline.run("--job", job, fail_on=step)
    assert code == 1
    assert steps[-1] == step
    assert "passed" not in output


def test_a_failing_job_stops_the_full_pipeline(pipeline: Pipeline) -> None:
    pipeline.add_everything()
    code, steps, _ = pipeline.run(fail_on="run typecheck")
    assert (code, steps) == (1, PYTHON_STEPS + WEB_STEPS[:3])


def test_only_pytest_exit_code_5_counts_as_no_tests(pipeline: Pipeline) -> None:
    code, _, output = pipeline.run("--job", "python", fail_on="run pytest", code=5)
    assert code == 0
    assert "collected no tests" in output
    assert pipeline.run("--job", "python", fail_on="run pytest", code=2)[0] == 2
    assert pipeline.run("--job", "python", fail_on="run mypy", code=5)[0] == 5


@pytest.mark.parametrize("arguments", [["--job"], ["--job", "x"], ["--python"], [""]])
def test_wrong_arguments_run_nothing(pipeline: Pipeline, arguments: list[str]) -> None:
    assert pipeline.run(*arguments)[:2] == (2, [])


# tests/conftest.py


@pytest.mark.parametrize("address", ["192.0.2.1", "0.0.0.0", "2001:db8::1"])  # noqa: S104
def test_at_plat_30_connections_beyond_loopback_are_refused(address: str) -> None:
    family = socket.AF_INET6 if ":" in address else socket.AF_INET
    with (
        socket.socket(family, socket.SOCK_STREAM) as stream,
        socket.socket(family, socket.SOCK_DGRAM) as datagram,
    ):
        for send in (
            lambda: stream.connect((address, 9)),
            lambda: stream.connect_ex((address, 9)),
            lambda: datagram.sendto(b"x", (address, 9)),
            lambda: datagram.sendmsg([b"x"], [], 0, (address, 9)),
        ):
            with pytest.raises(RuntimeError, match="network guard"):
                send()


def test_at_plat_30_name_lookups_are_refused() -> None:
    for look_up in (
        lambda: socket.create_connection(("host.example.invalid", 443), timeout=1),
        lambda: socket.gethostbyname("host.example.invalid"),
    ):
        with pytest.raises(RuntimeError, match="network guard"):
            look_up()


async def test_at_plat_30_asyncio_connections_are_refused() -> None:
    for host in ("192.0.2.1", "host.example.invalid"):
        with pytest.raises(RuntimeError, match="network guard"):
            await asyncio.open_connection(host, 443)


def test_loopback_connections_work() -> None:
    with socket.create_server(("127.0.0.1", 0)) as server:
        port = server.getsockname()[1]
        for host in ("127.0.0.1", "localhost"):
            socket.create_connection((host, port), timeout=1).close()


def _run_pytest(folder: Path, source: str, *arguments: str, live: bool = False) -> ET.Element:
    """Run the source with this repository's conftest.py and settings; return the JUnit suite."""
    shutil.copy(ROOT / "tests/conftest.py", folder)
    shutil.copy(ROOT / "pyproject.toml", folder)
    (folder / "test_sample.py").write_text(source)
    env = {key: value for key, value in os.environ.items() if key != "HS_LIVE"}
    subprocess.run(
        [sys.executable, "-m", "pytest", "test_sample.py", "--junitxml=out.xml", *arguments],
        cwd=folder,
        env=env | ({"HS_LIVE": "1"} if live else {}),
        capture_output=True,
        check=False,
    )
    suite = ET.parse(folder / "out.xml").getroot().find("testsuite")  # noqa: S314
    assert suite is not None
    return suite


@pytest.mark.slow
def test_at_marker_ids_reach_the_junit_file(tmp_path: Path) -> None:
    suite = _run_pytest(
        tmp_path,
        "import pytest\n"
        '@pytest.mark.at("AT-PLAT-01", "AT-UI-02")\n'
        "def test_marked(): pass\n"
        "def test_plain(): pass\n",
    )
    found = {
        case.get("name"): [(p.get("name"), p.get("value")) for p in case.iter("property")]
        for case in suite.iter("testcase")
    }
    assert found == {"test_marked": [("at_ids", "AT-PLAT-01 AT-UI-02")], "test_plain": []}


LIVE_SOURCE = """
import socket, pytest

@pytest.mark.live
def test_live():
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        try:
            s.connect(("192.0.2.1", 9))  # sends nothing for UDP
        except OSError:
            pass  # no route here; the guard raises another type
"""


@pytest.mark.slow
@pytest.mark.parametrize(
    ("arguments", "live", "tests", "skipped"),
    [([], True, 0, 0), (["-m", "live"], False, 1, 1), (["-m", "live"], True, 1, 0)],
)
def test_live_checks_need_the_marker_option_and_hs_live(
    tmp_path: Path, arguments: list[str], live: bool, tests: int, skipped: int
) -> None:
    suite = _run_pytest(tmp_path, LIVE_SOURCE, *arguments, live=live)
    counts = {key: suite.get(key) for key in ("tests", "skipped", "failures", "errors")}
    assert counts == {
        "tests": str(tests),
        "skipped": str(skipped),
        "failures": "0",
        "errors": "0",
    }
