"""The audit log as data: entries, their checks and the hash chain (spec 8.6, platform FR-30).

``db/repos/audit.py`` stores the entries. Nothing here reads or writes.
"""

import hashlib
import json
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

from homesentinel.secrets.redact import Redactor

ZERO_HASH = "0" * 64  # the `prev_hash` of the first entry
HASHED_FIELDS = (
    "seq",
    "at",
    "actor_kind",
    "actor_id",
    "category",
    "action",
    "target",
    "outcome",
    "detail_json",
    "prev_hash",
)
_ACTION = re.compile(r"[a-z][a-z0-9_.]{0,99}")
_MAX_TEXT = 200  # of an actor id or a target


class ActorKind(StrEnum):
    OWNER_UI = "owner_ui"
    OWNER_CLI = "owner_cli"
    AGENT_MCP = "agent_mcp"
    SYSTEM = "system"
    MIGRATION = "migration"


class Category(StrEnum):
    CONTROL = "control"
    CREDENTIAL = "credential"
    SETTINGS = "settings"
    AUTH = "auth"
    MIGRATION = "migration"
    BACKUP = "backup"
    INTEGRATION = "integration"


class Outcome(StrEnum):
    REQUESTED = "requested"
    PREPARED = "prepared"
    CONFIRMED = "confirmed"
    VERIFIED = "verified"
    UNVERIFIED = "unverified"
    FAILED = "failed"
    DENIED = "denied"
    REJECTED = "rejected"
    EXPIRED = "expired"
    OK = "ok"


@dataclass(frozen=True, kw_only=True)
class NewEntry:
    """An entry before it has its place in the chain. Raises ``ValueError`` if it is not valid.

    ``detail["confirmation"]``, the confirmation evidence, may hold only its type.
    """

    at: int  # ms
    actor_kind: ActorKind
    actor_id: str
    category: Category
    action: str
    outcome: Outcome
    target: str | None = None
    detail: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        # Each raises ValueError for another name.
        ActorKind(self.actor_kind)
        Category(self.category)
        Outcome(self.outcome)
        if type(self.at) is not int or self.at < 0:
            raise ValueError("the time must be milliseconds since the epoch")
        if not 0 < len(self.actor_id) <= _MAX_TEXT:
            raise ValueError("the actor id is empty or too long")
        if not _ACTION.fullmatch(self.action):
            raise ValueError(f"not an action name: {self.action!r}")
        if self.target is not None and len(self.target) > _MAX_TEXT:
            raise ValueError("the target is too long")
        if not isinstance(self.detail, Mapping):
            raise ValueError("the detail must be a mapping")
        if "confirmation" in self.detail:
            evidence = self.detail["confirmation"]
            if not (
                isinstance(evidence, Mapping)
                and set(evidence) == {"type"}
                and isinstance(evidence["type"], str)
            ):
                raise ValueError("confirmation evidence may hold only its type")


class CliEvent(StrEnum):
    """What a CLI command may report, because only the service writes (ADR 0006, spec 6.5)."""

    PIN_FAILED = "pin_failed"
    PIN_SET = "pin_set"
    PIN_CHANGED = "pin_changed"
    TOKEN_ROTATED = "token_rotated"  # noqa: S105  (an event name)
    SERVICE_INSTALLED = "service_installed"
    SERVICE_UPGRADED = "service_upgraded"
    SERVICE_ROLLED_BACK = "service_rolled_back"
    SERVICE_UNINSTALLED = "service_uninstalled"


# The PIN lockout counts the entries with the action `pin.failed` (spec 6.6).
_CLI_EVENTS: Mapping[CliEvent, tuple[Category, str, Outcome]] = {
    CliEvent.PIN_FAILED: (Category.AUTH, "pin.failed", Outcome.DENIED),
    CliEvent.PIN_SET: (Category.CREDENTIAL, "pin.set", Outcome.OK),
    CliEvent.PIN_CHANGED: (Category.CREDENTIAL, "pin.changed", Outcome.OK),
    CliEvent.TOKEN_ROTATED: (Category.CREDENTIAL, "token.rotated", Outcome.OK),
    CliEvent.SERVICE_INSTALLED: (Category.CONTROL, "service.install", Outcome.OK),
    CliEvent.SERVICE_UPGRADED: (Category.CONTROL, "service.upgrade", Outcome.OK),
    CliEvent.SERVICE_ROLLED_BACK: (Category.CONTROL, "service.rollback", Outcome.OK),
    CliEvent.SERVICE_UNINSTALLED: (Category.CONTROL, "service.uninstall", Outcome.OK),
}
TOKEN_SCOPES = ("cli", "mcp")


def cli_entry(event: CliEvent, *, actor_id: str, at: int, scope: str | None = None) -> NewEntry:
    """Return the entry for a CLI event. ``scope`` names the rotated token, and only that."""
    if event is CliEvent.TOKEN_ROTATED:
        if scope not in TOKEN_SCOPES:
            raise ValueError("a token rotation needs the scope cli or mcp")
    elif scope is not None:
        raise ValueError("only a token rotation has a scope")
    category, action, outcome = _CLI_EVENTS[event]
    return NewEntry(
        at=at,
        actor_kind=ActorKind.OWNER_CLI,
        actor_id=actor_id,
        category=category,
        action=action,
        outcome=outcome,
        target=scope,
    )


def canonical_json(value: object) -> str:
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    )


def detail_json(detail: Mapping[str, Any], redactor: Redactor) -> str:
    """Return the detail as it is stored and hashed: redacted first."""
    return canonical_json(redactor.redact(detail))


def chain_hash(row: Mapping[str, Any]) -> str:
    """Return the hash of a row, over every column but ``hash`` itself."""
    text = canonical_json({name: row[name] for name in HASHED_FIELDS})
    return hashlib.sha256(text.encode()).hexdigest()


@dataclass(frozen=True)
class Verification:
    checked: int  # entries that were found good
    first_bad_seq: int | None  # an altered entry, or the number of a missing one

    @property
    def ok(self) -> bool:
        return self.first_bad_seq is None


def verify_chain(
    rows: Iterable[Mapping[str, Any]], *, first_seq: int = 1, prev_hash: str = ZERO_HASH
) -> Verification:
    """Check rows in ``seq`` order, starting after the entry that has ``prev_hash``.

    A chain cannot show that its latest entries were cut off; the anchors of spec 8.6 can.
    """
    checked = 0
    for row in rows:
        expected = first_seq + checked
        if row["seq"] != expected:
            return Verification(checked, min(row["seq"], expected))
        try:
            good = row["prev_hash"] == prev_hash and row["hash"] == chain_hash(row)
        except (TypeError, ValueError):  # a value that no entry can hold
            good = False
        if not good:
            return Verification(checked, expected)
        prev_hash = row["hash"]
        checked += 1
    return Verification(checked, None)
