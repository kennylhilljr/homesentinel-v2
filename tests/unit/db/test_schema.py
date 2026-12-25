"""The initial schema (spec 5.2)."""

import re
import sqlite3
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path

import pytest

from homesentinel.db.connection import open_read_write
from homesentinel.db.migrate import MIGRATIONS_DIR, migrate

ROOT = Path(__file__).parents[3]
INIT_SQL = (MIGRATIONS_DIR / "0001_init.sql").read_text()

_CREATE = re.compile(r"^CREATE (?:UNIQUE )?(TABLE|INDEX|TRIGGER) (\w+)", re.MULTILINE)
_TABLE = re.compile(r"^CREATE TABLE (\w+) \((.*?)^\);", re.MULTILINE | re.DOTALL)
# Every CHECK of the schema starts with the column that it constrains.
_CHECK = re.compile(r"CHECK \((\w+) (?:IN \(\s*('[\w.]+'|\d+))?")

CHECKS = [
    (table, column, first)
    for table, body in _TABLE.findall(INIT_SQL)
    for column, first in _CHECK.findall(body)
]


@pytest.fixture
def conn(tmp_path: Path) -> Iterator[sqlite3.Connection]:
    with closing(open_read_write(tmp_path / "hs.db")) as conn:
        migrate(conn, tmp_path / "backups")
        yield conn


def test_the_file_is_the_ddl_of_the_spec() -> None:
    spec = (ROOT / "docs/spec/SPEC-v1.md").read_text()
    section = spec.partition("### 5.2 DDL")[2]
    ddl = section.partition("```sql\n")[2].partition("```")[0]
    # The runner creates schema_migrations, the first statement of the section.
    runner_part, statement_end, rest = ddl.partition(");\n\n")
    assert "schema_migrations" in runner_part
    assert statement_end
    assert rest == INIT_SQL


def test_every_table_index_and_trigger_exists(conn: sqlite3.Connection) -> None:
    rows = conn.execute("SELECT type, name FROM sqlite_master WHERE name NOT LIKE 'sqlite_%'")
    found = {(row["type"], row["name"]) for row in rows}
    declared = {(kind.lower(), name) for kind, name in _CREATE.findall(INIT_SQL)}
    assert found == declared | {("table", "schema_migrations")}
    assert {("table", "devices"), ("table", "job_runs"), ("index", "ux_findings_active")} <= found
    assert {name for kind, name in found if kind == "trigger"} == {
        "audit_log_no_update",
        "audit_log_no_delete",
    }


def test_every_check_is_covered_below() -> None:
    assert len(CHECKS) == INIT_SQL.count("CHECK (") > 0


@pytest.mark.parametrize(("table", "column"), [check[:2] for check in CHECKS])
def test_check_constraint_refuses_a_bad_value(
    conn: sqlite3.Connection, table: str, column: str
) -> None:
    conn.execute("PRAGMA foreign_keys=OFF")
    allowed = {name: first.strip("'") for owner, name, first in CHECKS if owner == table and first}
    info = conn.execute(f"PRAGMA table_info({table})").fetchall()
    types = {row["name"]: row["type"] for row in info}
    # The smallest valid row: the required columns only.
    row = {
        name: allowed.get(name, "x" if types[name] == "TEXT" else 0)
        for name in (r["name"] for r in info if r["pk"] or (r["notnull"] and not r["dflt_value"]))
    }

    def insert(values: dict[str, object]) -> None:
        marks = ", ".join("?" * len(values))
        sql = f"INSERT INTO {table} ({', '.join(values)}) VALUES ({marks})"  # noqa: S608
        conn.execute(sql, list(values.values()))

    bad = "not_allowed" if types[column] == "TEXT" else -1
    with pytest.raises(sqlite3.IntegrityError, match="CHECK constraint failed"):
        insert(row | {column: bad})
    insert(row)


@pytest.mark.parametrize(
    "statement", ["UPDATE audit_log SET outcome = 'failed'", "DELETE FROM audit_log"]
)
def test_audit_log_is_append_only(conn: sqlite3.Connection, statement: str) -> None:
    conn.execute(
        "INSERT INTO audit_log (seq, at, actor_kind, actor_id, category, action, outcome,"
        " detail_json, prev_hash, hash)"
        " VALUES (1, 0, 'system', 'system', 'backup', 'backup.run', 'ok', '{}', '', 'h')"
    )
    with pytest.raises(sqlite3.IntegrityError, match="audit_log is append-only"):
        conn.execute(statement)
    assert [row["outcome"] for row in conn.execute("SELECT outcome FROM audit_log")] == ["ok"]
