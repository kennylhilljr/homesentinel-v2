"""The scheduler (spec 3.4), driven by a manual clock."""

import asyncio
import random
import sqlite3
import threading
from collections.abc import AsyncIterator, Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from homesentinel.db.connection import ReadPool, open_read_only, open_read_write
from homesentinel.db.migrate import migrate
from homesentinel.db.writer import Writer, WriteResult
from homesentinel.runtime.scheduler import (
    Daily,
    Interval,
    Job,
    JobOutcome,
    Monthly,
    Schedule,
    Scheduler,
    Weekly,
    latest_slot,
    next_slot,
)
from homesentinel.timeutil import ManualClock

HOUR = 3_600_000


def at(text: str) -> int:
    return int(datetime.fromisoformat(text).replace(tzinfo=UTC).timestamp() * 1000)


NOW = at("2026-10-18T12:00:00")  # a Sunday


@dataclass
class Env:
    path: Path
    clock: ManualClock
    writer: Writer
    reads: ReadPool

    def scheduler(self) -> Scheduler:
        return Scheduler(
            clock=self.clock,
            writer=self.writer,
            reads=self.reads,
            zone=UTC,
            rng=random.Random(1),  # noqa: S311
        )

    def rows(self, query: str) -> list[tuple[object, ...]]:
        with closing(open_read_only(self.path)) as conn:
            return [tuple(row) for row in conn.execute(query)]

    def runs(self) -> list[tuple[object, ...]]:
        return self.rows("SELECT job, status FROM job_runs ORDER BY id")


@pytest.fixture
async def env(tmp_path: Path) -> AsyncIterator[Env]:
    path = tmp_path / "hs.db"
    with closing(open_read_write(path)) as conn:
        migrate(conn, tmp_path / "backups")
    writer = Writer(path)
    writer.start()
    reads = ReadPool(path)
    yield Env(path, ManualClock(NOW), writer, reads)
    reads.close()
    writer.drain()


class Fake:
    """A handler that counts its calls and can be held open."""

    def __init__(self) -> None:
        self.calls = 0
        self.release = asyncio.Event()
        self.release.set()

    async def __call__(self) -> None:
        self.calls += 1
        await self.release.wait()


def job(handler: Fake, schedule: Schedule, job_id: str = "test.job", **more: object) -> Job:
    return Job(id=job_id, schedule=schedule, handler=handler, timeout_s=60, **more)  # type: ignore[arg-type]


async def step(scheduler: Scheduler, env: Env, ms: int) -> None:
    env.clock.advance(ms)
    await scheduler.tick()
    await scheduler.wait_idle()


async def settle() -> None:
    for _ in range(20):
        await asyncio.sleep(0.005)


async def test_first_interval_run_is_spread_over_ten_seconds(env: Env) -> None:
    fake, scheduler = Fake(), env.scheduler()
    scheduler.register(job(fake, Interval(600)))
    await scheduler.prepare()
    assert NOW <= scheduler.next_run("test.job") <= NOW + 10_000
    await step(scheduler, env, 10_000)
    assert fake.calls == 1
    assert env.runs() == [("test.job", "ok")]
    period = scheduler.next_run("test.job") - env.clock.now_ms()
    assert 600_000 <= period <= 660_000


@pytest.mark.at("AT-PLAT-41")
async def test_after_a_three_hour_sleep_each_job_runs_once(env: Env) -> None:
    every, daily, scheduler = Fake(), Fake(), env.scheduler()
    env.clock.set(at("2026-10-18T03:00:00"))
    scheduler.register(job(every, Interval(60), "a.interval"))
    scheduler.register(job(daily, Daily("04:00"), "b.daily"))
    await scheduler.prepare()
    await step(scheduler, env, 10_000)  # the daily job catches up yesterday's slot
    assert (every.calls, daily.calls) == (1, 1)

    await step(scheduler, env, 3 * HOUR)
    assert (every.calls, daily.calls) == (2, 2)
    await step(scheduler, env, 1_000)
    assert (every.calls, daily.calls) == (2, 2)


