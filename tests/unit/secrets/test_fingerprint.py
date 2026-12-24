import re

import pytest

from homesentinel.secrets.fingerprint import fingerprint, new_fingerprint_key
from homesentinel.secrets.memory import MemorySecretStore
from homesentinel.secrets.store import SecretStoreError

KEY = "AAECAwQFBgcICQoLDA0ODxAREhMUFRYXGBkaGxwdHh8"  # the bytes 0 to 31


def test_known_value() -> None:
    # printf value-1 | openssl dgst -sha256 -mac HMAC -macopt hexkey:000102...1f
    assert fingerprint(KEY, "value-1") == "hmac256:c3f533b1f897f76f"


def test_depends_on_the_value_and_the_key() -> None:
    other = new_fingerprint_key()
    prints = {fingerprint(key, value) for key in (KEY, other) for value in ("a", "b", "\u00fc")}
    assert len(prints) == 6
    assert all(re.fullmatch(r"hmac256:[0-9a-f]{16}", text) for text in prints)


def test_new_keys_are_random_and_can_be_stored() -> None:
    key = new_fingerprint_key()
    assert key != new_fingerprint_key()
    store = MemorySecretStore({"platform/fingerprint_key": key})
    assert fingerprint(store.get("platform/fingerprint_key"), "a") == fingerprint(key, "a")


@pytest.mark.parametrize("key", ["", "canary", KEY + "=", KEY[:-1], KEY + "\n", "!" * 43])
def test_malformed_keys_are_refused_and_not_shown(key: str) -> None:
    with pytest.raises(ValueError, match="32 bytes") as caught:
        fingerprint(key, "a")
    assert "canary" not in str(caught.value)


def test_a_value_that_cannot_be_stored_has_no_fingerprint() -> None:
    with pytest.raises(SecretStoreError):
        fingerprint(KEY, "")
