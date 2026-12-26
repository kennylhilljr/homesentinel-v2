"""The event catalog and the in-process event bus (spec 6.7, 7.1 and 7.2).

``new_event`` is how code builds an event: it refuses an unknown type, a payload that does not fit
its model and a severity that the catalog does not allow. ``EventBus`` receives what the writer
has committed and puts it into the queue of each subscriber. ``docs/reference/events.md`` is to be
generated from the payload models.
"""

import asyncio
import contextlib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict

from homesentinel.db.writer import CommittedEvent, PendingEvent
from homesentinel.timeutil import to_rfc3339

QUEUE_SIZE = 1000  # of one subscriber

type Severity = Literal["info", "notice", "warning", "critical"]
type Status = str  # a state of another catalog, which its own unit checks
type LocationSource = Literal["router", "arp_fallback"]
type Location = Literal["home", "away", "unknown"]


class Payload(BaseModel):
    """Every field is required unless it has a default, and there are no others."""

    model_config = ConfigDict(extra="forbid", strict=True)


class V1Event(Payload):
    """What an imported v1 event keeps (migration spec 4.5)."""

    event_id: int | str
    type: str
    description: str | None


class Change(Payload):
    old: Any
    new: Any


class SyncCounts(Payload):
    matched: int
    in_sync: int
    open: int
    ignored: int
    unmatched: int


class DeviceDiscovered(Payload):
    mac: str
    ip: str | None
    vendor: str | None
    hostname: str | None
    mac_is_random: bool
    source: str
    v1: V1Event | None = None


class DevicePresent(Payload):
    ip: str | None
    previous_state: Status
    absent_for_s: int | None
    resync: bool
    suppressed: bool
    v1: V1Event | None = None


class DeviceAbsent(Payload):
    last_present_at: str | None
    present_for_s: int | None
    resync: bool
    suppressed: bool
    v1: V1Event | None = None


class DeviceIpChanged(Payload):
    mac: str
    old_ip: str | None
    new_ip: str | None


class DeviceUpdated(Payload):
    changes: dict[str, Change]
    actor: str


class DeviceMerged(Payload):
    merged_id: str
    macs: list[str]
    merge_id: str
    actor: str


class DeviceUnmerged(Payload):
    restored_id: str
    mac: str
    merge_id: str
    actor: str


class DeviceMergeSuggested(Payload):
    merge_suggestion_id: str
    device_a: str
    device_b: str
    confidence: str | float
    evidence_kinds: list[str]


class DeviceForgotten(Payload):
    primary_mac: str
    actor: str


class DeviceSuggestionCreated(Payload):
    suggestion_id: str
    source: str
    field: str
    value: str


class DeviceSuggestionDecided(Payload):
    suggestion_id: str
    status: Status
    actor: str


class GroupChanged(Payload):
    change: Literal["created", "updated", "deleted", "members"]
    group_id: str
    member_count: int


class PresenceCycleCompleted(Payload):
    cycle_id: int
    source: LocationSource
    duration_ms: int
    present: int
    absent: int
    changes: int


class PresenceLocationChanged(Payload):
    from_: Location
    to: Location
    source: LocationSource

    model_config = ConfigDict(alias_generator=lambda name: name.removesuffix("_"))


class PresenceSourceChanged(Payload):
    from_: LocationSource
    to: LocationSource

    model_config = ConfigDict(alias_generator=lambda name: name.removesuffix("_"))


class PresencePaused(Payload):
    paused: bool
    actor: str


class AlertRaised(Payload):
    alert_id: str
    type: str
    severity: Severity
    title: str
    device_id: str | None
    occurrences: int


class AlertUpdated(Payload):
    alert_id: str
    from_status: Status
    to_status: Status
    actor: str
    snoozed_until: str | None


class IntegrationHealthChanged(Payload):
    integration: str
    from_state: Status
    to_state: Status
    from_breaker: Status
    to_breaker: Status
    error_code: str | None


class IntegrationCapabilitiesChanged(Payload):
    integration: str
    firmware: str | None
    added: list[str]
    removed: list[str]