@pytest.mark.parametrize("schedule", [Daily("02:00"), Weekly("sun", "02:00"), Monthly(18, "02:00")])
async def test_a_missed_slot_runs_once_at_start_and_not_again(env: Env, schedule: Schedule) -> None:
    first = env.scheduler()
    fake = Fake()
    first.register(job(fake, schedule))
    await first.prepare()
    await step(first, env, 0)
    assert fake.calls == 1

    again, later = env.scheduler(), Fake()  # a restart a little later
    again.register(job(later, schedule))
    await again.prepare()
    await step(again, env, HOUR)
    assert later.calls == 0

    env.clock.advance(70 * 24 * HOUR)  # many slots later
    await step(again, env, 0)
    await step(again, env, 1_000)
    assert later.calls == 1


@pytest.mark.at("AT-PRES-27", "AT-MESH-33")
async def test_a_job_never_overlaps_itself(env: Env) -> None:
    fake, scheduler = Fake(), env.scheduler()
    fake.release.clear()
    scheduler.register(job(fake, Interval(30), run_at_start=True))
    await scheduler.prepare()
    await scheduler.tick()
    await settle()
    env.clock.advance(40_000)
    await scheduler.tick()
    await settle()
    assert (fake.calls, scheduler.skips("test.job")) == (1, 1)
    fake.release.set()
    await scheduler.wait_idle()
    await step(scheduler, env, 1_000)
    assert fake.calls == 1  # the skipped tick was not queued


@pytest.mark.parametrize(("schedule", "alerts"), [(Daily("04:00"), 1), (Interval(60), 0)])
async def test_a_run_over_its_timeout_is_cancelled(
    env: Env, schedule: Schedule, alerts: int
) -> None:
    fake, scheduler = Fake(), env.scheduler()
    fake.release.clear()
    scheduler.register(job(fake, schedule, run_at_start=True))
    await scheduler.prepare()
    await scheduler.tick()
    await settle()
    env.clock.advance(60_000)
    await scheduler.tick()
    await scheduler.wait_idle()
    assert env.runs() == [("test.job", "timeout")]
    assert len(env.rows("SELECT 1 FROM alerts WHERE type = 'job_failed'")) == alerts


@pytest.mark.at("AT-EVT-40")
async def test_a_job_that_throws_is_recorded_and_raises_one_alert(env: Env) -> None:
    async def broken() -> None:
        raise RuntimeError("no")

    scheduler = env.scheduler()
    scheduler.register(
        Job(id="digest.daily", schedule=Daily("07:00"), handler=broken, timeout_s=60)
    )
    await scheduler.prepare()
    await step(scheduler, env, 0)
    await step(scheduler, env, 24 * HOUR)
    assert env.rows("SELECT status, detail, finished_at >= started_at FROM job_runs") == [
        ("failed", "RuntimeError", 1),
        ("failed", "RuntimeError", 1),
    ]
    assert env.rows("SELECT dedupe_key, occurrences FROM alerts") == [
        ("job_failed:digest.daily", 2)
    ]


async def test_a_handler_may_report_a_skip(env: Env) -> None:
    async def skipped() -> JobOutcome:
        return JobOutcome("skipped_mode")

    scheduler = env.scheduler()
    scheduler.register(Job(id="a", schedule=Daily("07:00"), handler=skipped, timeout_s=60))
    await scheduler.prepare()
    await step(scheduler, env, 0)
    assert env.runs() == [("a", "skipped_mode")]
    assert env.rows("SELECT 1 FROM alerts") == []


async def test_a_run_cancelled_at_shutdown_runs_again_at_the_next_start(env: Env) -> None:
    fake, scheduler = Fake(), env.scheduler()
    fake.release.clear()
    scheduler.register(job(fake, Daily("04:00")))
    await scheduler.prepare()
    await scheduler.tick()
    await settle()
    await scheduler.stop(0.05)
    assert env.runs() == [("test.job", "failed")]
    assert env.rows("SELECT 1 FROM alerts") == []

    again, later = env.scheduler(), Fake()
    again.register(job(later, Daily("04:00")))
    await again.prepare()
    await step(again, env, 1_000)
    assert later.calls == 1


async def test_a_row_left_running_by_a_crash_is_closed(env: Env) -> None:
    def insert(conn: sqlite3.Connection) -> None:
        conn.execute("INSERT INTO job_runs (job, started_at, status) VALUES ('a', 1, 'running')")

    with closing(open_read_write(env.path)) as conn:
        insert(conn)
    await env.scheduler().prepare()
    assert env.runs() == [("a", "failed")]


