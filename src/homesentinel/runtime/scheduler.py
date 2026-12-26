"""The in-process scheduler (spec 3.4).

``tick`` starts what is due and cancels what is over its timeout, by the injected clock only;
``run`` calls it about once a second. A sleep or any other gap therefore needs no special case:
at the next tick each job that is due runs once.
"""

import asyncio
import logging
import random
import zoneinfo
from collections.abc import Awaitable, Callable, Iterator
from dataclasses import dataclass
from datetime import datetime, timedelta, tzinfo

from homesentinel.db.connection import ReadPool
from homesentinel.db.repos import jobs as job_runs
from homesentinel.db.repos.alerts import raise_alert
from homesentinel.db.writer import Writer
from homesentinel.runtime.logging import correlate
from homesentinel.timeutil import Clock

TICK_S = 0.5
START_SPREAD_MS = 10_000
JITTER = 0.1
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
    task: asyncio.Task[None] | None = None
    started_at: int = 0
    timed_out: bool = False
    skips: int = 0  # ticks that fell while the job was still running
    last_status: str | None = None

    @property
    def running(self) -> bool:
        return self.task is not None and not self.task.done()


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
            if state.task is not None and state.running and over and not state.timed_out:
                state.timed_out = True
                state.task.cancel()
            if not self._take_due(state, now, first and state.job.run_at_start):
                continue
            if state.running:
                state.skips += 1
                _log.info("job_tick_skipped", extra={"job": state.job.id})
                continue
            state.started_at = now
            state.timed_out = False
            state.task = asyncio.create_task(self._execute(state), name=f"job {state.job.id}")

    async def wait_idle(self) -> None:
        """Wait until no job runs."""
        running = [state.task for state in self._jobs.values() if state.task and state.running]
        if running:
            await asyncio.wait(running)

    async def stop(self, grace_s: float) -> None:
        """Start no more runs, wait for the running ones, then cancel what is left."""
        self._stopping = True
        if self._loop_task is not None:
            self._loop_task.cancel()
        running = {state.task for state in self._jobs.values() if state.task and state.running}
        if not running:
            return
        _, left = await asyncio.wait(running, timeout=grace_s)
        for task in left:
            task.cancel()
        if left:
            # Bounded, because a handler may swallow the cancellation.
            await asyncio.wait(left, timeout=0.5)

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
        with correlate():
            try:
                run_id = await self._writer.write(job_runs.start_run(job.id, state.started_at))
                status, detail = "ok", None
                try:
                    outcome = await job.handler()
                    if outcome is not None:
                        status, detail = outcome.status, outcome.detail
                except asyncio.CancelledError:
                    status, detail = "failed", job_runs.CANCELLED
                except Exception as error:
                    status, detail = "failed", type(error).__name__
                    _log.error("job_failed", exc_info=error, extra={"job": job.id})
                if state.timed_out:
                    status, detail = "timeout", None
                await self._finish(state, run_id, status, detail)
            except Exception as error:
                _log.error("job_not_recorded", exc_info=error, extra={"job": job.id})

    async def _finish(self, state: _State, run_id: int, status: str, detail: str | None) -> None:
        job, now = state.job, self._clock.now_ms()
        state.last_status = status
        await self._writer.write(job_runs.finish_run(run_id, status, now, detail))
        _log.info(
            "job_finished status=%s",
            status,
            extra={"job": job.id, "duration_ms": now - state.started_at},
        )
        failed = status == "timeout" or (status == "failed" and detail != job_runs.CANCELLED)
        if failed and not isinstance(job.schedule, Interval):
            await self._writer.write(
                raise_alert(
                    type="job_failed",
                    severity="warning",
                    dedupe_key=f"job_failed:{job.id}",
                    title=f"The job {job.id} failed",
                    detail=f"status {status}",
                    subject_kind="job",
                    subject_id=job.id,
                    clock=self._clock,
                )
            )
