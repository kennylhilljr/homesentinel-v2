"""Who may set each key (spec 9.1). Each key declares its mutability in ``schema.py``."""

from enum import StrEnum


class Mutability(StrEnum):
    """Who may write a database override of a key."""

    FILE = "file"  # nobody: settings file or environment only, restart required
    API = "api"  # PATCH /settings, hs config set and the UI; applied live
    COMMAND = "command"  # only the named hs command or service routine; applied live


def effective_mutability(key: str, declared: Mutability, mode: str) -> Mutability:
    """Apply the one rule that depends on the run mode."""
    if key == "deco.enabled" and mode == "primary":
        return Mutability.API
    return declared


def database_allowed(declared: Mutability) -> bool:
    """Tell whether a database override of the key may exist at all."""
    return declared is not Mutability.FILE


def environment_allowed(key: str) -> bool:
    """Access settings and the run mode never come from the environment (platform FR-35.3)."""
    return key.partition(".")[0] != "auth" and key not in ("runtime", "runtime.mode")
