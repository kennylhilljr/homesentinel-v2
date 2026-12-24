"""Every secret that HomeSentinel may store, by its Keychain account name (spec 8.4)."""

from collections.abc import Mapping
from dataclasses import dataclass
from enum import Enum, auto
from types import MappingProxyType

from homesentinel.secrets.store import SecretStoreError

KEYCHAIN_SERVICE = "homesentinel-v2"


class Dormancy(Enum):
    """When an item is only kept, so that nothing reads it or reports it missing."""

    NEVER = auto()
    WHILE_DISABLED = auto()
    ALWAYS = auto()


@dataclass(frozen=True)
class KeychainItem:
    integration: str
    field: str
    dormancy: Dormancy = Dormancy.NEVER

    @property
    def name(self) -> str:
        """The Keychain account, for example ``router/password``."""
        return f"{self.integration}/{self.field}"

    @property
    def label(self) -> str:
        return f"HomeSentinel v2 {self.name}"

    def is_dormant(self, *, enabled: bool) -> bool:
        """Tell whether the item is dormant while its integration is enabled or not."""
        return self.dormancy is Dormancy.ALWAYS or (
            self.dormancy is Dormancy.WHILE_DISABLED and not enabled
        )


KEYCHAIN_ITEMS: Mapping[str, KeychainItem] = MappingProxyType(
    {
        item.name: item
        for item in (
            KeychainItem("platform", "cli_token"),
            KeychainItem("platform", "mcp_token"),
            KeychainItem("platform", "security_pin"),
            KeychainItem("platform", "fingerprint_key"),
            KeychainItem("router", "password"),
            KeychainItem("router", "ssh_password"),
            KeychainItem("router", "ssh_key_passphrase"),
            KeychainItem("deco", "password"),
            KeychainItem("hiboost", "password", Dormancy.WHILE_DISABLED),
            KeychainItem("alarmcom", "password", Dormancy.ALWAYS),
            KeychainItem("alarmcom", "twofa_cookie", Dormancy.ALWAYS),
        )
    }
)


def keychain_item(name: str) -> KeychainItem:
    """Return the registered item, or raise ``SecretStoreError`` for any other name."""
    item = KEYCHAIN_ITEMS.get(name)
    if item is None:
        raise SecretStoreError(f"not a registered secret: {name!r}")
    return item
