"""The event catalog, the bus and the event queries (spec 6.5, 6.7 and 7)."""

import asyncio
import re
import sqlite3
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest

from homesentinel.adapters.base import BreakerState, HealthState
from homesentinel.adapters.breaker import Breaker
from homesentinel.adapters.runner import HealthRecord
from homesentinel.db.connection import open_read_write
from homesentinel.db.migrate import migrate
from homesentinel.db.repos.events import EventFilter, list_events, replay, replay_window
from homesentinel.db.repos.integrations import save_health
from homesentinel.db.writer import CommittedEvent
from homesentinel.domain.events import (
    EVENT_TYPES,
    EventBus,
    new_event,
    validate_payload,
)
from homesentinel.secrets.redact import Redactor

SPEC = Path(__file__).parents[2] / "docs/spec/SPEC-v1.md"
DAY = 24 * 3600 * 1000
NOW = 100 * DAY
AT = "2026-10-18T14:03:00.000Z"
MAC, IP = "00:00:5e:00:53:01", "192.0.2.7"
DEVICE = "dev_01J00000000000000000000000"

_ACTION: dict[str, Any] = {"action_id": "act_1", "action": "speedtest.run"}
_FINDING: dict[str, Any] = {"finding_id": "fnd_1", "detector": "flapping"}

SAMPLES: dict[str, dict[str, Any]] = {
    "device.discovered": {
        "mac": MAC, "ip": IP, "vendor": None, "hostname": "host-a",
        "mac_is_random": False, "source": "router",
    },
    "device.present": {
        "ip": IP, "previous_state": "absent", "absent_for_s": 60,
        "resync": False, "suppressed": False,
        "v1": {"event_id": 4, "type": "online", "description": "back"},
    },
    "device.absent": {
        "last_present_at": AT, "present_for_s": 9, "resync": True, "suppressed": False,
    },
    "device.ip_changed": {"mac": MAC, "old_ip": IP, "new_ip": "192.0.2.8"},
    "device.updated": {"changes": {"name": {"old": None, "new": "Lamp"}}, "actor": "cli:1"},
    "device.merged": {"merged_id": DEVICE, "macs": [MAC], "merge_id": "mrg_1", "actor": "cli:1"},
    "device.unmerged": {"restored_id": DEVICE, "mac": MAC, "merge_id": "mrg_1", "actor": "cli:1"},
    "device.merge_suggested": {
        "merge_suggestion_id": "mrs_1", "device_a": DEVICE, "device_b": DEVICE,
        "confidence": "high", "evidence_kinds": ["hostname"],
    },
    "device.forgotten": {"primary_mac": MAC, "actor": "cli:1"},
    "device.suggestion_created": {
        "suggestion_id": "sug_1", "source": "deco", "field": "name", "value": "Lamp",
    },
    "device.suggestion_decided": {"suggestion_id": "sug_1", "status": "accepted", "actor": "cli:1"},
    "group.changed": {"change": "members", "group_id": "grp_1", "member_count": 3},
    "presence.cycle_completed": {
        "cycle_id": 1, "source": "router", "duration_ms": 9, "present": 1, "absent": 2,
        "changes": 0,
    },
    "presence.location_changed": {"from": "home", "to": "away", "source": "router"},
    "presence.source_changed": {"from": "router", "to": "arp_fallback"},
    "presence.paused": {"paused": True, "actor": "cli:1"},
    "alert.raised": {
        "alert_id": "alr_1", "type": "job_failed", "severity": "warning", "title": "x",
        "device_id": None, "occurrences": 1,
    },
    "alert.updated": {
        "alert_id": "alr_1", "from_status": "open", "to_status": "snoozed", "actor": "cli:1",
        "snoozed_until": AT,
    },
    "integration.health_changed": {
        "integration": "router", "from_state": "ok", "to_state": "failing",
        "from_breaker": "closed", "to_breaker": "open", "error_code": "timeout",
    },
    "integration.capabilities_changed": {
        "integration": "router", "firmware": "1.0", "added": ["a"], "removed": [],
    },
    "integration.budget_exhausted": {
        "integration": "deco", "budget": "cloud_login", "limit": 1, "window_s": 3600,
    },
    "control.requested": {
        **_ACTION, "class": "safe_write", "target": "gateway", "origin": "ui", "reason": None,
    },
    "control.confirmed": {**_ACTION, "class": "safe_write", "target": "gateway", "actor": "cli:1"},
    "control.completed": {
        **_ACTION, "status": "verified", "expected": {"a": 1}, "observed": {"a": 1},
        "error_code": None,
    },
    "control.expired": {"action_id": "act_1", "from_status": "requested"},
    "control.rejected": {"action_id": "act_1", "actor": "cli:1"},
    "speedtest.completed": {
        "test_id": "spd_1", "status": "ok", "download_mbps": 100.5, "upload_mbps": 20,
        "ping_ms": None, "trigger": "scheduled",
    },
    "cellular.updated": {
        "radio_sample_id": 1, "band": "n41", "rsrp_dbm": -90, "sinr_db": 12.5,
        "cell_changed": False,
    },
    "cellular.radio_changed": {"change": "ca_count", "old": 1, "new": 2},
    "mesh.updated": {"nodes_online": 2, "nodes_total": 3, "clients": 9, "changes": 1},
    "mesh.node_changed": {
        "node_mac": MAC, "from_status": "online", "to_status": "offline", "reason": None,
    },
    "mesh.client_roamed": {"client_mac": MAC, "from_node_mac": MAC, "to_node_mac": MAC},
    "sync.checked": {
        "targets": {
            "deco": {"matched": 1, "in_sync": 1, "open": 0, "ignored": 0, "unmatched": 0}
        },
        "auto_applied": 0, "duration_ms": 5,
    },
    "sync.drift_detected": {"target": "deco", "new_items": 1, "open_items": 2},
    "sync.item_changed": {
        "item_id": "syn_1", "target": "deco", "from_status": "open", "to_status": "ignored",
        "actor": "cli:1",
    },
    "finding.created": {
        **_FINDING, "severity": "info", "title": "x", "subject": DEVICE, "backfilled": False,
    },
    "finding.updated": {**_FINDING, "last_confirmed_at": AT},
    "finding.cleared": dict(_FINDING),
    "summary.created": {"summary_id": "sum_1", "kind": "weekly", "status": "ok", "model": "m"},
    "settings.changed": {"keys": ["presence.paused"], "actor": "cli:1"},
    "secret.changed": {"name": "router/password", "fingerprint": "ab12cd34", "actor": "cli:1"},
    "backup.completed": {"file": "a.db", "size_bytes": 10, "sha256": "00ff", "status": "ok"},
    "retention.completed": {"deleted": {"events": 3}, "duration_ms": 4},
    "retention.dry_run": {"would_delete": {"events": 3}, "reason": "after_import"},
    "system.started": {"version": "2.0.0", "mode": "shadow", "schema_version": 1},
    "system.stopping": {"reason": "SIGTERM"},
    "stream.reset": {"reason": "outside_window"},
}  # fmt: skip


