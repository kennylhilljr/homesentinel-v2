"""The migration runner (spec 3.2 step 6 and 5.1)."""

import hashlib
import sqlite3
import stat
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path

import pytest

from homesentinel.db.connection import open_read_only, open_read_write
from homesentinel.db.migrate import MigrationError, MigrationResult, migrate
from homesentinel.timeutil import ManualClock

NOW = 1_792_332_180_000  # 2026-10-18T14:03:00Z
ONE = "CREATE TABLE one (n INTEGER);\nINSERT INTO one VALUES (1);\n"
TWO = "CREATE TABLE two (n INTEGER);\n"


class Env:
    """A database, a migrations folder and a backup folder that does not exist yet."""

    def __init__(self, root: Path, conn: sqlite3.Connection) -> None:
        self.conn = conn
        self.backups = root / "data" / "backups"
        self.migrations = root / "migrations"
        self.migrations.mkdir()

    def add(self, name: str, sql: str) -> Path:
        path = self.migrations / name
        path.write_text(sql)
        return path

    def run(self) -> MigrationResult:
        return migrate(
            self.conn, self.backups, migrations_dir=self.migrations, clock=ManualClock(NOW)
        )

    def versions(self) -> list[int]:
        rows = self.conn.execute("SELECT version FROM schema_migrations ORDER BY version")
        return [row["version"] for row in rows]

    def tables(self) -> set[str]:
        rows = self.conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
        return {row["name"] for row in rows}

    def backup_names(self) -> list[str]:
        return sorted(path.name for path in self.backups.glob("*"))


@pytest.fixture
def env(tmp_path: Path) -> Iterator[Env]:
    with closing(open_read_write(tmp_path / "hs.db")) as conn:
        yield Env(tmp_path, conn)


def test_a_new_database_gets_every_file_in_order_without_a_backup(env: Env) -> None:
    env.add("0010_ten.sql", "INSERT INTO one VALUES (10);")
    env.add("0002_two.sql", "INSERT INTO one VALUES (2);")
    first = env.add("0001_one.sql", ONE)
    assert env.run() == MigrationResult(from_version=0, to_version=10, backup=None)
    assert [row["n"] for row in env.conn.execute("SELECT n FROM one ORDER BY rowid")] == [1, 2, 10]
    row = env.conn.execute("SELECT * FROM schema_migrations WHERE version = 1").fetchone()
    assert tuple(row) == (1, "one", hashlib.sha256(first.read_bytes()).hexdigest(), NOW)
    assert not env.backups.exists()


def test_a_second_run_changes_nothing(env: Env) -> None:
    env.add("0001_one.sql", ONE)
    env.run()
    assert env.run() == MigrationResult(from_version=1, to_version=1, backup=None)
    assert not env.backups.exists()


@pytest.mark.at("AT-PLAT-84")
def test_an_upgrade_backs_up_the_old_version_first(env: Env) -> None:
    env.add("0001_one.sql", ONE)
    env.run()
    env.add("0002_two.sql", TWO)
    env.add("0003_three.sql", "CREATE TABLE three (n INTEGER);")
    result = env.run()
    backup = env.backups / "pre-upgrade-1-3-20261018T140300.000Z.db"
    assert result == MigrationResult(from_version=1, to_version=3, backup=backup)
    assert env.versions() == [1, 2, 3]
    assert env.backup_names() == [backup.name]
    assert stat.S_IMODE(backup.stat().st_mode) == 0o600
    assert stat.S_IMODE(env.backups.stat().st_mode) == 0o700
    with closing(open_read_only(backup)) as copy:
        assert copy.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert copy.execute("SELECT max(version) FROM schema_migrations").fetchone()[0] == 1
        assert copy.execute("SELECT n FROM one").fetchone()[0] == 1
        names = {row["name"] for row in copy.execute("SELECT name FROM sqlite_master")}
    assert "two" not in names


def test_a_database_with_unversioned_tables_is_backed_up(env: Env) -> None:
    env.conn.execute("CREATE TABLE stray (n INTEGER)")
    env.add("0001_one.sql", ONE)
    env.run()
    assert env.backup_names() == ["pre-upgrade-0-1-20261018T140300.000Z.db"]


@pytest.mark.at("AT-PLAT-84")
def test_a_changed_checksum_is_refused(env: Env) -> None:
    env.add("0001_one.sql", ONE)
    env.run()
    env.add("0001_one.sql", ONE + "-- edited\n")
    env.add("0002_two.sql", TWO)
    with pytest.raises(MigrationError, match=r"0001_one\.sql.*changed") as caught:
        env.run()
    assert caught.value.exit_code == 70
    assert env.versions() == [1]
    assert "two" not in env.tables()
    assert not env.backups.exists()