class IntegrationBudgetExhausted(Payload):
    integration: str
    budget: Literal["login", "cloud_login", "request"]
    limit: int
    window_s: int


class ControlRequested(Payload):
    action_id: str
    action: str
    class_: str
    target: str | dict[str, Any]
    origin: str
    reason: str | None

    model_config = ConfigDict(alias_generator=lambda name: name.removesuffix("_"))


class ControlConfirmed(Payload):
    action_id: str
    action: str
    class_: str
    target: str | dict[str, Any]
    actor: str

    model_config = ConfigDict(alias_generator=lambda name: name.removesuffix("_"))


class ControlCompleted(Payload):
    action_id: str
    action: str
    status: Literal["verified", "unverified", "failed"]
    expected: Any
    observed: Any
    error_code: str | None


class ControlExpired(Payload):
    action_id: str
    from_status: Status


class ControlRejected(Payload):
    action_id: str
    actor: str


class SpeedtestCompleted(Payload):
    test_id: str
    status: Status
    download_mbps: float | None
    upload_mbps: float | None
    ping_ms: float | None
    trigger: str


class CellularUpdated(Payload):
    radio_sample_id: int
    band: str | None
    rsrp_dbm: float | None
    sinr_db: float | None
    cell_changed: bool


class CellularRadioChanged(Payload):
    change: Literal["band", "cell", "ca_count", "connection_type", "firmware"]
    old: str | int | None
    new: str | int | None


class MeshUpdated(Payload):
    nodes_online: int
    nodes_total: int
    clients: int
    changes: int


class MeshNodeChanged(Payload):
    node_mac: str
    from_status: Status
    to_status: Status
    reason: str | None


class MeshClientRoamed(Payload):
    client_mac: str
    from_node_mac: str | None
    to_node_mac: str | None


class SyncChecked(Payload):
    targets: dict[str, SyncCounts]
    auto_applied: int
    duration_ms: int


class SyncDriftDetected(Payload):
    target: str
    new_items: int
    open_items: int


class SyncItemChanged(Payload):
    item_id: str
    target: str
    from_status: Status
    to_status: Status
    actor: str


class FindingCreated(Payload):
    finding_id: str
    detector: str
    severity: Severity
    title: str
    subject: str | dict[str, Any] | None
    backfilled: bool


class FindingUpdated(Payload):
    finding_id: str
    detector: str
    last_confirmed_at: str


class FindingCleared(Payload):
    finding_id: str
    detector: str


class SummaryCreated(Payload):
    summary_id: str
    kind: str
    status: Status
    model: str | None


class SettingsChanged(Payload):
    keys: list[str]
    actor: str


class SecretChanged(Payload):
    name: str
    fingerprint: str | None
    actor: str


class BackupCompleted(Payload):
    file: str | None
    size_bytes: int | None
    sha256: str | None
    status: Status


class RetentionCompleted(Payload):
    deleted: dict[str, int]
    duration_ms: int


class RetentionDryRun(Payload):
    would_delete: dict[str, int]
    reason: Literal["after_import", "over_10_percent"]


class SystemStarted(Payload):
    version: str
    mode: str
    schema_version: int


class SystemStopping(Payload):
    reason: str


class StreamReset(Payload):
    reason: str


@dataclass(frozen=True)
class EventType:
    payload: type[Payload]
    subject_kind: str
    severities: tuple[Severity, ...]  # the first is the default
    persisted: bool = True


_INFO: tuple[Severity, ...] = ("info",)
_NOTICE: tuple[Severity, ...] = ("notice",)
_WARNING: tuple[Severity, ...] = ("warning",)
_ANY: tuple[Severity, ...] = ("info", "notice", "warning", "critical")


def _type(
    payload: type[Payload], subject_kind: str, severities: tuple[Severity, ...] = _INFO
) -> EventType:
    return EventType(payload, subject_kind, severities)