def test_slots_follow_local_time_across_daylight_saving() -> None:
    zone = ZoneInfo("America/New_York")
    daily = Daily("07:00")
    before = latest_slot(daily, at("2026-10-31T23:00:00"), zone)
    after = next_slot(daily, at("2026-10-31T23:00:00"), zone)
    assert before == at("2026-10-31T11:00:00")  # EDT
    assert after == at("2026-11-01T12:00:00")  # EST, 25 hours later
    assert latest_slot(Weekly("mon", "07:00"), NOW, UTC) == at("2026-10-12T07:00:00")
    assert next_slot(Monthly(1, "04:30"), at("2026-12-25T00:00:00"), UTC) == at(
        "2027-01-01T04:30:00"
    )


@contextmanager
def busy(writer: Writer) -> Iterator[None]:
    """Keep the writer in one op until the end of the block."""
    release = threading.Event()

    def op(conn: sqlite3.Connection) -> WriteResult[None]:
        release.wait(10)
        return WriteResult(None)

    writer.submit(op)
    try:
        yield
    finally:
        release.set()


JOB_FAILED = "SELECT 1 FROM alerts WHERE type = 'job_failed'"


async def test_a_timeout_while_the_start_is_written(env: Env) -> None:
    fake, scheduler = Fake(), env.scheduler()
    scheduler.register(job(fake, Daily("04:00")))
    await scheduler.prepare()
    with busy(env.writer):
        await scheduler.tick()
        await settle()
        env.clock.advance(60_000)
        await scheduler.tick()
        await settle()
    await scheduler.wait_idle()
    assert fake.calls == 0
    assert env.runs() == [("test.job", "timeout")]
    assert len(env.rows(JOB_FAILED)) == 1


async def test_a_timeout_while_the_end_is_written_changes_nothing(env: Env) -> None:
    fake, scheduler = Fake(), env.scheduler()
    fake.release.clear()
    scheduler.register(job(fake, Daily("04:00")))
    await scheduler.prepare()
    await scheduler.tick()
    await settle()
    with busy(env.writer):
        fake.release.set()
        await settle()
        env.clock.advance(60_000)
        await scheduler.tick()
        await settle()
    await scheduler.wait_idle()
    assert env.runs() == [("test.job", "ok")]
    assert env.rows(JOB_FAILED) == []


@pytest.mark.parametrize("phase", ["start", "end"])
async def test_a_shutdown_during_a_write_leaves_no_running_row(env: Env, phase: str) -> None:
    fails = phase == "end"

    async def handler() -> None:
        await release.wait()
        raise RuntimeError("no")

    release, scheduler = asyncio.Event(), env.scheduler()
    scheduler.register(Job(id="a", schedule=Daily("04:00"), handler=handler, timeout_s=60))
    await scheduler.prepare()
    if fails:
        await scheduler.tick()
        await settle()
    with busy(env.writer):
        if fails:
            release.set()
        else:
            await scheduler.tick()
        await settle()
        await scheduler.stop(0.01)
    assert await asyncio.to_thread(env.writer.drain)  # what is queued is enough
    detail = "RuntimeError" if fails else "cancelled at shutdown"
    assert env.rows("SELECT status, detail FROM job_runs") == [("failed", detail)]
    assert len(env.rows(JOB_FAILED)) == int(fails)


async def test_a_handler_that_ignores_cancellation_is_recorded_and_not_overlapped(
    env: Env,
) -> None:
    release, calls = asyncio.Event(), 0

    async def stubborn() -> None:
        nonlocal calls
        calls += 1
        while not release.is_set():
            try:
                await release.wait()
            except asyncio.CancelledError:
                continue

    scheduler = env.scheduler()
    scheduler.register(
        Job(id="a", schedule=Interval(60), handler=stubborn, timeout_s=60, run_at_start=True)
    )
    await scheduler.prepare()
    await scheduler.tick()
    await settle()
    await step(scheduler, env, 60_000)
    assert env.runs() == [("a", "timeout")]
    await step(scheduler, env, 70_000)
    assert calls == 1
    release.set()
    await settle()
    await step(scheduler, env, 70_000)
    assert calls == 2
