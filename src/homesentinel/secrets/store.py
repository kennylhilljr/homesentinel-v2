"""The interface of a secret store, and the rules for values that every store applies."""

from collections.abc import Callable
from typing import Protocol

# `security -i` splits an input line after 4096 bytes and runs the rest as another command. This
# limit keeps the line of a write, which holds the value in hex and a Keychain path, below that.
MAX_VALUE_BYTES = 1800

type ReadHook = Callable[[str, str], None]
"""Called with the item name and the value on every read, before the reader gets the value."""


class SecretStoreError(Exception):
    """A secret could not be read or written. The message never holds a value."""


class SecretMissingError(SecretStoreError):
    """The store has no value for this item."""

    def __init__(self, name: str) -> None:
        super().__init__(f"secret is missing: {name}")
        self.name = name


class SecretStore(Protocol):
    """Holds one text value for each name in ``KEYCHAIN_ITEMS``.

    Every method raises ``SecretStoreError`` for another name and when the store fails.
    """

    def get(self, name: str) -> str:
        """Return the value, or raise ``SecretMissingError``."""
        ...

    def set(self, name: str, value: str) -> None:
        """Create or replace the value."""
        ...

    def delete(self, name: str) -> bool:
        """Remove the value; return False if there was none."""
        ...

    def exists(self, name: str) -> bool:
        """Tell whether there is a value, without reading it."""
        ...


def encode_value(value: str) -> bytes:
    """Return the UTF-8 bytes of a value, or raise ``SecretStoreError`` if it cannot be stored."""
    # Not from an except block: a UnicodeEncodeError holds the value.
    if any("\ud800" <= character <= "\udfff" for character in value):
        raise SecretStoreError("a secret must be valid Unicode text")
    data = value.encode()
    if not data:
        raise SecretStoreError("a secret must not be empty")
    if len(data) > MAX_VALUE_BYTES:
        raise SecretStoreError(f"a secret must not be longer than {MAX_VALUE_BYTES} bytes")
    return data
