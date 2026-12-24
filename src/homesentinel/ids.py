"""Prefixed ULIDs, for example ``dev_01JAFQ3V9GZ6X0T5R8M2C4K7WN``."""

import re
import secrets
from enum import StrEnum

from homesentinel.timeutil import SYSTEM_CLOCK, Clock

_ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"  # Crockford base32
_ULID_LENGTH = 26
_RANDOM_BITS = 80
_MAX_MS = 2**48 - 1
_ULID = re.compile(rf"[0-7][{_ALPHABET}]{{{_ULID_LENGTH - 1}}}")


class IdPrefix(StrEnum):
    """Every id prefix of the spec. Event ids are integers and have none."""

    DEVICE = "dev"
    GROUP = "grp"
    ALERT = "alr"
    ACTION = "act"
    FINDING = "fnd"
    SUMMARY = "sum"
    SPEED_TEST = "spd"
    MERGE = "mrg"
    MERGE_SUGGESTION = "mrs"
    SUGGESTION = "sug"
    SYNC_ITEM = "syn"
    MIGRATION_RUN = "mig"
    REQUEST = "req"


def new_ulid(clock: Clock = SYSTEM_CLOCK) -> str:
    """Return a ULID: 48 bits of milliseconds, then 80 random bits.

    Ids sort by creation time to the millisecond; the order within one millisecond is random.
    """
    now_ms = clock.now_ms()
    if not 0 <= now_ms <= _MAX_MS:
        raise ValueError(f"time does not fit in a ULID: {now_ms}")
    value = now_ms << _RANDOM_BITS | secrets.randbits(_RANDOM_BITS)
    return "".join(
        _ALPHABET[value >> shift & 31] for shift in range(5 * (_ULID_LENGTH - 1), -1, -5)
    )


def new_id(prefix: IdPrefix, clock: Clock = SYSTEM_CLOCK) -> str:
    """Return a new prefixed ULID."""
    return f"{prefix}_{new_ulid(clock)}"


def is_id(text: str, prefix: IdPrefix) -> bool:
    """Tell whether the text is a well-formed id with this prefix."""
    head, _, ulid = text.partition("_")
    return head == prefix and _ULID.fullmatch(ulid) is not None
