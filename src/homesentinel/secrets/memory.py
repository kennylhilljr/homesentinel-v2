"""A secret store in process memory, for tests and fake mode."""

from collections.abc import Mapping

from homesentinel.secrets.names import keychain_item
from homesentinel.secrets.store import ReadHook, SecretMissingError, encode_value


class MemorySecretStore:
    """Behaves like ``KeychainSecretStore`` and forgets everything when the process ends."""

    def __init__(
        self, values: Mapping[str, str] | None = None, *, on_read: ReadHook | None = None
    ) -> None:
        self._on_read = on_read
        self._values: dict[str, str] = {}
        for name, value in (values or {}).items():
            self.set(name, value)

    def get(self, name: str) -> str:
        value = self._values.get(keychain_item(name).name)
        if value is None:
            raise SecretMissingError(name)
        if self._on_read is not None:
            self._on_read(name, value)
        return value

    def set(self, name: str, value: str) -> None:
        keychain_item(name)
        encode_value(value)
        self._values[name] = value

    def delete(self, name: str) -> bool:
        return self._values.pop(keychain_item(name).name, None) is not None

    def exists(self, name: str) -> bool:
        return keychain_item(name).name in self._values
