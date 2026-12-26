"""Load settings: default < settings.toml < database override < environment (spec 9.1).

This module does not import the database layer; the caller passes the overrides as a mapping.
Error messages name keys and never include a value (spec 8.9).
"""

import os
import re
import tomllib
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Any, get_origin

from pydantic import ValidationError
from pydantic_core import ErrorDetails

from homesentinel.config.mutability import database_allowed, environment_allowed
from homesentinel.config.schema import KEYS, Settings

EXIT_CONFIG = 78  # EX_CONFIG (spec 10.2)
REQUIRED_KEYS = ("site.subnet", "router.host")

_ENV_PREFIX = "HS__"
_DEFAULT_HOME = Path("Library", "Application Support", "HomeSentinel-v2")
_SECTIONS = {".".join(key.split(".")[:n]) for key in KEYS for n in range(1, key.count(".") + 1)}
# The scrub list of spec 8.5, plus other common names of credentials.
_SECRET_NAME = re.compile(
    "password|passwd|passphrase|secret|token|cookie|authorization|stok|sysauth|sid|csrf|session"
    "|pin|hmac|signature|api_?key|private_key|credential",
    re.IGNORECASE,
)
# Event types of the catalog (spec 7.2) that the pattern above matches by accident.
_NOT_SECRET = {"secret.changed", "system.stopping"}


class ConfigError(Exception):
    """The configuration is not usable. Callers exit with ``exit_code``."""

    exit_code = EXIT_CONFIG

    def __init__(self, problems: Sequence[str]) -> None:
        super().__init__("\n".join(problems))
        self.problems = tuple(problems)


class Source(StrEnum):
    """Where an effective value came from."""

    DEFAULT = "default"
    FILE = "file"
    DATABASE = "database"
    ENVIRONMENT = "environment"


@dataclass(frozen=True)
class LoadedSettings:
    """Validated settings and the source of every key."""

    settings: Settings
    sources: Mapping[str, Source]
    path: Path  # the settings file, whether or not it exists

    def value(self, key: str) -> Any:
        """Return the effective value of a dotted key. Raises ``KeyError`` for unknown keys."""
        if key not in KEYS:
            raise KeyError(key)
        node: Any = self.settings
        for part in key.split("."):
            node = getattr(node, part)
        return node

    def require(self, *keys: str) -> None:
        """Fail, naming each key, when a command needs keys that are not set."""
        missing = [_not_set(key, self.path) for key in keys if self.value(key) is None]
        if missing:
            raise ConfigError(missing)


def _user_home(environ: Mapping[str, str]) -> Path:
    return Path(environ.get("HOME") or Path.home())


def default_home(environ: Mapping[str, str]) -> Path:
    return _user_home(environ) / _DEFAULT_HOME


def _expand(text: str, environ: Mapping[str, str]) -> str:
    """Expand a leading ``~``, using the passed environment."""
    if text == "~" or text.startswith("~/"):
        return str(_user_home(environ)) + text[1:]
    return text


def hs_home(environ: Mapping[str, str]) -> Path:
    """Return ``HS_HOME``, or the default folder when it is not set."""
    home = environ.get("HS_HOME")
    return Path(_expand(home, environ)) if home else default_home(environ)


def check_fake_adapters_home(adapters: str, environ: Mapping[str, str] | None = None) -> None:
    """Refuse fake adapters on the default ``HS_HOME`` (spec 4.6). The lifecycle calls this."""
    environ = os.environ if environ is None else environ
    if adapters != "fake":
        return
    home, default = hs_home(environ).resolve(), default_home(environ).resolve()
    # The default macOS file system ignores case, so compare that way too.
    same = str(home).casefold() == str(default).casefold() or (
        home.exists() and default.exists() and home.samefile(default)
    )
    if not environ.get("HS_HOME") or same:
        raise ConfigError(
            ["runtime.adapters is fake: set HS_HOME to a folder other than the default"]
        )


def _settings_path(environ: Mapping[str, str]) -> Path:
    override = environ.get("HS_SETTINGS")
    return Path(_expand(override, environ)) if override else hs_home(environ) / "settings.toml"


