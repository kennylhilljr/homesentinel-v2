import re
from pathlib import Path

import pytest

from homesentinel.secrets.names import KEYCHAIN_ITEMS, KEYCHAIN_SERVICE, Dormancy, keychain_item
from homesentinel.secrets.store import SecretStoreError

SPEC = Path(__file__).parents[3] / "docs/spec/SPEC-v1.md"


def test_items_are_exactly_those_of_the_spec() -> None:
    section = SPEC.read_text().partition("### 8.4 ")[2].partition("### 8.5 ")[0]
    rows = re.findall(r"^\| `([a-z]+/[a-z0-9_]+)` \| (.*?) \|", section, flags=re.M)
    assert len(rows) == 11
    assert list(KEYCHAIN_ITEMS) == [name for name, _ in rows]
    dormant = [name for name, holds in rows if "dormant" in holds]
    assert dormant == [
        name for name, item in KEYCHAIN_ITEMS.items() if item.dormancy is not Dormancy.NEVER
    ]


def test_each_item_is_filed_under_its_name() -> None:
    assert KEYCHAIN_SERVICE == "homesentinel-v2"
    for name, item in KEYCHAIN_ITEMS.items():
        assert item.name == name == f"{item.integration}/{item.field}"
        assert item.label == f"HomeSentinel v2 {name}"
        assert keychain_item(name) is item


def test_dormant_items() -> None:
    def dormant(enabled: bool) -> set[str]:
        return {n for n, item in KEYCHAIN_ITEMS.items() if item.is_dormant(enabled=enabled)}

    alarmcom = {"alarmcom/password", "alarmcom/twofa_cookie"}
    assert dormant(enabled=True) == alarmcom
    assert dormant(enabled=False) == alarmcom | {"hiboost/password"}


@pytest.mark.parametrize("name", ["", "router", "router/other", "Router/password", "a/b -w x\n"])
def test_other_names_are_refused(name: str) -> None:
    with pytest.raises(SecretStoreError, match="not a registered secret"):
        keychain_item(name)


def test_the_registry_is_read_only() -> None:
    with pytest.raises(TypeError):
        KEYCHAIN_ITEMS["router/other"] = KEYCHAIN_ITEMS["router/password"]  # type: ignore[index]
