"""Database overrides of settings (spec 9.1). The API writes them from M0-13 on."""

import json
import sqlite3


def read_overrides(conn: sqlite3.Connection) -> dict[str, object]:
    """Return the stored override of every key, decoded from JSON.

    Raises ``ValueError``, naming the key and no value, when a stored value is not JSON.
    """
    overrides: dict[str, object] = {}
    for row in conn.execute("SELECT key, value_json FROM settings ORDER BY key"):
        try:
            overrides[row["key"]] = json.loads(row["value_json"])
        except (TypeError, ValueError):
            raise ValueError(f"{row['key']}: the database override is not valid JSON") from None
    return overrides
