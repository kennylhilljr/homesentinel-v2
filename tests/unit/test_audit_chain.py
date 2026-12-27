"""The audit chain: entries, hashes, verification and appending (spec 8.6, platform FR-30)."""

import hashlib
import itertools
import json
import shutil
import sqlite3
from collections.abc import Callable, Iterator
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest

from homesentinel.api.auth import AuthFailure, failure_entry
from homesentinel.db.connection import open_read_write
from homesentinel.db.migrate import migrate
from homesentinel.db.repos import audit
from homesentinel.domain.audit import (
    ZERO_HASH,
    ActorKind,
    Category,
    CliEvent,
    NewEntry,
    Outcome,
    Verification,
    chain_hash,
    cli_entry,
    detail_json,
)
from homesentinel.runtime.lockfile import AlreadyRunningError, InstanceLock, lock_path
from homesentinel.runtime.peer import ListenerKind
from homesentinel.secrets.redact import Redactor
from homesentinel.timeutil import ManualClock

NOW = 1_792_332_180_000


def entry(**changes: Any) -> NewEntry:
    values: dict[str, Any] = {
        "at": NOW,
        "actor_kind": ActorKind.SYSTEM,
        "actor_id": "system",
        "category": Category.AUTH,
        "action": "auth.failed",
        "outcome": Outcome.DENIED,
    }
    return NewEntry(**(values | changes))


def new_database(home: Path) -> Path:
    path = home / "data" / "homesentinel.db"
    path.parent.mkdir(parents=True)
    with closing(open_read_write(path)) as conn:
        migrate(conn, home / "backups", clock=ManualClock(NOW))
    return path


def append(path: Path, *entries: NewEntry, redactor: Redactor | None = None) -> None:
    with closing(open_read_write(path)) as conn:
        for new in entries:
            conn.execute("BEGIN IMMEDIATE")
            audit.append(conn, new, redactor or Redactor())
            conn.execute("COMMIT")


@pytest.fixture
def database(tmp_path: Path) -> Path:
    path = new_database(tmp_path)
    append(path, *(entry(target=f"t{number}", detail={"n": number}) for number in range(1, 7)))
    return path


@pytest.fixture
def conn(database: Path) -> Iterator[sqlite3.Connection]:
    with closing(open_read_write(database)) as connection:
        yield connection


def tampered(database: Path, *statements: str) -> Path:
    """Copy the database and change the copy as someone with the file could."""
    copy = database.with_name("copy.db")
    shutil.copy(database, copy)
    with closing(sqlite3.connect(copy)) as other:
        other.execute("DROP TRIGGER audit_log_no_update")
        other.execute("DROP TRIGGER audit_log_no_delete")
        for statement in statements:
            other.execute(statement)
        other.commit()
    return copy


def check(path: Path, from_seq: int = 1) -> Verification:
    with closing(open_read_write(path)) as conn:
        return audit.verify(conn, from_seq)


