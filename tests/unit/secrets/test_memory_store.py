"""What only the memory store has. test_keychain.py runs the shared behavior on both stores."""

import pytest

from homesentinel.secrets.memory import MemorySecretStore
from homesentinel.secrets.names import KEYCHAIN_ITEMS
from homesentinel.secrets.store import SecretStoreError


def test_starts_empty() -> None:
    store = MemorySecretStore()
    assert not any(store.exists(name) for name in KEYCHAIN_ITEMS)


def test_can_start_with_a_value_for_every_item() -> None:
    values = {name: f"canary for {name}" for name in KEYCHAIN_ITEMS}
    store = MemorySecretStore(values)
    assert {name: store.get(name) for name in KEYCHAIN_ITEMS} == values


def test_does_not_share_the_initial_mapping() -> None:
    values = {"router/password": "one"}
    store = MemorySecretStore(values)
    store.set("router/password", "two")
    assert values == {"router/password": "one"}


def test_initial_values_are_checked() -> None:
    with pytest.raises(SecretStoreError):
        MemorySecretStore({"router/other": "x"})
    with pytest.raises(SecretStoreError):
        MemorySecretStore({"router/password": ""})


def test_repr_does_not_show_values() -> None:
    assert "canary" not in repr(MemorySecretStore({"router/password": "canary"}))
