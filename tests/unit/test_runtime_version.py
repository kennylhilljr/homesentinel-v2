import tomllib
from pathlib import Path

import pytest

import homesentinel
from homesentinel.version import PINNED_PYTHON, check_python_version

ROOT = Path(__file__).parents[2]


@pytest.mark.parametrize("running", [(3, 11), (3, 13), (4, 12)])
def test_at_plat_32_another_minor_version_exits_naming_the_pin(running: tuple[int, int]) -> None:
    with pytest.raises(SystemExit) as stopped:
        check_python_version(running)
    # A text code makes Python print it to stderr and exit with status 1.
    assert isinstance(stopped.value.code, str)
    assert "needs Python 3.12" in stopped.value.code
    assert f"{running[0]}.{running[1]}" in stopped.value.code


def test_at_plat_32_the_pinned_version_passes() -> None:
    check_python_version((3, 12))
    check_python_version()


def test_version_and_python_pin_match_the_package_files() -> None:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]
    pin = ".".join(str(part) for part in PINNED_PYTHON)
    assert homesentinel.__version__ == project["version"]
    assert project["requires-python"] == f"=={pin}.*"
    assert (ROOT / ".python-version").read_text().startswith(f"{pin}.")