def spec_catalog() -> dict[str, list[str]]:
    """The rows of the table in spec 7.2: each type with the names of its payload fields."""
    section = SPEC.read_text().split("### 7.2 Catalog")[1].split("## 8. Security")[0]
    rows: dict[str, list[str]] = {}
    for line in section.splitlines():
        if found := re.match(r"\| `([a-z_]+\.[a-z_]+)` \|", line):
            fields = line.replace("\\|", "/").split("|")[4]
            # Without the explanations in brackets, which name no field.
            fields = re.sub(r"\([^()]*\)", "", fields)
            rows[found[1]] = re.findall(r"`([a-z0-9_]+)(?=`|:)", fields)
    return rows


def test_the_catalog_is_the_one_of_the_spec() -> None:
    expected = spec_catalog()
    assert set(EVENT_TYPES) == set(expected) and len(expected) > 40
    for kind, fields in expected.items():
        model = EVENT_TYPES[kind].payload
        names = {info.alias or name for name, info in model.model_fields.items()}
        assert names - {"v1"} == set(fields), kind


@pytest.mark.parametrize("kind", sorted(EVENT_TYPES))
def test_each_payload_model_accepts_its_fields_and_nothing_else(kind: str) -> None:
    sample = SAMPLES[kind]
    validate_payload(kind, sample)
    with pytest.raises(ValueError):
        validate_payload(kind, {**sample, "extra": 1})
    for name in sample.keys() - {"v1"}:
        with pytest.raises(ValueError):
            validate_payload(kind, {key: value for key, value in sample.items() if key != name})
    # The redactor runs before the insert and must leave a real payload as it is.
    assert Redactor().event(sample) == sample


def test_an_unknown_type_an_invalid_value_and_a_wrong_severity_fail() -> None:
    for kind, payload in [
        ("device.exploded", {}),
        ("system.stopping", {"reason": 3}),
        ("presence.paused", {"paused": "yes", "actor": "cli:1"}),
        ("presence.source_changed", {"from_": "router", "to": "router"}),
    ]:
        with pytest.raises(ValueError):
            new_event(kind, occurred_at=NOW, payload=payload)
    with pytest.raises(ValueError):
        new_event("system.stopping", occurred_at=NOW, payload={"reason": "x"}, severity="critical")
    with pytest.raises(ValueError):
        new_event("stream.reset", occurred_at=NOW, payload={"reason": "x"})
    event = new_event("device.forgotten", occurred_at=NOW, payload=SAMPLES["device.forgotten"])
    assert (event.severity, event.subject_kind) == ("notice", "device")


