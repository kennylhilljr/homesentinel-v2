"""The System endpoints (spec 6.5).

Status reports the parts that exist and null for the rest. A unit that adds a part fills its field.
"""

import asyncio
import platform
import sqlite3
from typing import TYPE_CHECKING, Any

from fastapi import APIRouter, Request
from pydantic import BaseModel

from homesentinel.adapters import registry
from homesentinel.api.errors import ApiError
from homesentinel.timeutil import to_rfc3339
from homesentinel.version import __version__

if TYPE_CHECKING:
    from homesentinel.runtime.lifecycle import Context

router = APIRouter(tags=["System"])


class Healthz(BaseModel):
    ok: bool


class Version(BaseModel):
    version: str
    schema_version: int
    git_sha: str | None
    python: str
    ui_build: str | None


class ServiceStatus(BaseModel):
    state: str
    version: str
    mode: str
    started_at: str
    uptime_s: int
    schema_version: int


class IntegrationStatus(BaseModel):
    name: str
    enabled: bool
    state: str
    breaker: str
    last_success_at: str | None


class AlertCounts(BaseModel):
    open: int
    unseen: int


class JobStatus(BaseModel):
    job: str
    last_status: str | None
    last_run_at: str | None
    next_run_at: str | None


class DatabaseStatus(BaseModel):
    size_bytes: int
    writer_queue_depth: int
    last_backup_at: str | None
    last_integrity: str | None


class Status(BaseModel):
    service: ServiceStatus
    presence: dict[str, Any] | None
    integrations: list[IntegrationStatus]
    alerts: AlertCounts
    actions: dict[str, Any] | None
    jobs: list[JobStatus]
    health_score: dict[str, Any] | None
    database: DatabaseStatus


def _context(request: Request) -> "Context":
    context: Context = request.app.state.context
    return context


def _time(ms: int | None) -> str | None:
    return None if ms is None else to_rfc3339(ms)


@router.get("/healthz")
async def healthz() -> Healthz:
    return Healthz(ok=True)


@router.get("/version")
async def version(request: Request) -> Version:
    return Version(
        version=__version__,
        schema_version=_context(request).schema_version,
        git_sha=None,
        python=platform.python_version(),
        ui_build=None,
    )


@router.get("/status")
async def status(request: Request) -> Status:
    context = _context(request)
    loaded, reads, writer = context.loaded, context.reads, context.writer
    if loaded is None or reads is None or writer is None:  # the shutdown clears them
        raise ApiError("stopping", "The service is stopping")

    def read() -> tuple[AlertCounts, dict[str, sqlite3.Row], int]:
        with reads.connection() as conn:
            alerts = conn.execute(
                "SELECT COUNT(*) FILTER (WHERE status = 'open'),"
                " COUNT(*) FILTER (WHERE seen_at IS NULL) FROM alerts"
                " WHERE status IN ('open','acknowledged','snoozed')"
            ).fetchone()
            runs = conn.execute(
                "SELECT job, status, started_at FROM job_runs WHERE id IN"
                " (SELECT MAX(id) FROM job_runs GROUP BY job)"
            ).fetchall()
        size = (context.home / "data" / "homesentinel.db").stat().st_size
        counts = AlertCounts(open=alerts[0], unseen=alerts[1])
        return counts, {row["job"]: row for row in runs}, size

    alerts, runs, size = await asyncio.to_thread(read)
    return Status(
        service=ServiceStatus(
            state=context.state,
            version=__version__,
            mode=loaded.settings.runtime.mode,
            started_at=to_rfc3339(context.started_at),
            uptime_s=max(context.clock.now_ms() - context.started_at, 0) // 1000,
            schema_version=context.schema_version,
        ),
        presence=None,
        integrations=await _integrations(context),
        alerts=alerts,
        actions=None,
        jobs=_jobs(context, runs),
        health_score=None,
        database=DatabaseStatus(
            size_bytes=size,
            writer_queue_depth=writer.queue_depth,
            last_backup_at=None,
            last_integrity="ok",  # the check at startup, without which the service does not run
        ),
    )


async def _integrations(context: "Context") -> list[IntegrationStatus]:
    runner, found = context.adapters, []
    if runner is None:
        return []
    for entry in registry.ADAPTERS:
        try:
            health = await runner.health(entry.name)
        except KeyError:  # built only while it is enabled
            continue
        found.append(
            IntegrationStatus(
                name=entry.name,
                enabled=health.enabled,
                state=health.state,
                breaker=health.breaker,
                last_success_at=_time(health.last_success_at),
            )
        )
    return found


def _jobs(context: "Context", runs: dict[str, sqlite3.Row]) -> list[JobStatus]:
    scheduler = context.scheduler
    if scheduler is None:  # it starts after the listeners
        return []
    planned = context.state != "starting"
    found = []
    for job in scheduler.job_ids:
        last = runs.get(job)
        found.append(
            JobStatus(
                job=job,
                last_status=None if last is None else last["status"],
                last_run_at=None if last is None else to_rfc3339(last["started_at"]),
                next_run_at=to_rfc3339(scheduler.next_run(job)) if planned else None,
            )
        )
    return found
