"""Keyed fingerprints, which show that a secret changed without showing the secret (spec 8.4)."""

import base64
import hashlib
import hmac
import re
import secrets

from homesentinel.secrets.store import encode_value

_KEY_BYTES = 32
_KEY = re.compile(r"[A-Za-z0-9_-]{43}")


def new_fingerprint_key() -> str:
    """Return a random key in the form that ``platform/fingerprint_key`` holds."""
    return secrets.token_urlsafe(_KEY_BYTES)


def fingerprint(key: str, value: str) -> str:
    """Return ``hmac256:`` and 16 hex digits.

    The key is the value of ``platform/fingerprint_key``: 32 bytes as unpadded base64url.
    """
    if not _KEY.fullmatch(key):
        raise ValueError("the fingerprint key must be 32 bytes as unpadded base64url")
    digest = hmac.new(base64.urlsafe_b64decode(key + "="), encode_value(value), hashlib.sha256)
    return f"hmac256:{digest.hexdigest()[:16]}"