def chosen_adapters(environ: Mapping[str, str]) -> str:
    """Return ``runtime.adapters`` as the environment or the file sets it, before validation.

    The lifecycle needs it before it writes anything, also when other settings are wrong.
    """
    key, variable = "runtime.adapters", "HS__RUNTIME__ADAPTERS"
    raw = environ.get(variable)
    if raw is not None:
        # Without its quotes the value is refused later, but what it asks for is clear.
        return str(_read_environment({variable: raw}, []).get(key, raw.strip("\"' ")))
    try:
        return str(_read_file(_settings_path(environ), False, []).get(key, "real"))
    except ConfigError:
        return "real"


def _not_set(key: str, path: Path) -> str:
    return f"{key} is not set; add it to {path}"


def _looks_secret(key: str) -> str:
    return f"{key} looks like a secret; secrets are never settings (use the Keychain)"


def _refused(key: str) -> str:
    """Describe a key that does not exist."""
    if _SECRET_NAME.search(key.rpartition(".")[2]):
        return _looks_secret(key)
    return f"{key} is not a known setting"


def _unknown(name: str, value: object) -> Iterator[str]:
    """Name an unknown entry, or every field inside it when it holds tables."""
    if isinstance(value, dict) and value:
        for part, inner in value.items():
            yield from _unknown(f"{name}.{part}", inner)
    elif isinstance(value, list) and any(isinstance(item, dict | list) for item in value):
        for index, item in enumerate(value):
            yield from _unknown(f"{name}[{index}]", item)
    else:
        yield _refused(name)


def _misplaced(key: str, value: object) -> Iterator[str]:
    """Name the fields of tables inside a known setting, which has none.

    Each layer is checked before the merge, so that an override cannot hide them.
    """
    if isinstance(value, dict) and get_origin(KEYS[key].field.annotation) is dict:
        for part, inner in value.items():
            name = f"{key}.{part}"
            if isinstance(inner, dict | list):
                yield from _unknown(name, inner)
            elif part not in _NOT_SECRET and _SECRET_NAME.search(part):
                yield _looks_secret(name)
    elif isinstance(value, dict) and not value:
        yield f"{key} must be a value, not a table"
    elif isinstance(value, dict):
        yield from _unknown(key, value)
    elif isinstance(value, list):
        for index, item in enumerate(value):
            if isinstance(item, dict | list):
                yield from _unknown(f"{key}[{index}]", item)


def _flatten(
    table: Mapping[str, Any], prefix: str, values: dict[str, Any], problems: list[str]
) -> None:
    for part, value in table.items():
        name = prefix + part
        # A quoted TOML key with a dot must not pass for a nested key.
        if "." not in part and name in KEYS:
            problems.extend(_misplaced(name, value))
            values[name] = value
        elif "." not in part and name in _SECTIONS:
            if isinstance(value, dict):
                _flatten(value, f"{name}.", values, problems)
            else:
                problems.append(f"{name} must be a table")
        else:
            problems.extend(_unknown(name, value))


def _read_file(path: Path, required: bool, problems: list[str]) -> dict[str, Any]:
    try:
        with path.open("rb") as file:
            table = tomllib.load(file)
    except FileNotFoundError:
        if required:
            raise ConfigError([f"settings file not found: {path}"]) from None
        return {}
    except OSError as error:
        raise ConfigError([f"cannot read {path}: {error.strerror}"]) from None
    except tomllib.TOMLDecodeError as error:
        # The parser's message can quote the file, so keep only the position.
        position = re.search(r"\(at [^()]*\)$", str(error))
        where = f" {position.group()}" if position else ""
        raise ConfigError([f"{path} is not valid TOML{where}"]) from None
    except UnicodeDecodeError:
        raise ConfigError([f"{path} is not UTF-8 text"]) from None
    values: dict[str, Any] = {}
    _flatten(table, "", values, problems)
    return values


def _read_database(overrides: Mapping[str, object], problems: list[str]) -> dict[str, Any]:
    values: dict[str, Any] = {}
    for key, value in overrides.items():
        # The caller decodes these from storage, so do not trust the type of a name.
        if not isinstance(key, str):
            problems.append("every key must be text (database override)")
        elif isinstance(value, dict) and not all(isinstance(part, str) for part in value):
            problems.append(f"{key}: every entry name must be text (database override)")
        elif key not in KEYS:
            problems.append(f"{_refused(key)} (database override)")
        elif not database_allowed(KEYS[key].mutability):
            problems.append(f"{key} cannot have a database override; set it in the settings file")
        else:
            problems.extend(_misplaced(key, value))
            values[key] = value
    return values