def test_the_hash_is_over_the_canonical_json_of_the_row(conn: sqlite3.Connection) -> None:
    rows = [dict(row) for row in conn.execute("SELECT * FROM audit_log ORDER BY seq")]
    assert [row["seq"] for row in rows] == [1, 2, 3, 4, 5, 6]
    assert rows[0]["prev_hash"] == ZERO_HASH == "0" * 64
    for before, row in itertools.pairwise(rows):
        assert row["prev_hash"] == before["hash"]
    without = {name: value for name, value in rows[0].items() if name != "hash"}
    text = json.dumps(without, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    assert rows[0]["hash"] == hashlib.sha256(text.encode()).hexdigest() == chain_hash(rows[0])
    assert audit.head(conn) == (6, rows[-1]["hash"])
    assert audit.verify(conn) == Verification(6, None)
    assert audit.verify(conn, 4) == Verification(3, None)
    assert audit.verify(conn, 7) == audit.verify(conn, 100) == Verification(0, None)


def test_an_empty_log_is_whole(tmp_path: Path) -> None:
    with closing(open_read_write(new_database(tmp_path))) as conn:
        assert audit.head(conn) == (0, ZERO_HASH)
        assert audit.verify(conn) == audit.verify_recent(conn) == Verification(0, None)


@pytest.mark.at("AT-PLAT-17")
@pytest.mark.parametrize(
    ("statement", "bad"),
    [
        ("UPDATE audit_log SET outcome = 'ok' WHERE seq = 3", 3),
        ("UPDATE audit_log SET detail_json = '{}' WHERE seq = 1", 1),
        ("UPDATE audit_log SET at = at + 1 WHERE seq = 6", 6),
        ("UPDATE audit_log SET target = NULL WHERE seq = 2", 2),
        ("UPDATE audit_log SET actor_id = x'ff' WHERE seq = 2", 2),
        ("UPDATE audit_log SET actor_id = CAST(x'ff' AS TEXT) WHERE seq = 4", 4),
        ("UPDATE audit_log SET hash = 'x' WHERE seq = 5", 5),
        ("DELETE FROM audit_log WHERE seq = 1", 1),
        ("DELETE FROM audit_log WHERE seq = 4", 4),
        ("UPDATE audit_log SET seq = 0 WHERE seq = 1", 0),
    ],
)
def test_at_plat_17_an_altered_or_deleted_entry_is_named(
    database: Path, statement: str, bad: int
) -> None:
    found = check(tampered(database, statement))
    assert (found.ok, found.first_bad_seq) == (False, bad)
    assert check(database).ok


@pytest.mark.at("AT-PLAT-17")
def test_at_plat_17_an_entry_with_a_new_hash_breaks_the_next_one(
    database: Path, conn: sqlite3.Connection
) -> None:
    row = dict(conn.execute("SELECT * FROM audit_log WHERE seq = 3").fetchone())
    row["outcome"] = "ok"
    change = f"UPDATE audit_log SET outcome = 'ok', hash = '{chain_hash(row)}' WHERE seq = 3"  # noqa: S608
    assert check(tampered(database, change)).first_bad_seq == 4


def test_verification_from_an_entry_needs_the_one_before(database: Path) -> None:
    copy = tampered(database, "DELETE FROM audit_log WHERE seq = 3")
    assert check(copy, 4).first_bad_seq == 3
    assert check(copy, 5).ok


def test_the_recent_check_reads_only_the_latest_entries(database: Path) -> None:
    copy = tampered(database, "UPDATE audit_log SET outcome = 'ok' WHERE seq = 2")
    with closing(open_read_write(copy)) as conn:
        assert audit.verify_recent(conn, 3) == Verification(3, None)
        assert audit.verify_recent(conn, 5).first_bad_seq == 2
        assert audit.verify_recent(conn).first_bad_seq == 2


def test_an_entry_needs_the_transaction_of_the_writer(conn: sqlite3.Connection) -> None:
    with pytest.raises(RuntimeError, match="transaction"):
        audit.append(conn, entry(), Redactor())


def test_a_change_and_its_entry_share_a_transaction(conn: sqlite3.Connection) -> None:
    conn.execute("BEGIN IMMEDIATE")
    assert audit.append(conn, entry(), Redactor()) == 7
    conn.execute("ROLLBACK")
    assert audit.head(conn)[0] == 6
    conn.execute("BEGIN IMMEDIATE")
    assert audit.append_op(entry(), Redactor())(conn).value == 7  # the number is free again
    conn.execute("COMMIT")
    assert audit.verify(conn).ok


def test_the_detail_and_the_target_are_redacted_before_they_are_hashed(database: Path) -> None:
    redactor = Redactor()
    redactor.register("platform/cli_token", "HSCANARY-0123456789")
    append(
        database,
        entry(target="HSCANARY-0123456789", detail={"password": "hunter2", "note": "a b"}),
        redactor=redactor,
    )
    with closing(open_read_write(database)) as conn:
        row = conn.execute("SELECT target, detail_json FROM audit_log WHERE seq = 7").fetchone()
        assert "HSCANARY" not in row["target"] and "hunter2" not in row["detail_json"]
        assert audit.verify(conn).ok
    assert detail_json({"b": 1, "a": "é"}, redactor) == '{"a":"é","b":1}'


@pytest.mark.at("AT-PLAT-58")
@pytest.mark.parametrize(
    "changes",
    [
        {"actor_kind": "guest"},
        {"actor_id": ""},
        {"actor_id": "x" * 201},
        {"category": "service"},
        {"outcome": "success"},
        {"action": "Not An Action"},
        {"target": "x" * 201},
        {"at": -1},
        {"at": 1.5},
        {"detail": ["a"]},
        {"detail": {"confirmation": {"type": "pin", "pin": "123456"}}},
        {"detail": {"confirmation": "123456"}},
        {"detail": {"confirmation": {"type": 1}}},
    ],
)
def test_at_plat_58_an_entry_outside_the_schema_is_refused(changes: dict[str, Any]) -> None:
    with pytest.raises(ValueError):
        entry(**changes)


def _refused(actor_id: str | None) -> Callable[[], NewEntry]:
    return lambda: failure_entry(
        AuthFailure(NOW, ListenerKind.PROXY, "no_identity", "unauthenticated", 42, actor_id)
    )


def _cli(event: CliEvent) -> Callable[[], NewEntry]:
    scope = "cli" if event is CliEvent.TOKEN_ROTATED else None
    return lambda: cli_entry(event, actor_id="cli:0123abcd", at=NOW, scope=scope)


# Every kind of entry that the code writes now. Later units add theirs.
ENTRIES: dict[str, tuple[Callable[[], NewEntry], tuple[str, str, str, str]]] = {
    "refused, unknown sender": (_refused(None), ("system", "auth", "auth.failed", "denied")),
    "refused login": (_refused("ui:a@b.invalid"), ("owner_ui", "auth", "auth.failed", "denied")),
    "refused agent": (_refused("mcp:0123abcd"), ("agent_mcp", "auth", "auth.failed", "denied")),
    "refused CLI": (_refused("cli:0123abcd"), ("owner_cli", "auth", "auth.failed", "denied")),
    **{
        str(event): (_cli(event), ("owner_cli", category, action, outcome))
        for event, category, action, outcome in [
            (CliEvent.PIN_FAILED, "auth", "pin.failed", "denied"),
            (CliEvent.PIN_SET, "credential", "pin.set", "ok"),
            (CliEvent.PIN_CHANGED, "credential", "pin.changed", "ok"),
            (CliEvent.TOKEN_ROTATED, "credential", "token.rotated", "ok"),
            (CliEvent.SERVICE_INSTALLED, "control", "service.install", "ok"),
            (CliEvent.SERVICE_UPGRADED, "control", "service.upgrade", "ok"),
            (CliEvent.SERVICE_ROLLED_BACK, "control", "service.rollback", "ok"),
            (CliEvent.SERVICE_UNINSTALLED, "control", "service.uninstall", "ok"),
        ]
    },
}


@pytest.mark.at("AT-PLAT-57", "AT-PLAT-58")
@pytest.mark.parametrize("name", ENTRIES)
def test_at_plat_58_each_entry_has_the_names_of_the_spec(tmp_path: Path, name: str) -> None:
    build, expected = ENTRIES[name]
    path = new_database(tmp_path)
    append(path, build())
    with closing(open_read_write(path)) as conn:
        [row] = conn.execute("SELECT * FROM audit_log").fetchall()
        assert audit.verify(conn).ok
    assert (row["actor_kind"], row["category"], row["action"], row["outcome"]) == expected
    assert "confirmation" not in json.loads(row["detail_json"])


@pytest.mark.parametrize(
    ("event", "scope"),
    [(CliEvent.TOKEN_ROTATED, None), (CliEvent.TOKEN_ROTATED, "all"), (CliEvent.PIN_SET, "cli")],
)
def test_only_a_rotation_has_a_scope(event: CliEvent, scope: str | None) -> None:
    with pytest.raises(ValueError, match="scope"):
        cli_entry(event, actor_id="cli:0123abcd", at=NOW, scope=scope)


def test_the_cli_appends_while_the_service_is_stopped(tmp_path: Path) -> None:
    path = new_database(tmp_path)
    new = cli_entry(CliEvent.PIN_FAILED, actor_id="cli:0123abcd", at=NOW)
    assert audit.append_while_stopped(tmp_path, new, Redactor()) == 1
    assert audit.append_while_stopped(tmp_path, new, Redactor()) == 2
    assert check(path) == Verification(2, None)

    service = InstanceLock(lock_path(tmp_path))  # as a running service holds it
    service.acquire()
    try:
        with pytest.raises(AlreadyRunningError):
            audit.append_while_stopped(tmp_path, new, Redactor())
    finally:
        service.release()
    assert check(path).checked == 2


def test_without_a_database_nothing_is_created_and_the_lock_is_free(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        audit.append_while_stopped(tmp_path, entry(), Redactor())
    assert not (tmp_path / "data").exists()
    lock = InstanceLock(lock_path(tmp_path))
    lock.acquire()
    lock.release()


def test_a_failed_append_without_the_service_leaves_nothing(tmp_path: Path) -> None:
    path = new_database(tmp_path)
    with pytest.raises(ValueError):
        audit.append_while_stopped(tmp_path, entry(detail={"n": float("nan")}), Redactor())
    assert check(path) == Verification(0, None)
