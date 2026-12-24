"""Typed settings (spec section 9)."""

from homesentinel.config.loader import (
    EXIT_CONFIG,
    REQUIRED_KEYS,
    ConfigError,
    LoadedSettings,
    Source,
    check_fake_adapters_home,
    hs_home,
    load_settings,
)
from homesentinel.config.mutability import Mutability, effective_mutability
from homesentinel.config.schema import KEYS, KeyInfo, Settings

__all__ = [
    "EXIT_CONFIG",
    "KEYS",
    "REQUIRED_KEYS",
    "ConfigError",
    "KeyInfo",
    "LoadedSettings",
    "Mutability",
    "Settings",
    "Source",
    "check_fake_adapters_home",
    "effective_mutability",
    "hs_home",
    "load_settings",
]