def _read_environment(environ: Mapping[str, str], problems: list[str]) -> dict[str, Any]:
    values: dict[str, Any] = {}
    for variable in sorted(name for name in environ if name.startswith(_ENV_PREFIX)):
        rest = variable.removeprefix(_ENV_PREFIX)
        key = rest.lower().replace("__", ".")
        if not environment_allowed(key):
            problems.append(f"{key} can never come from the environment; unset {variable}")
            continue
        if key not in KEYS:
            problems.append(f"{_refused(key)} (environment variable {variable})")
            continue
        canonical = _ENV_PREFIX + key.upper().replace(".", "__")
        if variable != canonical:
            problems.append(f"{key}: {variable} must be written {canonical}")
            continue
        try:
            parsed = tomllib.loads(f"value = {environ[variable]}")
        except tomllib.TOMLDecodeError:
            parsed = {}
        if set(parsed) != {"value"}:
            problems.append(f"{key}: {variable} is not a TOML literal (strings need quotes)")
            continue
        problems.extend(_misplaced(key, parsed["value"]))
        values[key] = parsed["value"]
    return values


def _nest(values: Mapping[str, Any]) -> dict[str, Any]:
    tree: dict[str, Any] = {}
    for key, value in values.items():
        *sections, name = key.split(".")
        node = tree
        for section in sections:
            node = node.setdefault(section, {})
        node[name] = value
    return tree


def _describe(error: ErrorDetails) -> list[str]:
    """Turn one pydantic error into messages that name the key and hold no value."""
    location = error["loc"]
    if not location:  # the cross-field rules, which write their own messages
        return error["msg"].removeprefix("Value error, ").split("\n")
    key = ""
    for part in location:
        key += f"[{part}]" if isinstance(part, int) else f".{part}" if key else part
    message = error["msg"].removeprefix("Value error, ")
    info = KEYS.get(".".join(str(part) for part in location))
    if info and error["type"] in ("greater_than_equal", "less_than_equal"):
        bounds: dict[str, int] = {}
        for item in info.field.metadata:
            for name in ("ge", "le"):
                if hasattr(item, name):
                    bounds[name] = getattr(item, name)
        if len(bounds) == 2:
            message = f"must be between {bounds['ge']} and {bounds['le']}"
            message += f"; {info.note}" if info.note else ""
    return [f"{key}: {message}"]


def load_settings(
    *,
    environ: Mapping[str, str] | None = None,
    path: Path | None = None,
    database: Mapping[str, object] | None = None,
    for_serve: bool = False,
) -> LoadedSettings:
    """Load and validate the settings, or raise ``ConfigError`` with every problem found.

    ``path`` replaces the settings file (``hs config validate --file``). A file named by
    ``path`` or ``HS_SETTINGS`` must exist. Only ``for_serve`` demands the required keys.
    """
    environ = os.environ if environ is None else environ
    named = path is not None or bool(environ.get("HS_SETTINGS"))
    if path is None:
        path = _settings_path(environ)

    problems: list[str] = []
    layers = (
        (Source.FILE, _read_file(path, named, problems)),
        (Source.DATABASE, _read_database(database or {}, problems)),
        (Source.ENVIRONMENT, _read_environment(environ, problems)),
    )
    values: dict[str, Any] = {}
    sources = dict.fromkeys(KEYS, Source.DEFAULT)
    for source, layer in layers:
        values.update(layer)
        sources.update(dict.fromkeys(layer, source))

    if for_serve:
        problems.extend(_not_set(key, path) for key in REQUIRED_KEYS if key not in values)

    # Expand after merging, so that defaults are expanded too.
    home = str(hs_home(environ))
    for key, info in KEYS.items():
        if info.local_path:
            value = values.get(key, info.field.default)
            if isinstance(value, str):
                if value == "$HS_HOME" or value.startswith("$HS_HOME/"):
                    value = home + value.removeprefix("$HS_HOME")
                values[key] = _expand(value, environ)

    try:
        settings = Settings.model_validate(_nest(values))
    except ValidationError as error:
        for detail in error.errors(include_url=False, include_input=False):
            problems.extend(_describe(detail))
        raise ConfigError(problems) from None
    if problems:
        raise ConfigError(problems)
    return LoadedSettings(settings=settings, sources=sources, path=path)
