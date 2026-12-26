"""The in-process scheduler (spec 3.4).

``tick`` starts what is due and cancels what is over its timeout, by the injected clock only;
``run`` calls it about once a second. A sleep or any other gap therefore needs no special case:
at the next tick each job that is due runs once.
"""

import asyncio
import logging
import random
import sqlite3
import zoneinfo
from collections.abc import Awaitable, Callable, Iterator
from dataclasses import dataclass, field
from datetime import datetime, timedelta, tzinfo
from typing import Any

from homesentinel.db.connection import ReadPool
from homesentinel.db.repos import jobs as job_runs
from homesentinel.db.repos.alerts import raise_alert
from homesentinel.db.writer import Writer, WriteResult
from homesentinel.runtime.logging import correlate
from homesentinel.timeutil import Clock

TICK_S = 0.5
START_SPREAD_MS = 10_000
JITTER = 0.1
CANCEL_GRACE_S = 0.5  # real time, for a handler to end after it was cancelled
CANCEL_LIMIT_S = CANCEL_GRACE_S + 0.5  # the same, with the bookkeeping after it
WEEKDAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")

_log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Interval:
    seconds: int


@dataclass(frozen=True)
class Daily:
    at: str  # HH:MM, local time

    def days(self, today: datetime) -> Iterator[datetime]:
        for offset in (1, 0, -1, -2):
            yield today + timedelta(days=offset)


@dataclass(frozen=True)
class Weekly:
    day: str  # mon to sun
    at: str

    def days(self, today: datetime) -> Iterator[datetime]:
        for offset in range(7, -9, -1):
            day = today + timedelta(days=offset)
            if day.weekday() == WEEKDAYS.index(self.day):
                yield day


@dataclass(frozen=True)
class Monthly:
    day: int  # 1 to 28, which every month has
    at: str

    def days(self, today: datetime) -> Iterator[datetime]:
        for offset in (1, 0, -1, -2):
            year, month = divmod(today.year * 12 + today.month - 1 + offset, 12)
            yield today.replace(year=year, month=month + 1, day=self.day)


type Calendar = Daily | Weekly | Monthly
type Schedule = Interval | Calendar


def latest_slot(schedule: Calendar, now_ms: int, zone: tzinfo | None) -> int:
    """Return the latest scheduled time that is not after now. ``None`` is the system's zone."""
    return max(at for at in _slots(schedule, now_ms, zone) if at <= now_ms)


def next_slot(schedule: Calendar, now_ms: int, zone: tzinfo | None) -> int:
    return min(at for at in _slots(schedule, now_ms, zone) if at > now_ms)


def _slots(schedule: Calendar, now_ms: int, zone: tzinfo | None) -> Iterator[int]:
    today = datetime.fromtimestamp(now_ms / 1000, zone)
    hour, minute = (int(part) for part in schedule.at.split(":"))
    for day in schedule.days(today):
        # A naive time is read in the system's zone, with its daylight saving rules.
        moment = day.replace(hour=hour, minute=minute, second=0, microsecond=0, fold=0)
        yield int(moment.timestamp() * 1000)


def time_zone(name: str) -> tzinfo | None:
    """Turn ``runtime.timezone`` into a zone; ``None`` stands for the system's."""
    return None if name == "system" else zoneinfo.ZoneInfo(name)


@dataclass(frozen=True)
class JobOutcome:
    """What a handler may return: ``ok`` or one of the ``skipped_*`` statuses."""

    status: str = "ok"
    detail: str | None = None


type Handler = Callable[[], Awaitable[JobOutcome | None]]


@dataclass(frozen=True, kw_only=True)
class Job:
    id: str
    schedule: Schedule
    handler: Handler
    timeout_s: float
    run_at_start: bool = False