EVENT_TYPES: Mapping[str, EventType] = MappingProxyType(
    {
        "device.discovered": _type(DeviceDiscovered, "device", _NOTICE),
        "device.present": _type(DevicePresent, "device"),
        "device.absent": _type(DeviceAbsent, "device"),
        "device.ip_changed": _type(DeviceIpChanged, "device"),
        "device.updated": _type(DeviceUpdated, "device"),
        "device.merged": _type(DeviceMerged, "device", _NOTICE),
        "device.unmerged": _type(DeviceUnmerged, "device", _NOTICE),
        "device.merge_suggested": _type(DeviceMergeSuggested, "device"),
        "device.forgotten": _type(DeviceForgotten, "device", _NOTICE),
        "device.suggestion_created": _type(DeviceSuggestionCreated, "device"),
        "device.suggestion_decided": _type(DeviceSuggestionDecided, "device"),
        "group.changed": _type(GroupChanged, "group"),
        "presence.cycle_completed": _type(PresenceCycleCompleted, "presence"),
        "presence.location_changed": _type(PresenceLocationChanged, "presence", _NOTICE),
        "presence.source_changed": _type(PresenceSourceChanged, "presence"),
        "presence.paused": _type(PresencePaused, "presence"),
        "alert.raised": _type(AlertRaised, "alert", _ANY),
        "alert.updated": _type(AlertUpdated, "alert"),
        "integration.health_changed": _type(
            IntegrationHealthChanged, "integration", ("info", "warning")
        ),
        "integration.capabilities_changed": _type(IntegrationCapabilitiesChanged, "integration"),
        "integration.budget_exhausted": _type(IntegrationBudgetExhausted, "integration", _WARNING),
        "control.requested": _type(ControlRequested, "action", _NOTICE),
        "control.confirmed": _type(ControlConfirmed, "action", _NOTICE),
        "control.completed": _type(ControlCompleted, "action", ("notice", "warning")),
        "control.expired": _type(ControlExpired, "action"),
        "control.rejected": _type(ControlRejected, "action"),
        "speedtest.completed": _type(SpeedtestCompleted, "speedtest"),
        "cellular.updated": _type(CellularUpdated, "gateway"),
        "cellular.radio_changed": _type(CellularRadioChanged, "gateway", _NOTICE),
        "mesh.updated": _type(MeshUpdated, "mesh"),
        "mesh.node_changed": _type(MeshNodeChanged, "mesh_node", _NOTICE),
        "mesh.client_roamed": _type(MeshClientRoamed, "device"),
        "sync.checked": _type(SyncChecked, "sync"),
        "sync.drift_detected": _type(SyncDriftDetected, "sync", _NOTICE),
        "sync.item_changed": _type(SyncItemChanged, "sync_item"),
        "finding.created": _type(FindingCreated, "finding", _ANY),
        "finding.updated": _type(FindingUpdated, "finding"),
        "finding.cleared": _type(FindingCleared, "finding"),
        "summary.created": _type(SummaryCreated, "summary"),
        "settings.changed": _type(SettingsChanged, "settings"),
        "secret.changed": _type(SecretChanged, "secret", _NOTICE),
        "backup.completed": _type(BackupCompleted, "backup", ("info", "warning")),
        "retention.completed": _type(RetentionCompleted, "system"),
        "retention.dry_run": _type(RetentionDryRun, "system", _NOTICE),
        "system.started": _type(SystemStarted, "system"),
        "system.stopping": _type(SystemStopping, "system"),
        "stream.reset": EventType(StreamReset, "stream", _INFO, persisted=False),
    }
)


def validate_payload(kind: str, payload: Mapping[str, Any]) -> Payload:
    """Return the model of the payload.

    Raises ``ValueError`` for an unknown type, and its subclass ``pydantic.ValidationError`` for a
    payload that does not fit.
    """
    found = EVENT_TYPES.get(kind)
    if found is None:
        raise ValueError(f"unknown event type: {kind!r}")
    return found.payload.model_validate(dict(payload), by_name=False, by_alias=True)


def new_event(
    kind: str,
    *,
    occurred_at: int,
    payload: Mapping[str, Any],
    severity: Severity | None = None,
    subject_id: str | None = None,
    device_id: str | None = None,
    evidence: Any = None,
) -> PendingEvent:
    """Return a checked event for a write op to store."""
    validate_payload(kind, payload)
    found = EVENT_TYPES[kind]
    if not found.persisted:
        raise ValueError(f"an event of type {kind!r} is never stored")
    severity = severity or found.severities[0]
    if severity not in found.severities:
        raise ValueError(f"an event of type {kind!r} cannot have the severity {severity!r}")
    return PendingEvent(
        type=kind,
        occurred_at=occurred_at,
        severity=severity,
        subject_kind=found.subject_kind,
        subject_id=subject_id,
        device_id=device_id,
        payload=dict(payload),
        evidence=evidence,
    )


