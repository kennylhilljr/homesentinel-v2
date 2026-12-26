"""The files in ``$HS_HOME/run``: the instance lock, the crash counter and the refusal note.

Spec 3.2 steps 0, 3 and 4.
"""

import fcntl
import json
import logging
import os
from contextlib import suppress
from pathlib import Path
from typing import Any

from homesentinel.timeutil import to_rfc3339

WINDOW_MS = 600_000
HOLD_AT_START = 4  # the fourth start in the window, which follows three crashes
CRASH_LOOP = "crash_loop"
_FILE_MODE = 0o600

_log = logging.getLogger(__name__)


def lock_path(home: Path) -> Path:
    return home / "run" / "homesentinel.lock"


def counter_path(home: Path) -> Path:
    return home / "run" / "crash-counter.json"


def refusal_path(home: Path) -> Path:
    return home / "run" / "startup-refused.json"


class AlreadyRunningError(Exception):
    """Another process holds the lock."""


class InstanceLock:
    """An exclusive ``flock`` on the lock file, which holds the PID of its owner.

    The file is never removed: a second process could hold a lock on the removed file while a
    third one locks a new file of the same name.
    """

    def __init__(self, path: Path) -> None:
        self._path = path
        self._descriptor: int | None = None

    def acquire(self) -> None:
        descriptor = os.open(self._path, os.O_RDWR | os.O_CREAT, _FILE_MODE)
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
            os.ftruncate(descriptor, 0)
            os.write(descriptor, f"{os.getpid()}\n".encode())
        except BlockingIOError:
            os.close(descriptor)
            raise AlreadyRunningError("another instance is running") from None
        except BaseException:
            os.close(descriptor)
            raise
        self._descriptor = descriptor

    def release(self) -> None:
        if self._descriptor is not None:
            os.close(self._descriptor)  # which drops the lock
            self._descriptor = None


def is_locked(path: Path) -> bool:
    """Tell whether a running instance holds the lock."""
    try:
        descriptor = os.open(path, os.O_RDWR)
    except OSError:
        return False
    try:
        fcntl.flock(descriptor, fcntl.LOCK_SH | fcntl.LOCK_NB)
    except BlockingIOError:
        return True
    finally:
        os.close(descriptor)
    return False


def _write_json(path: Path, value: object) -> None:
    temporary = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, _FILE_MODE)
    with open(descriptor, "w", encoding="utf-8") as file:
        json.dump(value, file)
        file.flush()
        os.fsync(file.fileno())
    os.replace(temporary, path)


def _read_json(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError):
        _log.warning("unreadable_run_file file=%s", path.name)
        return {}
    return value if isinstance(value, dict) else {}


def _starts(home: Path) -> list[int]:
    starts = _read_json(counter_path(home)).get("starts")
    return [at for at in starts if isinstance(at, int)] if isinstance(starts, list) else []


def record_start(home: Path, now_ms: int) -> int:
    """Append this start, and return how many unclean starts the window now holds."""
    recent = [at for at in _starts(home) if now_ms - WINDOW_MS < at <= now_ms]
    recent.append(now_ms)
    _write_json(counter_path(home), {"starts": recent})
    return len(recent)


def record_clean_shutdown(home: Path, started_ms: int) -> None:
    """Take this start out of the counter. Earlier crashes stay in it."""
    starts = _starts(home)
    if started_ms in starts:
        starts.remove(started_ms)
        _write_json(counter_path(home), {"starts": starts})


def write_refusal(home: Path, reason: str, now_ms: int, hint: str) -> None:
    _write_json(refusal_path(home), {"reason": reason, "at": to_rfc3339(now_ms), "hint": hint})


def refusal_reason(home: Path) -> str | None:
    reason = _read_json(refusal_path(home)).get("reason")
    return reason if isinstance(reason, str) else None


def remove_refusal(home: Path) -> None:
    refusal_path(home).unlink(missing_ok=True)


def clear_hold(home: Path) -> None:
    """Forget the crash count and the hold. ``hs service start`` calls this."""
    with suppress(FileNotFoundError):
        counter_path(home).unlink()
    remove_refusal(home)