@dataclass
class _State:
    job: Job
    due_at: int = 0  # interval jobs
    covered_until: int = -1  # calendar jobs: slots up to here have had their run
    task: asyncio.Task[None] | None = None  # the bookkeeping of a run; never cancelled
    handler: asyncio.Task[JobOutcome | None] | None = None
    started_at: int = 0
    ended: JobOutcome | None = None  # why the run was cut off, if it was
    cut_off: asyncio.Event = field(default_factory=asyncio.Event)
    skips: int = 0  # ticks that fell while the job was still running
    last_status: str | None = None

    @property
    def running(self) -> bool:
        """Tell whether a run goes on, counting a handler that ignores its cancellation."""
        return any(task is not None and not task.done() for task in (self.task, self.handler))

    def cut(self, outcome: JobOutcome) -> None:
        """End the run with this outcome, unless its handler has ended already."""
        if self.ended is None:
            self.ended = outcome
            self.cut_off.set()


class Scheduler:
    def __init__(
        self,
        *,
        clock: Clock,
        writer: Writer,
        reads: ReadPool,
        zone: tzinfo | None = None,
        rng: random.Random | None = None,
    ) -> None:
        self._clock = clock
        self._writer = writer
        self._reads = reads
        self._zone = zone
        self._rng = rng or random.Random()  # noqa: S311  (jitter, not a secret)
        self._jobs: dict[str, _State] = {}
        self._started = False
        self._stopping = False
        self._ticked = False
        self._loop_task: asyncio.Task[None] | None = None

    def register(self, job: Job) -> None:
        if job.id in self._jobs or self._started:
            raise ValueError(f"cannot register the job {job.id}")
        self._jobs[job.id] = _State(job)

    @property
    def job_ids(self) -> list[str]:
        return list(self._jobs)

    def skips(self, job_id: str) -> int:
        return self._jobs[job_id].skips

    def last_status(self, job_id: str) -> str | None:
        return self._jobs[job_id].last_status

    def next_run(self, job_id: str) -> int:
        state = self._jobs[job_id]
        if isinstance(state.job.schedule, Interval):
            return state.due_at
        return next_slot(state.job.schedule, self._clock.now_ms(), self._zone)

    async def prepare(self) -> None:
        """Set the first run of every job, from ``job_runs`` for the calendar jobs."""
        await self._writer.write(job_runs.close_interrupted(self._clock.now_ms()))
        now = self._clock.now_ms()
        for state in self._jobs.values():
            if isinstance(state.job.schedule, Interval):
                spread = 0 if state.job.run_at_start else self._rng.randint(0, START_SPREAD_MS)
                state.due_at = now + spread
            else:
                last = await asyncio.to_thread(self._last_run, state.job.id)
                state.covered_until = -1 if last is None else last
        self._started = True

    async def start(self) -> None:
        """Prepare, then tick in the background."""
        await self.prepare()
        self._loop_task = asyncio.create_task(self._run(), name="scheduler")

    async def tick(self) -> None:
        """Cancel the runs that are over their timeout and start the jobs that are due."""
        if self._stopping:
            return
        now = self._clock.now_ms()
        first, self._ticked = not self._ticked, True
        for state in self._jobs.values():
            over = now - state.started_at >= state.job.timeout_s * 1000
            if state.running and over:
                state.cut(JobOutcome("timeout"))
            if not self._take_due(state, now, first and state.job.run_at_start):
                continue
            if state.running:
                state.skips += 1
                _log.info("job_tick_skipped", extra={"job": state.job.id})
                continue
            state.started_at = now
            state.ended, state.cut_off, state.handler = None, asyncio.Event(), None
            state.task = asyncio.create_task(self._execute(state), name=f"job {state.job.id}")

    async def wait_idle(self) -> None:
        """Wait until no job runs."""
        running = [state.task for state in self._jobs.values() if state.task and state.running]
        if running:
            await asyncio.wait(running)

    async def stop(self, grace_s: float, cancel_s: float = CANCEL_LIMIT_S) -> None:
        """Start no more runs, wait for the running ones, then cancel what is left.

        On return the outcome of every run is in the queue of the writer, unless ``cancel_s`` is
        shorter than a handler needs to end.
        """
        self._stopping = True
        if self._loop_task is not None:
            self._loop_task.cancel()
        running = {state.task for state in self._jobs.values() if state.task and state.running}
        if not running:
            return
        _, left = await asyncio.wait(running, timeout=grace_s)
        for state in self._jobs.values():
            if state.task in left:
                state.cut(JobOutcome("failed", job_runs.CANCELLED))
        if left:
            await asyncio.wait(left, timeout=cancel_s)

    def _take_due(self, state: _State, now: int, forced: bool) -> bool:
        """Tell whether the job is due, and move its schedule on if it is."""
        schedule = state.job.schedule
        if isinstance(schedule, Interval):
            period = schedule.seconds * 1000
            # The clock was set back: do not wait for the old time.
            state.due_at = min(state.due_at, now + int(period * (1 + JITTER)) + START_SPREAD_MS)
            if not (forced or now >= state.due_at):
                return False
            state.due_at = now + period + int(period * JITTER * self._rng.random())
            return True
        if not (forced or latest_slot(schedule, now, self._zone) > state.covered_until):
            return False
        state.covered_until = now
        return True

    def _last_run(self, job_id: str) -> int | None:
        with self._reads.connection() as conn:
            return job_runs.last_covering_run(conn, job_id)

    async def _run(self) -> None:
        while not self._stopping:
            try:
                await self.tick()
            except Exception:
                _log.exception("scheduler_tick_failed")
            await asyncio.sleep(TICK_S)

    async def _execute(self, state: _State) -> None:
        job = state.job
        record = job_runs.RunRecord(job.id, state.started_at)
        with correlate():
            try:
                start = asyncio.ensure_future(self._writer.write(record.start()))
                start.add_done_callback(_consume)
                await self._until_cut_off(state, start)
                if start.done():
                    start.result()  # raises if the run cannot be recorded
                outcome = state.ended or await self._call(state)
                await self._finish(state, record, outcome)
            except Exception as error:
                _log.error("job_not_recorded", exc_info=error, extra={"job": job.id})

    async def _until_cut_off(self, state: _State, work: asyncio.Future[Any]) -> None:
        """Wait for the work, or until a timeout or the shutdown cuts the run off."""
        cut_off = asyncio.ensure_future(state.cut_off.wait())
        try:
            await asyncio.wait({work, cut_off}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            cut_off.cancel()

    async def _call(self, state: _State) -> JobOutcome:
        """Run the handler in a task of its own, the only one that is ever cancelled."""
        job = state.job

        async def call() -> JobOutcome | None:
            return await job.handler()

        handler = state.handler = asyncio.create_task(call(), name=f"handler {job.id}")
        handler.add_done_callback(_consume)
        await self._until_cut_off(state, handler)
        if not handler.done():
            handler.cancel()
            await asyncio.wait({handler}, timeout=CANCEL_GRACE_S)
            if not handler.done():
                _log.warning("job_ignores_cancellation", extra={"job": job.id})
            assert state.ended is not None  # noqa: S101  (it was cut off)
            return state.ended
        if handler.cancelled():
            return JobOutcome("failed", "CancelledError")
        error = handler.exception()
        if error is not None:
            _log.error("job_failed", exc_info=error, extra={"job": job.id})
            return JobOutcome("failed", type(error).__name__)
        return handler.result() or JobOutcome()

    async def _finish(self, state: _State, record: job_runs.RunRecord, outcome: JobOutcome) -> None:
        job, now, status = state.job, self._clock.now_ms(), outcome.status
        state.last_status = status
        finish = record.finish(status, now, outcome.detail)
        failed = status == "timeout" or (
            status == "failed" and outcome.detail != job_runs.CANCELLED
        )
        alert = raise_alert(
            type="job_failed",
            severity="warning",
            dedupe_key=f"job_failed:{job.id}",
            title=f"The job {job.id} failed",
            detail=f"status {status}",
            subject_kind="job",
            subject_id=job.id,
            clock=self._clock,
        )

        def op(conn: sqlite3.Connection) -> WriteResult[None]:
            # One op, so that the shutdown cannot come between the row and its alert.
            finish(conn)
            raise_it = failed and not isinstance(job.schedule, Interval)
            return WriteResult(None, alert(conn).events if raise_it else [])

        await self._writer.write(op, name="finish_run")
        _log.info(
            "job_finished status=%s",
            status,
            extra={"job": job.id, "duration_ms": now - state.started_at},
        )


def _consume(task: asyncio.Future[Any]) -> None:
    """Mark the exception as seen; asyncio would otherwise report it for an abandoned task."""
    if not task.cancelled():
        task.exception()
