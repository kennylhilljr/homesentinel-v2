"""The schema migration runner (spec 3.2 step 6 and 5.1).

Migrations are forward-only files ``migrations/NNNN_<name>.sql``. Each runs in one transaction
together with its row in ``schema_migrations``, so a file must not begin or end a transaction.
"""

import hashlib
import os
import re
import sqlite3
from collections.abc import Mapping, Sequence
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

from homesentinel.timeutil import SYSTEM_CLOCK, Clock, to_rfc3339

EXIT_SOFTWARE = 70  # EX_SOFTWARE (spec 3.2)
MIGRATIONS_DIR = Path(__file__).parent / "migrations"

_FILE_NAME = re.compile(r"([0-9]{4})_([a-z0-9_]+)\.sql")
_CREATE_SCHEMA_MIGRATIONS = """
CREATE TABLE IF NOT EXISTS schema_migrations (
  version     INTEGER PRIMARY KEY,
  name        TEXT    NOT NULL,
  checksum    TEXT    NOT NULL,              -- sha256 hex of the file
  applied_at  INTEGER NOT NULL
)
"""


class MigrationError(Exception):
    """The schema cannot be brought up to date. The lifecycle exits with ``exit_code``."""

    exit_code = EXIT_SOFTWARE


@dataclass(frozen=True)
class MigrationResult:
    """The schema version before and after a run; 0 is a database without a schema."""

    from_version: int
    to_version: int
    backup: Path | None  # None when the run changed nothing or the database was new


@dataclass(frozen=True)
class _Migration:
    version: int
    name: str
    file_name: str
    content: bytes

    @property
    def checksum(self) -> str:
        return hashlib.sha256(self.content).hexdigest()


def migrate(
    conn: sqlite3.Connection,
    backup_dir: Path,
    *,
    migrations_dir: Path = MIGRATIONS_DIR,
    clock: Clock = SYSTEM_CLOCK,
) -> MigrationResult:
    """Apply the pending migrations, after a backup if the database is not new.

    ``conn`` comes from ``open_read_write`` and has no open transaction. The caller holds the
    instance lock. Raises ``MigrationError``; the database is then at the version of the last
    migration that succeeded.
    """
    try:
        migrations = _load(migrations_dir)
        applied = _applied(conn)
        pending = _pending(migrations, applied)
        from_version = max(applied, default=0)
        if not pending:
            return MigrationResult(from_version, from_version, None)
        to_version = pending[-1].version
        backup = None
        if not _is_new(conn):
            timestamp = re.sub("[-:]", "", to_rfc3339(clock.now_ms()))
            backup = backup_dir / f"pre-upgrade-{from_version}-{to_version}-{timestamp}.db"
            _back_up(conn, backup)
        conn.execute(_CREATE_SCHEMA_MIGRATIONS)
        for migration in pending:
            _apply(conn, migration, clock)
    except (sqlite3.Error, OSError) as error:
        raise MigrationError(f"the schema migration failed: {error}") from error
    return MigrationResult(from_version, to_version, backup)


def _load(folder: Path) -> list[_Migration]:
    """Read every migration file, in version order."""
    migrations: dict[int, _Migration] = {}
    for path in sorted(folder.glob("*.sql")):
        match = _FILE_NAME.fullmatch(path.name)
        version = int(match[1]) if match else 0
        if match is None or version == 0:
            raise MigrationError(f"{path.name} is not a migration file name (NNNN_<name>.sql)")
        if version in migrations:
            raise MigrationError(f"{path.name} repeats a version of another migration")
        migrations[version] = _Migration(version, match[2], path.name, path.read_bytes())
    if not migrations:
        raise MigrationError(f"no migration files in {folder}")
    return list(migrations.values())


def _applied(conn: sqlite3.Connection) -> dict[int, str]:
    """Return the checksum of each applied version."""
    query = "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'schema_migrations'"
    if conn.execute(query).fetchone() is None:
        return {}
    return dict(
        tuple(row) for row in conn.execute("SELECT version, checksum FROM schema_migrations")
    )


def _pending(migrations: Sequence[_Migration], applied: Mapping[int, str]) -> list[_Migration]:
    """Return what is left to apply, after checking the applied part against the files."""
    unknown = applied.keys() - {migration.version for migration in migrations}
    if unknown:
        raise MigrationError(
            f"the database has schema version {max(unknown)}, which this release does not know"
        )
    pending = []
    for migration in migrations:
        checksum = applied.get(migration.version)
        if checksum is None:
            if migration.version < max(applied, default=0):
                raise MigrationError(
                    f"{migration.file_name} is older than the schema version of the database"
                )
            pending.append(migration)
        elif checksum != migration.checksum:
            raise MigrationError(f"{migration.file_name} changed after it was applied")
    return pending


def _is_new(conn: sqlite3.Connection) -> bool:
    """Tell whether the database holds nothing, apart from an empty ``schema_migrations``."""
    query = "SELECT 1 FROM sqlite_master WHERE name <> 'schema_migrations' LIMIT 1"
    return not _applied(conn) and conn.execute(query).fetchone() is None


def _back_up(conn: sqlite3.Connection, path: Path) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    # Created here, because SQLite would create it with the mode that the umask leaves.
    os.close(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
    try:
        with closing(sqlite3.connect(path)) as target:
            conn.backup(target)
    except BaseException:
        path.unlink()
        raise


def _keep_transaction(action: int, operation: str | None, *_: str | None) -> int:
    """Authorizer that refuses COMMIT, END and ROLLBACK before they run.

    BEGIN may pass: inside the runner's transaction SQLite itself refuses another one.
    """
    if action == sqlite3.SQLITE_TRANSACTION and operation != "BEGIN":
        return sqlite3.SQLITE_DENY
    return sqlite3.SQLITE_OK


def _apply(conn: sqlite3.Connection, migration: _Migration, clock: Clock) -> None:
    try:
        # BEGIN is part of the script, because executescript() commits an open transaction.
        script = "BEGIN IMMEDIATE;\n" + migration.content.decode()
        conn.set_authorizer(_keep_transaction)
        try:
            conn.executescript(script)
        except sqlite3.DatabaseError as error:
            if error.sqlite_errorcode == sqlite3.SQLITE_AUTH:
                raise MigrationError(
                    f"{migration.file_name} must not end its transaction"
                ) from error
            raise
        finally:
            conn.set_authorizer(None)
        conn.execute(
            "INSERT INTO schema_migrations (version, name, checksum, applied_at)"
            " VALUES (?, ?, ?, ?)",
            (migration.version, migration.name, migration.checksum, clock.now_ms()),
        )
        conn.execute("COMMIT")
    except (sqlite3.Error, ValueError) as error:
        raise MigrationError(f"{migration.file_name} failed: {error}") from error
    finally:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
