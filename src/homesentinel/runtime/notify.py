"""macOS notifications. M1-08 extends this."""

import asyncio
import logging
from dataclasses import dataclass, field
from typing import Protocol

OSASCRIPT = "/usr/bin/osascript"
TIMEOUT_S = 5.0

# The texts are arguments of the script, never part of it, so nothing in them can run.
_SCRIPT = (
    "on run argv",
    "display notification (item 2 of argv) with title (item 1 of argv)",
    "end run",
)

_log = logging.getLogger(__name__)


class Notifier(Protocol):
    async def notify(self, title: str, message: str) -> None:
        """Ask for a notification. Never raises for a failure to show it."""
        ...


class OsascriptNotifier:
    def __init__(self, program: str = OSASCRIPT, timeout_s: float = TIMEOUT_S) -> None:
        self._program = program
        self._timeout_s = timeout_s

    async def notify(self, title: str, message: str) -> None:
        script = [part for line in _SCRIPT for part in ("-e", line)]
        try:
            process = await asyncio.create_subprocess_exec(
                self._program,
                *script,
                title,
                message,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
            )
            try:
                status = await asyncio.wait_for(process.wait(), self._timeout_s)
            finally:
                if process.returncode is None:
                    process.kill()
        except (OSError, TimeoutError) as error:
            _log.warning("notification_failed error=%s", type(error).__name__)
            return
        if status != 0:
            _log.warning("notification_failed status=%d", status)


@dataclass
class RecordingNotifier:
    """The fake: keeps what was asked for, and logs it, for tests and fake mode."""

    sent: list[tuple[str, str]] = field(default_factory=list)

    async def notify(self, title: str, message: str) -> None:
        self.sent.append((title, message))
        _log.info("notification_requested title=%s message=%s", title, message)
