"""The status of each ``secret_refs`` row (spec 3.2 step 9 and 8.4). No value is stored here."""

import sqlite3
from collections.abc import Mapping
from enum import StrEnum

from homesentinel.db.writer import WriteOp, WriteResult


class Presence(StrEnum):
    """What a look for a Keychain item found, without reading it."""

    PRESENT = "present"
    MISSING = "missing"
    DORMANT = "dormant"


def update_presence(found: Mapping[str, Presence]) -> WriteOp[None]:
    """Return an op that records which items exist. It adds no row.

    An item that exists keeps ``unverified``, ``verified`` or ``failed``, which say more than
    ``present``.
    """

    def op(conn: sqlite3.Connection) -> WriteResult[None]:
        for name, presence in found.items():
            if presence is Presence.PRESENT:
                conn.execute(
                    "UPDATE secret_refs SET status = 'present'"
                    " WHERE name = ? AND status IN ('missing', 'dormant')",
                    (name,),
                )
            else:
                conn.execute(
                    "UPDATE secret_refs SET status = ? WHERE name = ?", (presence.value, name)
                )
        return WriteResult(None)

    return op