def envelope(event: CommittedEvent) -> dict[str, Any]:
    """Return the event as the API sends it (spec 7.1)."""
    return {
        "id": event.id,
        "type": event.type,
        "occurred_at": to_rfc3339(event.occurred_at),
        "severity": event.severity,
        "subject": {"kind": event.subject_kind, "id": event.subject_id},
        "device_id": event.device_id,
        "payload": dict(event.payload),
        "evidence": event.evidence,
    }


class Subscriber:
    """The queue of one stream. All of it belongs to the event loop of the bus."""

    def __init__(self, prefixes: tuple[str, ...], size: int) -> None:
        self._prefixes = prefixes
        self._queue: asyncio.Queue[CommittedEvent] = asyncio.Queue(maxsize=size)
        self.ended = asyncio.Event()  # no further event will be queued
        self.overflowed = False  # an event did not fit, so the connection has to end
        self.revoked = False  # the credential behind it may no longer be valid

    def wants(self, kind: str) -> bool:
        return not self._prefixes or kind.startswith(self._prefixes)

    def offer(self, event: CommittedEvent) -> None:
        if self.ended.is_set() or not self.wants(event.type):
            return
        try:
            self._queue.put_nowait(event)
        except asyncio.QueueFull:
            self.overflowed = True
            self.ended.set()

    async def next(self, timeout_s: float) -> CommittedEvent | None:
        """Return the next event, or None if none came within the time."""
        if self.cut:
            return None
        if not self._queue.empty():
            return self._queue.get_nowait()
        if not self.ended.is_set():
            with contextlib.suppress(TimeoutError):
                async with asyncio.timeout(timeout_s):
                    return await self._queue.get()
        return None

    @property
    def cut(self) -> bool:
        """Nothing more may be sent, not even what is queued or still to be replayed."""
        return self.overflowed or self.revoked

    @property
    def drained(self) -> bool:
        return self.cut or (self.ended.is_set() and self._queue.empty())


class EventBus:
    """Hands each committed event to every subscriber, once and in id order.

    It is built on the event loop that serves the streams. Only ``publish`` may be called from
    another thread.
    """

    def __init__(self, queue_size: int = QUEUE_SIZE) -> None:
        self._loop = asyncio.get_running_loop()
        self._queue_size = queue_size
        self._subscribers: set[Subscriber] = set()
        self.closed = False

    def publish(self, events: Sequence[CommittedEvent]) -> None:
        """The publish callback of the writer. It never blocks."""
        self._loop.call_soon_threadsafe(self._deliver, tuple(events))

    def subscribe(self, prefixes: tuple[str, ...] = ()) -> Subscriber:
        """Register a subscriber for the types that start with a prefix, or for all of them."""
        subscriber = Subscriber(prefixes, self._queue_size)
        if self.closed:
            subscriber.ended.set()
        else:
            self._subscribers.add(subscriber)
        return subscriber

    def unsubscribe(self, subscriber: Subscriber) -> None:
        self._subscribers.discard(subscriber)

    def close(self) -> None:
        """End every subscriber and take no new one. What is already queued can still be read."""
        self.closed = True
        self._end_all()

    def revoke(self) -> None:
        """Cut every subscriber off at once. Those with a valid credential connect again."""
        for subscriber in self._subscribers:
            subscriber.revoked = True
        self._end_all()

    def _end_all(self) -> None:
        for subscriber in self._subscribers:
            subscriber.ended.set()
        self._subscribers.clear()

    def _deliver(self, events: tuple[CommittedEvent, ...]) -> None:
        for subscriber in list(self._subscribers):
            for event in events:
                subscriber.offer(event)
            if subscriber.overflowed:
                self._subscribers.discard(subscriber)