@pytest.fixture
def db(tmp_path: Path) -> Iterator[sqlite3.Connection]:
    with closing(open_read_write(tmp_path / "a.db")) as conn:
        migrate(conn, tmp_path / "backups")
        yield conn


def add(
    conn: sqlite3.Connection,
    event_id: int | None = None,
    *,
    at: int = NOW,
    kind: str = "system.stopping",
    imported: int = 0,
    device_id: str | None = None,
    count: int = 1,
) -> None:
    conn.executemany(
        "INSERT INTO events (id, type, occurred_at, severity, subject_kind, subject_id,"
        " device_id, payload_json, imported)"
        " VALUES (?, ?, ?, 'info', 'system', 's', ?, '{}', ?)",
        [(event_id, kind, at, device_id, imported)] * count,
    )


def test_the_events_of_the_integration_storage_fit_the_catalog(db: sqlite3.Connection) -> None:
    record = HealthRecord(
        integration="router",
        enabled=True,
        state=HealthState.FAILING,
        breaker=Breaker(BreakerState.OPEN, NOW, 60),
        last_error_code="timeout",
    )
    [event] = save_health(record)(db).events
    validate_payload(event.type, event.payload)
    assert event.severity in EVENT_TYPES[event.type].severities
    assert event.subject_kind == EVENT_TYPES[event.type].subject_kind


def ids(events: list[CommittedEvent]) -> list[int]:
    return [event.id for event in events]


def test_the_listing_filters_and_orders_by_time(db: sqlite3.Connection) -> None:
    add(db, 1, at=10, kind="device.present", device_id=DEVICE)
    add(db, 2, at=20, kind="device.absent")
    add(db, 3, at=20, kind="alert.updated")
    add(db, -1, at=15, kind="device.present", imported=1)

    def found(**wanted: Any) -> list[int]:
        return ids(list_events(db, EventFilter(**wanted), limit=10))

    assert found() == [3, 2, -1, 1]
    assert found(type="device.*") == [2, -1, 1]
    assert found(type="device.present") == [-1, 1]
    assert found(type="device") == []
    assert found(type="*") == [3, 2, -1, 1]
    assert found(device_id=DEVICE) == [1]
    assert found(subject_kind="system", subject_id="s", since=15, until=20) == [-1]
    assert found(after_id=1) == [3, 2]
    assert ids(list_events(db, EventFilter(), before=(20, 2), limit=1)) == [-1]


def test_the_window_is_the_longer_of_a_day_and_10000_events(db: sqlite3.Connection) -> None:
    assert replay_window(db, NOW) is None
    add(db, -1, imported=1)
    assert replay_window(db, NOW) is None
    add(db, at=NOW - 3 * DAY, count=5)
    assert replay_window(db, NOW) == (1, 5)  # few events: all of them, however old
    add(db, at=NOW - 2 * DAY, count=10_000)
    assert replay_window(db, NOW) == (6, 10_005)  # by count
    add(db, at=NOW - DAY, count=10_001)
    assert replay_window(db, NOW) == (10_006, 20_006)  # by age, which reaches further
    assert ids(replay(db, 0, 3)) == [1, 2, 3]  # never the imported one
    assert ids(replay(db, 20_004, 10)) == [20_005, 20_006]


def committed(event_id: int, kind: str = "system.stopping") -> CommittedEvent:
    return CommittedEvent(id=event_id, type=kind, occurred_at=NOW, severity="info")


async def test_the_bus_delivers_once_in_order_and_drops_only_a_full_subscriber() -> None:
    bus = EventBus(queue_size=3)
    stalled, reading = bus.subscribe(), bus.subscribe(("system.", "alert."))
    seen = []
    for number in range(1, 6):
        bus.publish([committed(number), committed(100 + number, "device.present")])
        event = await reading.next(1)
        assert event is not None
        seen.append(event.id)
    assert seen == [1, 2, 3, 4, 5]
    assert not reading.ended.is_set()
    assert stalled.overflowed and stalled.ended.is_set()
    bus.close()
    assert reading.drained and await reading.next(1) is None
    assert bus.subscribe().ended.is_set()


async def test_a_closed_bus_lets_the_queue_be_read_and_a_revocation_does_not() -> None:
    bus = EventBus()
    revoked = bus.subscribe()
    bus.publish([committed(1)])
    await asyncio.sleep(0)
    bus.revoke()
    assert revoked.cut and revoked.drained and await revoked.next(1) is None
    closing = bus.subscribe()  # after a revocation new subscribers are welcome
    bus.publish([committed(2)])
    await asyncio.sleep(0)
    bus.close()
    assert not closing.cut and not closing.drained
    event = await closing.next(1)
    assert event is not None and event.id == 2
    assert closing.drained
