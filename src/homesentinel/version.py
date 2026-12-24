"""Package version and the check for the pinned Python version.

Keep this module importable on other Python versions, so that the check can print its message.
"""

from __future__ import annotations

import sys

__version__ = "2.0.0.dev0"

PINNED_PYTHON = (3, 12)


def check_python_version(running: tuple[int, int] | None = None) -> None:
    """Exit with a message when the interpreter is not the pinned minor version.

    The service and the CLI call this before they import anything else (NFR-9.61).
    """
    major, minor = running if running is not None else sys.version_info[:2]
    if (major, minor) != PINNED_PYTHON:
        pinned = ".".join(str(part) for part in PINNED_PYTHON)
        raise SystemExit(
            f"HomeSentinel needs Python {pinned}, but this is Python {major}.{minor}. "
            f"Run it with Python {pinned}."
        )