@pytest.mark.parametrize(
    "sql",
    [
        "CREATE TABLE two (n INTEGER); INSERT INTO one VALUES (2); INSERT INTO missing VALUES (1);",
        "CREATE TABLE two (n INTEGER); INSERT INTO one VALUES (2); CREATE TABLE cut (n",
    ],
)
def test_a_failed_migration_leaves_the_previous_version(env: Env, sql: str) -> None:
    env.add("0001_one.sql", ONE)
    env.run()
    env.add("0002_two.sql", sql)
    with pytest.raises(MigrationError, match=r"0002_two\.sql") as caught:
        env.run()
    assert caught.value.exit_code == 70
    assert not env.conn.in_transaction
    assert env.versions() == [1]
    assert "two" not in env.tables()
    assert env.conn.execute("SELECT count(*) FROM one").fetchone()[0] == 1
    assert len(env.backup_names()) == 1


def test_earlier_files_of_a_failed_run_stay_applied(env: Env) -> None:
    env.add("0001_one.sql", ONE)
    env.add("0002_two.sql", "nonsense;")
    with pytest.raises(MigrationError):
        env.run()
    assert env.versions() == [1]


@pytest.mark.parametrize(
    "ending",
    [
        "COMMIT;",
        "end transaction;",
        "ROLLBACK;",
        "COMMIT; CREATE TABLE after_commit (n INTEGER);",
        "COMMIT; BEGIN; CREATE TABLE after_commit (n INTEGER);",
        "ROLLBACK; BEGIN; CREATE TABLE after_commit (n INTEGER);",
    ],
)
def test_a_file_that_ends_its_transaction_changes_nothing(env: Env, ending: str) -> None:
    env.add("0001_one.sql", ONE + ending)
    with pytest.raises(MigrationError, match=r"0001_one\.sql must not end its transaction"):
        env.run()
    assert not env.conn.in_transaction
    assert env.versions() == []
    assert env.tables() == {"schema_migrations"}
    # The corrected file applies on the same connection.
    env.add("0001_one.sql", ONE)
    assert env.run().to_version == 1
    assert env.conn.execute("SELECT count(*) FROM one").fetchone()[0] == 1


def test_nothing_is_applied_when_the_backup_fails(env: Env) -> None:
    env.add("0001_one.sql", ONE)
    env.run()
    env.add("0002_two.sql", TWO)
    env.backups.parent.mkdir()
    env.backups.write_text("a file where the folder should be")
    with pytest.raises(MigrationError) as caught:
        env.run()
    assert caught.value.exit_code == 70
    assert env.versions() == [1]


def test_an_existing_backup_is_not_overwritten(env: Env) -> None:
    env.add("0001_one.sql", ONE)
    env.run()
    env.add("0002_two.sql", TWO)
    env.backups.mkdir(parents=True)
    existing = env.backups / "pre-upgrade-1-2-20261018T140300.000Z.db"
    existing.write_text("keep")
    with pytest.raises(MigrationError):
        env.run()
    assert existing.read_text() == "keep"
    assert env.versions() == [1]


class _FullDisk(sqlite3.Connection):
    """Fails in the middle of a backup."""

    def backup(self, target: sqlite3.Connection, **options: object) -> None:
        target.execute("CREATE TABLE half (n INTEGER)")
        raise sqlite3.OperationalError("database or disk is full")


def test_a_failed_backup_leaves_no_file(env: Env, tmp_path: Path) -> None:
    env.add("0001_one.sql", ONE)
    env.run()
    env.add("0002_two.sql", TWO)
    with closing(sqlite3.connect(tmp_path / "hs.db", factory=_FullDisk)) as conn:
        conn.isolation_level = None
        conn.row_factory = sqlite3.Row
        env.conn = conn
        with pytest.raises(MigrationError, match="disk is full"):
            env.run()
        assert env.versions() == [1]
    assert env.backup_names() == []


def test_a_database_newer_than_the_code_is_refused(env: Env) -> None:
    env.add("0001_one.sql", ONE)
    newer = env.add("0002_two.sql", TWO)
    env.run()
    newer.unlink()
    with pytest.raises(MigrationError, match="2"):
        env.run()


def test_a_file_older_than_the_database_is_refused(env: Env) -> None:
    env.add("0001_one.sql", ONE)
    env.add("0003_three.sql", "CREATE TABLE three (n INTEGER);")
    env.run()
    env.add("0002_two.sql", TWO)
    with pytest.raises(MigrationError, match=r"0002_two\.sql"):
        env.run()
    assert env.versions() == [1, 3]


@pytest.mark.parametrize("name", ["2_two.sql", "0000_zero.sql", "0002-two.sql", "0001_again.sql"])
def test_a_bad_or_repeated_file_name_is_refused(env: Env, name: str) -> None:
    env.add("0001_one.sql", ONE)
    env.add(name, TWO)
    with pytest.raises(MigrationError):
        env.run()
    assert env.tables() == set()


def test_a_folder_without_migrations_is_refused(env: Env) -> None:
    with pytest.raises(MigrationError, match="no migration"):
        env.run()
