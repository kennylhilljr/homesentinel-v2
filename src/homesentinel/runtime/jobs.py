"""The jobs of the table in spec 3.5 whose handler exists.

Later units add theirs here: a job is registered only together with its handler.
"""

import asyncio
import json
import logging
import os
import shutil
from collections.abc import Awaitable, Callable, Sequence
from pathlib import Path
from urllib.parse import urlsplit

from homesentinel.config.schema import ServerSettings
from homesentinel.db.connection import ReadPool
from homesentinel.db.repos import audit
from homesentinel.db.repos.alerts import raise_alert
from homesentinel.db.writer import Writer
from homesentinel.runtime.scheduler import Daily, Interval, Job, JobOutcome, Scheduler
from homesentinel.timeutil import Clock

CHECKPOINT_INTERVAL_S = 600
POSTURE_AT = "04:20"
ANCHOR_AT = "00:05"
FUNNEL_COMMAND = ("funnel", "status", "--json")
# launchd gives a service a short PATH, which holds none of these.
TAILSCALE_PATHS = (
    "/usr/local/bin/tailscale",
    "/opt/homebrew/bin/tailscale",
    "/Applications/Tailscale.app/Contents/MacOS/Tailscale",
)
_COMMAND_TIMEOUT_S = 20.0

_log = logging.getLogger(__name__)

# Runs ``tailscale`` with these arguments and returns its output; ``None`` when there is no CLI.
type TailscaleRunner = Callable[[Sequence[str]], Awaitable[str | None]]


async def run_tailscale(arguments: Sequence[str]) -> str | None:
    program = shutil.which("tailscale") or next(
        (path for path in TAILSCALE_PATHS if os.access(path, os.X_OK)), None
    )
    if program is None:
        return None
    process = await asyncio.create_subprocess_exec(
        program,
        *arguments,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
    )
    try:
        output, _ = await asyncio.wait_for(process.communicate(), _COMMAND_TIMEOUT_S)
    finally:
        if process.returncode is None:
            process.kill()
    if process.returncode != 0:
        raise RuntimeError(f"tailscale exited with status {process.returncode}")
    return output.decode()


async def no_tailscale(arguments: Sequence[str]) -> str | None:
    """The runner of fake mode, which must not ask the real Tailscale."""
    return None


def _configs(node: object) -> list[dict[str, object]]:
    """Return the serve configuration and those of its foreground sessions."""
    if not isinstance(node, dict):
        raise ValueError("the funnel status is not a JSON object")
    found = [node]
    for session in (node.get("Foreground") or {}).values():
        found.extend(_configs(session))
    return found


def _is_ours(target: str, ports: set[int], socket: str | None) -> bool:
    """Tell whether a proxy target of Tailscale is one of the listeners of the service."""
    if target.startswith("unix:"):
        if socket is None:
            return False
        path = target.removeprefix("unix:")
        return os.path.normpath("/" + path.lstrip("/")) == os.path.normpath(socket)
    if target.isdigit():
        return int(target) in ports
    url = urlsplit(target if "://" in target else f"//{target}")
    host = url.hostname or ""
    loopback = host in ("localhost", "::1") or host.startswith("127.")
    return loopback and url.port in ports


def funnels_service(status: str, server: ServerSettings) -> bool:
    """Tell whether ``tailscale funnel status --json`` shows a Funnel that reaches the service.

    Raises ``ValueError`` when the output has another shape.
    """
    configs = _configs(json.loads(status or "{}"))
    # Only one of the two proxy listeners exists; something else may use the other endpoint.
    ports, socket = {server.port}, None
    if server.proxy_listener == "tcp":
        ports.add(server.proxy_port)
    else:
        socket = str(Path(server.proxy_socket))
    try:
        funneled = {
            str(name)
            for config in configs
            for name, allowed in (config.get("AllowFunnel") or {}).items()  # type: ignore[attr-defined]
            if allowed
        }
        funneled_ports = {name.rpartition(":")[2] for name in funneled}
        targets: list[str] = []
        for config in configs:
            for name, site in (config.get("Web") or {}).items():  # type: ignore[attr-defined]
                if name in funneled:
                    handlers = (site.get("Handlers") or {}).values()
                    targets.extend(handler.get("Proxy") or "" for handler in handlers)
            for port, forward in (config.get("TCP") or {}).items():  # type: ignore[attr-defined]
                if port in funneled_ports:
                    targets.append(forward.get("TCPForward") or "")
        return any(target and _is_ours(target, ports, socket) for target in targets)
    except AttributeError:
        raise ValueError("the funnel status has an unknown shape") from None


def posture_check(
    *, writer: Writer, server: ServerSettings, clock: Clock, runner: TailscaleRunner
) -> Callable[[], Awaitable[JobOutcome]]:
    """Return the handler of ``security.posture_check`` (platform FR-28.1)."""

    async def handler() -> JobOutcome:
        status = await runner(FUNNEL_COMMAND)
        if status is None:
            return JobOutcome(detail="no tailscale CLI")
        if not funnels_service(status, server):
            return JobOutcome()
        await writer.write(
            raise_alert(
                type="funnel_detected",
                severity="critical",
                dedupe_key="funnel_detected:service",
                title="Tailscale Funnel exposes HomeSentinel to the internet",
                detail="Turn it off with `tailscale funnel reset`, then set up serve again.",
                clock=clock,
            )
        )
        _log.error("funnel_detected", extra={"job": "security.posture_check"})
        return JobOutcome(detail="funnel detected")

    return handler


def audit_anchor(reads: ReadPool) -> Callable[[], Awaitable[JobOutcome]]:
    """Return the handler of ``audit.anchor``: the head of the chain goes to the log (spec 8.6)."""

    def read() -> tuple[int, str]:
        with reads.connection() as conn:
            return audit.head(conn)

    async def handler() -> JobOutcome:
        seq, head_hash = await asyncio.to_thread(read)
        _log.info(
            "audit_anchor audit_head_seq=%d audit_head_hash=%s",
            seq,
            head_hash,
            extra={"job": "audit.anchor"},
        )
        return JobOutcome()

    return handler


def register_jobs(
    scheduler: Scheduler,
    *,
    writer: Writer,
    reads: ReadPool,
    server: ServerSettings,
    clock: Clock,
    tailscale: TailscaleRunner,
) -> None:
    async def checkpoint() -> JobOutcome:
        complete = await writer.checkpoint()
        return JobOutcome(detail=None if complete else "busy")

    scheduler.register(
        Job(
            id="db.checkpoint",
            schedule=Interval(CHECKPOINT_INTERVAL_S),
            handler=checkpoint,
            timeout_s=30,
        )
    )
    scheduler.register(
        Job(
            id="security.posture_check",
            schedule=Daily(POSTURE_AT),
            handler=posture_check(writer=writer, server=server, clock=clock, runner=tailscale),
            timeout_s=30,
            run_at_start=True,
        )
    )
    scheduler.register(
        Job(id="audit.anchor", schedule=Daily(ANCHOR_AT), handler=audit_anchor(reads), timeout_s=10)
    )
