"""Fixtures: recording, sanitizing and replay of exchanges with a device (spec 4.6).

A recorder keeps every exchange in memory. ``FixtureRecorder.save`` sanitizes and scans all of them
before it writes the first file, so that nothing real reaches the disk, and so that a secret or a
name that turns up late in a session is also removed from what was recorded before it.
"""

import hashlib
import ipaddress
import json
import re
from base64 import b64decode, b64encode
from collections.abc import Awaitable, Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path
from typing import Any, Literal
from urllib.parse import parse_qsl, urlencode

import httpx

from homesentinel.secrets.redact import Redactor, is_secret_name
from homesentinel.timeutil import SYSTEM_CLOCK, Clock, to_rfc3339

REDACTED = "REDACTED"

type Scan = Callable[[str, str], Sequence[object]]
"""``scan_text`` of ``tools/scan_secrets.py``: takes a file name and a text, returns findings."""


class FixtureError(Exception):
    """An exchange cannot be sanitized, saved or replayed. The message holds no recorded data."""


@dataclass(frozen=True)
class SshResult:
    exit_status: int
    stdout: str
    stderr: str = ""


type SshExec = Callable[[str, Mapping[str, str]], Awaitable[SshResult]]
"""Runs the command template with this id and these parameters (spec 4.7)."""


@dataclass
class Exchange:
    operation: str
    request: dict[str, Any]
    response: dict[str, Any]


# Sanitizing.

_MARKER = re.compile(r"\[REDACTED(?::[^\]]*)?\]")
_ACCOUNT_MARKER = "[REDACTED:"

# Names are compared in lower case and without punctuation. The redactor has its own list for
# passwords, tokens, cookies and sessions, which applies as well.
_DENIED = frozenset({
    "serial", "serialno", "serialnumber", "sn", "imei", "imsi", "iccid", "msisdn", "phonenumber",
    "key", "psk", "wpakey", "wpapsk", "presharedkey", "auth", "xauth", "credential", "credentials",
    "nonce", "latitude", "longitude", "lat", "lon", "lng",
})  # fmt: skip
_DENIED_FOR: Mapping[str, frozenset[str]] = {"deco": frozenset({"sign"})}
# The encrypted body of a Deco call: a plain answer has an object under the same name.
_OPAQUE_FOR: Mapping[str, frozenset[str]] = {"deco": frozenset({"data"})}
_KINDS: Mapping[str, str] = {
    name: kind
    for kind, names in {
        "host": (
            "name", "host", "hostname", "nickname", "customnickname", "alias", "devicename",
            "clientname", "friendlyname", "displayname",
        ),
        "user": ("username", "user", "account", "accountname", "email", "owner"),
        "id": ("clientid", "duid", "deviceid", "boosterid"),
        "cell": (
            "cellid", "ci", "cid", "nci", "ncgi", "eci", "ecgi", "enb", "enbid", "enodeb",
            "enodebid", "gnb", "gnbid", "tac", "lac",
        ),
        "pci": ("pci", "physicalcellid"),
        "arfcn": ("arfcn", "earfcn", "nrarfcn"),
        "section": ("section",),
    }.items()
    for name in names
}  # fmt: skip
# Under these the names are public data of Ookla, or interfaces of the router.
_PUBLIC_PARENTS = frozenset({"server", "interface"})
# Under these an object is a map from the name of a device to what is known about it, if every value
# in it is an object.
_MAPS_BY_NAME = frozenset({"clients", "devices", "hosts", "leases", "stations"})
# A key with one of these names is a field, even if a device has the same name.
_KNOWN_FIELDS = _KINDS.keys() | _MAPS_BY_NAME | {"mac", "macaddr", "bssid", "ssid"}
_NOT_A_NAME = frozenset({"", "*", "-", "unknown", "none", "null", "root", "admin"})
_PLACEHOLDER = re.compile(r"(?:host|ssid|user|id|cell|pci|arfcn|section)[-_][0-9]{1,5}|REDACTED")
_EMAIL = re.compile(r"(?<![\w.+-])[\w.+-]++(?:@|%40)(?:[\w-]++\.)+[A-Za-z]{2,}")
_FAKE_EMAIL = "user@example.invalid"

_IPV4 = re.compile(r"(?<![\w.])(?:[0-9]{1,3}\.){3}[0-9]{1,3}(?!\w|\.[0-9])")
_IPV6 = re.compile(r"(?<![0-9A-Za-z])[0-9A-Fa-f:]*:[0-9A-Fa-f:]*(?:(?:\.[0-9]{1,3}){3})?(?!\w)")
_COLON = "(?::|%3[Aa])"
_OCTETS = re.compile(
    rf"(?<![0-9A-Za-z])(?:[0-9A-Fa-f]{{1,2}}(?:{_COLON}[0-9A-Fa-f]{{1,2}}){{5,}}"
    r"|[0-9A-Fa-f]{2}(?:-[0-9A-Fa-f]{2}){5,})(?![0-9A-Za-z])"
)
_DOTTED_MAC = re.compile(r"(?<![\w.])[0-9A-Fa-f]{4}(?:\.[0-9A-Fa-f]{4}){2}(?![\w.])")
_BARE_MAC = re.compile(r"(?<![0-9A-Za-z])((?:hs_)?)([0-9A-Fa-f]{12})(?![0-9A-Za-z])")

_LEASE = re.compile(
    r"^(?P<expiry>[0-9]+) (?P<mac>\S+) (?P<ip>\S+) (?P<host>\S+) (?P<id>\S+)[ \t]*$", re.MULTILINE
)
_LEASE_SERVER = re.compile(r"^duid \S+", re.MULTILINE)
_SECTION = re.compile(r"\b(?P<package>dhcp|wireless)\.(?P<section>[A-Za-z0-9_]+)(?=[.=])")
_ANONYMOUS_SECTION = re.compile(r"cfg[0-9a-f]+|hs_[0-9a-f]{12}")
# A name in text, and its value: `a='b' 'c'`, `a=b`, `"a": "b"`, `a: b c` or `option a 'b'`.
_ASSIGNMENT = re.compile(
    r"""(?<![\w.@\[\]-])(?P<name>[A-Za-z][\w.@\[\]-]*+)"""
    r"""(?:["']?[ \t]*+(?P<separator>[=:])[ \t]*+|[ \t]++(?=["']))"""
)
# A word as a shell reads it, which is how UCI prints a value: 'it'\\''s' is one word. A JSON
# string is one as well.
_QUOTED_WORD = re.compile(
    r"""(?=["'])(?:'[^']*'|"(?:[^"\\]|\\.)*"|\\.|[^\s'"\\,;&}\]])+""", re.DOTALL
)
_WORD_PART = re.compile(r"""'([^']*)'|"((?:[^"\\]|\\.)*)"|\\(.)""", re.DOTALL)
_WORD = re.compile(r"""[^\s,;&"]*""")
_LINE = re.compile(r"[^\n]*")
# An unquoted secret can hold spaces and punctuation, so it ends where the next name begins.
_UNTIL_NEXT_NAME = re.compile(r"(?:(?![ \t&;,][\w.@\[\]-]++=)[^\n])*")
_UCI_KEY = re.compile(r"^(?:dhcp|wireless|network|system)\.[\w.@\[\]-]+(?==)", re.MULTILINE)
_FIELD_END = re.compile(r"""["']?[ \t]*[=:]""")
# An address without separators is known only by the name before it.
_NAMED_MAC = re.compile(
    r"""(?:mac|bssid|hwaddr|lladdr)[\w-]{0,30}["']?\s{0,3}[:= ]\s{0,3}[\["']{0,4}"""
    r"""((?:[0-9a-f]{12}[\s"',]{1,4})*[0-9a-f]{12})(?![0-9a-z])""",
    re.IGNORECASE,
)
_DIGITS_OF_MAC = re.compile(r"(?<![0-9A-Za-z])[0-9A-Fa-f]{12}(?![0-9A-Za-z])")


def _simple(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", name.lower())


def pseudonym(mac: str) -> str:
    """Return the pseudonym of a normalized MAC address. It keeps the vendor part."""
    digest = hashlib.sha256(f"hs-fixture:{mac}".encode()).digest()
    return mac[:9] + digest[:3].hex(":")


@dataclass(frozen=True)
class Layout:
    """What is fixed in the protocol of a device. An adapter module offers it as ``LAYOUT``.

    A device can be called like a part of a path or like a field. Its name is replaced wherever it
    stands, except where this says that the word belongs to the protocol.

    ``routes`` are paths such as ``/devices/{hostname}``. Their fixed parts stay, and a part in
    braces is sanitized like a field of that name. The first route that matches counts.
    ``fields`` are names of fields in JSON, forms and queries.
    ``maps_by_name`` are the fields whose object has names of devices as its keys. A command or a
    route in it says that of the whole answer, and nothing of the request.
    """

    routes: Sequence[str] = ()
    fields: frozenset[str] = frozenset()
    maps_by_name: frozenset[str] = frozenset()


def _route_pattern(route: str, value: str = "([^/]+)") -> re.Pattern[str]:
    parts = re.split(r"\{\w+\}", route)
    return re.compile(value.join(re.escape(part) for part in parts))


class Sanitizer:
    """Applies steps 1 to 5 of spec 4.6. One object serves one recording.

    The same value gets the same replacement for the life of the object. ``fixture_subnet`` is a
    /24 network that the hosts of ``subnet`` move into; the gateway becomes its first host.
    """

    def __init__(
        self,
        redactor: Redactor,
        *,
        integration: str,
        subnet: str,
        gateway: str,
        fixture_subnet: str,
        layout: Layout = Layout(),
    ) -> None:
        self._redactor = redactor
        self._integration = integration
        self._subnet = ipaddress.IPv4Network(subnet)
        self._target = ipaddress.IPv4Network(fixture_subnet)
        if self._target.prefixlen != 24:
            raise ValueError("the fixture subnet must be a /24 network")
        self._denied = _DENIED | _DENIED_FOR.get(integration, frozenset())
        self._opaque = _OPAQUE_FOR.get(integration, frozenset())
        self._layout = layout
        self._routes = [(route, _route_pattern(route)) for route in layout.routes]
        self._whole_is_map = False  # the answer of the current exchange has names as its keys
        self._macs: set[str] = set()  # pseudonyms in the current exchange
        self._known_macs: set[str] = set()  # real ones, as bare digits
        self._placeholders: dict[tuple[str, str], int] = {}
        self._names: dict[str, str] = {}  # what to replace wherever it stands
        self._whole_names: dict[str, str] = {}  # the same and shorter ones, for a whole value
        self._outside: dict[tuple[str, str], str] = {}
        router = ipaddress.IPv4Address(gateway)
        self._hosts = {
            int(self._subnet.network_address): 0,
            int(self._subnet.broadcast_address): 255,
            int(router): 1,
        }
        first, last = int(self._subnet.network_address) + 1, int(router) & 255
        if first & 255 == 1 and last not in (0, 1, 255):
            self._hosts[first] = last  # it changes places with the gateway

    def exchange(self, exchange: Exchange) -> tuple[Exchange, list[str]]:
        """Return a sanitized copy, and the MAC pseudonyms in it."""
        self._macs = set()
        path = exchange.request.get("path", "")
        what = exchange.request.get("command") or self._route(path) or path
        self._whole_is_map = what in self._layout.maps_by_name
        request = {key: self._part(key, item) for key, item in exchange.request.items()}
        response = {
            key: self._part(key, item, answer=True) for key, item in exchange.response.items()
        }
        return Exchange(exchange.operation, request, response), sorted(self._macs)

    def _part(self, name: str, value: Any, *, answer: bool = False) -> object:
        """Sanitize one part of an exchange. The names of the parts are the file format."""
        if name in ("method", "command"):  # words of the protocol, which a replay looks up
            if not _PROTOCOL_WORD.fullmatch(value):
                raise FixtureError(f"the {name} of an exchange has an unknown form")
            return value
        if name == "path":
            return self._path(value)
        if name in ("headers", "params"):
            return self._mapping(value, name, fields=True)
        if name in ("query", "form"):
            return self._mapping(value, name)
        if answer and self._whole_is_map and name in ("json", "stdout"):
            parsed = (value,) if name == "json" else _json_container(value)
            if parsed and isinstance(parsed[0], Mapping):
                clean = self._mapping(parsed[0], name, by_name=True)
                return clean if name == "json" else _compact(clean)
        return self._value(value, name)

    def text(self, text: str) -> str:
        """Sanitize text that has no name, such as the output of a command."""
        if parsed := _json_container(text):
            return _compact(self._value(parsed[0], ""))
        lines = text.split("\n")
        if len(lines) == 1 or not any(line.lstrip().startswith(("{", "[")) for line in lines):
            return self._unstructured(text)
        whole = self._redacted(text)
        if whole != "\n".join(map(self._redacted, lines)):  # a registered value has several lines
            text = whole
        return "\n".join(
            _compact(self._value(parsed[0], "")) if parsed else self._unstructured(chunk)
            for chunk, parsed in self._chunks(text)
        )

    def _chunks(self, text: str) -> Iterator[tuple[str, tuple[Any] | None]]:
        """Split text into lines of JSON, each with its data, and what stands between them.

        A quoted value can have several lines. It is never split, even if one of them is JSON.
        """
        start = position = 0
        while position <= len(text):
            end = _end(_LINE, text, position)
            if parsed := _json_container(text[position:end]):
                if start < position:
                    yield text[start : position - 1], None
                yield text[position:end], parsed
                start = position = end + 1
                continue
            while match := _ASSIGNMENT.search(text, position, end):
                position = match.end()
                denied, kind = self._meaning(match)
                if denied or kind is not None:
                    _, position = self._assigned(text, position, match["separator"], denied, kind)
                    end = max(end, _end(_LINE, text, position))
            position = end + 1
        if start <= len(text):
            yield text[start:], None

    def _unstructured(self, text: str) -> str:
        text = self._redacted(text)  # step 1, and the names that the redactor knows
        text = _LEASE.sub(self._lease, text)
        text = _LEASE_SERVER.sub(f"duid {REDACTED}", text)
        text = _SECTION.sub(self._section, text)
        for match in _NAMED_MAC.finditer(text):
            self._know_macs(match[1])
        return self._plain(self._assignments(text))

    # Data with names.

    def _value(self, value: object, name: str, parent: str = "") -> object:
        if isinstance(value, Mapping):
            return self._mapping(value, name)
        if isinstance(value, list | tuple):
            return [self._value(item, name, parent) for item in value]
        if value is None or isinstance(value, bool) or value == "":
            return value
        simple = _simple(name)
        if self._is_denied(name) or (isinstance(value, str) and simple in self._opaque):
            return REDACTED
        if kind := self._kind(name, parent):
            return self._named(kind, value)
        if isinstance(value, str):
            if "version" in simple or "firmware" in simple:
                return self._redacted(value)  # 1.2.3.4 is no address here
            if value in self._whole_names and not value.isdigit():  # a number can be a count
                return self._whole_names[value]
            return self.text(value)
        clean = self._redactor.fixture(value)
        return value if clean == value else REDACTED

    def _mapping(
        self, value: Mapping[Any, Any], name: str, *, fields: bool = False, by_name: bool = False
    ) -> dict[str, Any]:
        """Sanitize an object.

        With ``fields`` its keys are certainly names of fields, with ``by_name`` names of devices.
        """
        clean: dict[str, Any] = {}
        by_name = by_name or (not fields and self._is_map_by_name(value, name))
        for key, item in value.items():
            self._know_macs(str(key))
            new = self._name("host", str(key)) if by_name else None
            new = new or self._key(str(key), known=fields or by_name)
            if new in clean:
                raise FixtureError("two names became the same one")
            denied = self._is_denied(str(key))
            # Whatever stands under a denied name goes, whatever its shape.
            if isinstance(item, Mapping | list | tuple) and item and denied:
                clean[new] = REDACTED
            elif by_name and not denied:  # the name of a device says nothing about the data
                clean[new] = self._value(item, "")
            else:
                clean[new] = self._value(item, str(key), name)
        return clean

    def _key(self, key: str, *, known: bool) -> str:
        """Sanitize the name of a field. With ``known`` it is certainly no name of a device."""
        key = self._redacted(key)
        known = (
            known
            or key in self._layout.fields | self._layout.maps_by_name
            or _simple(key) in _KNOWN_FIELDS | self._denied
            or _is_address(key)
        )
        if not known and (key in self._whole_names or self._without_names(key) != key):
            # Nothing here tells a field from a device. A guess would publish the name of a
            # device, or change the format so that no replay works.
            raise FixtureError(
                "a key in the data is also the name of a device; the LAYOUT of the adapter must"
                " say in fields or in maps_by_name what it is"
            )
        return self._shapes(key)

    def _is_map_by_name(self, value: Mapping[Any, Any], name: str) -> bool:
        """Tell whether the keys are names of devices, and not of fields."""
        if name in self._layout.maps_by_name:
            return True
        return _simple(name) in _MAPS_BY_NAME and all(
            isinstance(item, Mapping) for item in value.values()
        )

    def _is_denied(self, name: str) -> bool:
        simple = _simple(name)
        if "ssid" in simple:  # which would match "sid"
            return "password" in simple
        return simple in self._denied or "serialnumber" in simple or is_secret_name(name)

    def _kind(self, name: str, parent: str = "") -> str | None:
        simple = _simple(name)
        if "ssid" in simple:
            return "mac" if "bssid" in simple else "ssid"
        kind = _KINDS.get(simple) or ("mac" if re.search("mac|hwaddr|lladdr", simple) else None)
        return None if kind == "host" and _simple(parent) in _PUBLIC_PARENTS else kind

    def _named(self, kind: str, value: object) -> object:
        """Return the replacement for a value whose name tells what it is."""
        if isinstance(value, str):
            new = self._name(kind, value)
            return self.text(value) if new is None else new
        if self._redactor.fixture(value) != value:
            return REDACTED
        # It stays a number, because a parser expects one.
        return value if kind == "mac" else self._number(kind, str(value))

    def _name(self, kind: str, value: str) -> str | None:
        """Return the replacement for a name, or None if the value is to be treated as text."""
        clean = self._redacted(value)
        if REDACTED in clean:
            return REDACTED
        if kind == "mac":
            self._know_macs(clean)
            return None
        if (
            clean.lower() in _NOT_A_NAME | self._known_macs
            or _PLACEHOLDER.fullmatch(clean)
            or (kind == "section" and _ANONYMOUS_SECTION.fullmatch(clean))
            or (kind != "id" and _is_address(clean))
            or _json_container(clean)
        ):
            return None
        if _EMAIL.fullmatch(clean):
            return _FAKE_EMAIL
        if (decoded := self._decoded(clean)) is not None:
            return b64encode(self._placeholder(kind, decoded).encode()).decode()
        return self._placeholder(kind, clean)

    def _name_in_text(self, kind: str, value: str) -> str:
        """Like ``_name``. What is no name stays, because the text around it is still to do."""
        new = self._name(kind, value)
        return value if new is None else new

    def _decoded(self, value: str) -> str | None:
        """Return the name in a value of a Deco, which encodes names in base64."""
        if self._integration != "deco" or len(value) % 4:
            return None
        try:
            decoded = b64decode(value, validate=True).decode()
        except ValueError:
            return None
        return decoded if decoded.isprintable() else None

    def _placeholder(self, kind: str, value: str) -> str:
        number = self._number(kind, value)
        if kind == "section":  # which allows no other punctuation
            return f"section_{number}"
        new = f"{kind}-{number:02}" if kind == "host" else f"{kind}-{number}"
        if kind in ("host", "ssid", "user", "id"):
            self._whole_names.setdefault(value, new)
            if len(value) >= 3:  # a shorter one is part of too many texts
                self._names.setdefault(value, new)
        return new

    def _number(self, kind: str, value: str) -> int:
        count = sum(known == kind for known, _ in self._placeholders)
        return self._placeholders.setdefault((kind, value), count + 1)

    # Text.

    def _redacted(self, text: str) -> str:
        return _MARKER.sub(REDACTED, str(self._redactor.fixture(text)))

    def _route(self, path: str) -> str | None:
        """Return the declared route of a path."""
        return next((route for route, shape in self._routes if shape.fullmatch(path)), None)

    def _path(self, path: str) -> str:
        """Sanitize a path. Only a declared route tells which of its parts are fixed.

        Registered values are found in the path as it was sent. After any change half of one could
        be left, which nothing recognizes. A part that shares one with the next part goes as a
        whole, but its slash stays, because a replay compares the parts one by one.
        """
        spans = self._redactor.registered_spans(path)
        route = self._route(path)
        shapes = route.split("/") if route is not None else None
        parts = path.split("/")
        gone = self._gone(path, spans, shapes)
        clean: list[str] = []
        start = 0
        # No value in braces has a slash, so the parts of the route are those of the path.
        for index, part in enumerate(parts):
            here = [(first - start, last - start) for first, last in spans]
            if shapes is not None:
                clean.append(self._route_part(shapes[index], part, here, gone=index in gone))
            else:
                self._check_labelled(part, here)
                new = _without_spans(part, _inside(here, 0, len(part)))
                if index in gone:
                    self._learn(partial(self.text, new))
                clean.append(REDACTED if index in gone else new)
            start += len(part) + 1
        path = "/".join(clean)
        if shapes is not None:
            return path
        path = self._without_names(path, [name for name in self._names if "/" in name])
        # The parts go one by one, or a ``;stok=`` would take all that follow.
        return "/".join(self._whole_names.get(part) or self.text(part) for part in path.split("/"))

    def _gone(
        self, path: str, spans: Sequence[tuple[int, int]], shapes: Sequence[str] | None
    ) -> set[int]:
        """Return which parts of a path go as a whole.

        A registered value with a slash takes all of its parts. So does a known name with a slash,
        if it could not be replaced as one: where it meets a part that goes, a registered value or
        another such name, and in the values of a declared route.
        """
        slashes = [match.start() for match in re.finditer("/", path)]
        bounds = [*zip([0, *(at + 1 for at in slashes)], [*slashes, len(path)], strict=True)]

        def shared(first: int, last: int) -> set[int]:
            return {
                index
                for index, (start, end) in enumerate(bounds)
                if first < start <= last or first <= end < last
            }

        gone = {index for span in spans for index in shared(*span)}
        names = [
            (match.start(), match.start() + len(name))
            for name in self._names
            if "/" in name and name in path
            for match in re.finditer(rf"(?<![\w-])(?={re.escape(name)}(?![\w-]))", path)
        ]
        waiting = []
        for first, last in names:
            cut = any(start < last and end > first for start, end in spans) or any(
                start < first < end < last or first < start < last < end for start, end in names
            )
            taken = shared(first, last)
            if cut or (shapes is not None and any("{" in shapes[index] for index in taken)):
                gone |= taken
            else:
                waiting.append(taken)
        while shapes is None and (met := [taken for taken in waiting if taken & gone]):
            gone.update(*met)
            waiting = [taken for taken in waiting if taken not in met]
        return gone

    def _check_labelled(self, text: str, spans: Sequence[tuple[int, int]]) -> None:
        """Refuse a part of a path in which a registered value hides a part of a labelled name."""
        position = 0
        while match := _ASSIGNMENT.search(text, position):
            position = match.end()
            denied, kind = self._meaning(match)
            if denied or kind is not None:
                start = position
                _, position = self._assigned(
                    text, start, match["separator"], denied, kind, learn=False
                )
                if not denied:
                    _check_name(text, start, position, spans)

    def _learn(self, sanitize: Callable[[], object]) -> None:
        """Sanitize something only for the names in it. Its result is not in the file."""
        macs = set(self._macs)
        sanitize()
        self._macs = macs

    def _route_part(
        self, shape: str, part: str, spans: Sequence[tuple[int, int]], *, gone: bool
    ) -> str:
        """Sanitize a part of a path that has this shape in the declared route.

        ``spans`` tell where registered values stand, counted from its start. They can begin before
        it and end after it. With ``gone`` nothing of the part may stay.
        """
        pieces = re.split(r"\{(\w+)\}", shape)  # every second one is a name
        match = _route_pattern(shape).fullmatch(part)
        if match is None:  # impossible, since the whole route matched
            raise FixtureError("a path does not fit its route")
        names = [self._name_in_route(pieces, index) for index in range(1, len(pieces), 2)]
        captures = [match.span(number) for number in range(1, len(names) + 1)]
        # The first value is as long as possible in one match and as short as possible in the
        # other, and so on. If they agree, there is no other way to divide the part.
        shortest = _route_pattern(shape, "([^/]+?)").fullmatch(part)
        ambiguous = shortest is None or shortest.groups() != match.groups()
        if ambiguous and any(self._kind(name) and not self._is_denied(name) for name in names):
            raise FixtureError(
                "a part of a path fits its route in more than one way, so the name in it is not"
                " certain"
            )

        for name, (start, end) in zip(names, captures, strict=True):
            if self._is_denied(name):
                continue
            if self._kind(name):
                _check_name(part, start, end, spans)
            else:
                here = [(first - start, last - start) for first, last in spans]
                self._check_labelled(part[start:end], here)

        def sanitize() -> None:
            for index, name, (start, end) in zip(
                range(1, len(pieces), 2), names, captures, strict=True
            ):
                inside = _inside(spans, start, end)
                value = _without_spans(part[start:end], inside)
                known = None if self._kind(name) or self._is_denied(name) else value
                pieces[index] = self._whole_names.get(known or "") or str(self._value(value, name))

        # Every registered value must be in one value of the route, or its other half would stay.
        contained = all(
            any(start <= first and last <= end for start, end in captures)
            for first, last in spans
            if first < len(part) and last > 0
        )
        if gone or ambiguous or not contained:
            self._learn(sanitize)
            return REDACTED
        if not names:
            return part
        sanitize()
        # No name in braces is trusted to tell every credential.
        return self._assignments(self._redacted("".join(pieces)), only_denied=True)

    def _name_in_route(self, pieces: Sequence[str], index: int) -> str:
        """Return the name of the value in these braces."""
        name = pieces[index]
        if self._kind(name) is None and not self._is_denied(name):
            # The name in the braces says nothing, but one before them can: `;host={value}`.
            found = [*_ASSIGNMENT.finditer(pieces[index - 1])]
            if found and found[-1].end() == len(pieces[index - 1]):
                return found[-1]["name"]
        return name

    def _lease(self, match: re.Match[str]) -> str:
        if not _is_address(match["ip"]):
            return match[0]
        host, client = match["host"], match["id"]
        second = match["mac"] if _OCTETS.fullmatch(match["mac"]) else REDACTED  # an IAID
        if host != "*":
            host = self._name_in_text("host", host)
        if client != "*":
            client = self._name_in_text("id", client)
        return f"{match['expiry']} {second} {match['ip']} {host} {client}"

    def _section(self, match: re.Match[str]) -> str:
        section, line = match["section"], match.string[match.end() :].split("\n", 1)[0]
        known = ("section", section) in self._placeholders
        if not known and (
            line not in ("=host", "=wifi-iface") or _ANONYMOUS_SECTION.fullmatch(section)
        ):
            return match[0]
        return f"{match['package']}.section_{self._number('section', section)}"

    def _assignments(self, text: str, *, only_denied: bool = False) -> str:
        """Replace the value of each name in the text that says what its value is."""
        pieces, position = [], 0
        while match := _ASSIGNMENT.search(text, position):
            pieces.append(text[position : match.end()])
            position = match.end()
            denied, kind = self._meaning(match)
            if denied or (kind is not None and not only_denied):
                value, position = self._assigned(text, position, match["separator"], denied, kind)
                pieces.append(value)
                continue
            word = _QUOTED_WORD.match(text, position)
            if word and "\\" in word[0] and self._hides_a_secret(word[0]):
                pieces.append(f"'{REDACTED}'")
                position = word.end()
        return "".join([*pieces, text[position:]])

    def _meaning(self, assignment: re.Match[str]) -> tuple[bool, str | None]:
        """Tell whether the name is denied, and which kind of value it has."""
        name = re.split(r"[.\]]", assignment["name"])[-1]
        kind = self._kind(name)
        denied = self._is_denied(name) or (kind != "ssid" and is_secret_name(assignment["name"]))
        return denied, kind

    def _assigned(
        self,
        text: str,
        position: int,
        separator: str | None,
        denied: bool,
        kind: str | None,
        *,
        learn: bool = True,
    ) -> tuple[str, int]:
        """Return the new value that begins here, and where the old one ends.

        Without ``learn`` only the end counts, and no name is remembered.
        """

        def replaced(old: str) -> str:
            if not old or old == REDACTED:
                return old
            return REDACTED if denied or not learn else self._name_in_text(kind or "", old)

        words = []
        while word := _QUOTED_WORD.match(text, position):  # a list has a space between its words
            old = _unquoted(word[0])
            new = replaced(old)
            words.append(word[0] if new == old else word[0][0] + new + word[0][0])
            position = word.end()
            if text[position : position + 2] not in (" '", ' "'):
                break
            position += 1
        if text[position : position + 1] in ("'", '"'):  # it never closes
            end = len(text) if denied else _end(_LINE, text, position)
            return " ".join([*words, REDACTED]), end
        if words:
            return " ".join(words), position
        # The name of a network often has spaces.
        shape = _LINE if separator == ":" or kind == "ssid" else _WORD
        end = _end(_UNTIL_NEXT_NAME if denied and separator == "=" else shape, text, position)
        old = text[position:end]
        return replaced(old.rstrip()) + old[len(old.rstrip()) :], end

    def _hides_a_secret(self, word: str) -> bool:
        """Tell whether quoting splits something that would be replaced in plain text."""
        text = _unquoted(word)
        return _ACCOUNT_MARKER in str(self._redactor.fixture(text)) or any(
            name in text and name not in word for name in self._names
        )

    def _plain(self, text: str) -> str:
        """Replace what is recognized by its shape, and every name that was seen before."""
        return self._shapes(self._without_names(_EMAIL.sub(_FAKE_EMAIL, text)))

    def _without_names(self, text: str, names: Sequence[str] | None = None) -> str:
        """Replace these names, or all that were seen before."""
        names = [name for name in (self._names if names is None else names) if name in text]
        if not names:
            return text
        names.sort(key=len, reverse=True)
        pattern = "|".join(re.escape(name) for name in names)
        keys = [match.span() for match in _UCI_KEY.finditer(text)]

        def named(match: re.Match[str]) -> str:
            in_key = any(start <= match.start() < end for start, end in keys)
            is_key = _simple(match[0]) in _KINDS and _FIELD_END.match(text, match.end())
            return match[0] if in_key or is_key else self._names[match[0]]

        return re.sub(rf"(?<![\w-])(?:{pattern})(?![\w-])", named, text)

    def _shapes(self, text: str) -> str:
        """Replace what is recognized by its shape."""
        text = _EMAIL.sub(_FAKE_EMAIL, text)
        text = _IPV6.sub(self._ipv6, text)
        text = _IPV4.sub(self._ipv4, text)
        text = _OCTETS.sub(self._octets, text)
        text = _DOTTED_MAC.sub(self._dotted_mac, text)
        return _BARE_MAC.sub(self._bare_mac, text)

    # Addresses.

    def _know_macs(self, text: str) -> None:
        """Remember the addresses without separators, so that ``_bare_mac`` replaces them."""
        self._known_macs.update(digits.lower() for digits in _DIGITS_OF_MAC.findall(text))

    def _mac(self, digits: str) -> str:
        """Return the bare digits of the pseudonym."""
        digits = digits.lower()
        if len(set(digits)) == 1:  # the null and the broadcast address
            return digits
        self._known_macs.add(digits)
        new = pseudonym(":".join(digits[i : i + 2] for i in range(0, 12, 2)))
        self._macs.add(new)
        return new.replace(":", "")

    def _octets(self, match: re.Match[str]) -> str:
        parts = re.split(f"({_COLON}|-)", match[0])
        octets, separator = [part.zfill(2) for part in parts[::2]], parts[1]
        if len(octets) != 6:  # an identifier that can hold a MAC address, or a fingerprint
            return REDACTED
        digits = self._mac("".join(octets))
        new = separator.join(digits[i : i + 2] for i in range(0, 12, 2))
        return new.upper() if re.search("[A-F]", match[0].replace("%3A", "")) else new

    def _dotted_mac(self, match: re.Match[str]) -> str:
        digits = self._mac(match[0].replace(".", ""))
        # Written with colons, the form in which the scanner knows the pseudonym.
        return ":".join(digits[i : i + 2] for i in range(0, 12, 2))

    def _bare_mac(self, match: re.Match[str]) -> str:
        digits = match[2].lower()
        if not match[1] and digits not in self._known_macs:
            return match[0]  # any number can have this length
        new = self._mac(digits)
        return match[1] + (new.upper() if match[2] != digits else new)

    def _ipv4(self, match: re.Match[str]) -> str:
        try:
            address = ipaddress.IPv4Address(match[0])
        except ValueError:
            return match[0]
        if address in self._subnet:
            return str(self._target.network_address + self._host_part(int(address)))
        if address.is_global:
            return self._documented("203.0.113", str(address))
        if address.is_loopback or address.is_unspecified or not _identifies(address):
            return match[0]
        return self._documented("198.51.100", str(address))  # another private network

    def _host_part(self, address: int) -> int:
        if address not in self._hosts:
            used = set(self._hosts.values())
            # In a subnet larger than /24 two hosts can end in the same number.
            free = [n for n in (address & 255, *range(2, 255)) if n not in used]
            if not free:
                raise FixtureError("the recording has more hosts than the fixture subnet")
            self._hosts[address] = free[0]
        return self._hosts[address]

    def _documented(self, network: str, address: str) -> str:
        if (network, address) not in self._outside:
            number = sum(known == network for known, _ in self._outside) + 1
            if number > 254:
                raise FixtureError("the recording has too many addresses outside the subnet")
            self._outside[network, address] = f"{network}.{number}"
        return self._outside[network, address]

    def _ipv6(self, match: re.Match[str]) -> str:
        try:
            address = ipaddress.IPv6Address(match[0])
        except ValueError:
            return match[0]
        if address.is_loopback or address.is_unspecified or address.is_multicast:
            return match[0]
        # The last part can hold a MAC address, and the first names the line of the owner.
        return f"2001:db8::{self._number('ipv6', str(address)):x}"


def _inside(spans: Sequence[tuple[int, int]], start: int, end: int) -> list[tuple[int, int]]:
    """Return what these spans cover between start and end, counted from start."""
    return [
        (max(first, start) - start, min(last, end) - start)
        for first, last in spans
        if first < end and last > start
    ]


def _check_name(text: str, start: int, end: int, spans: Sequence[tuple[int, int]]) -> None:
    """Refuse a name of which a registered value covers only a part, or more than the name.

    It cannot be learned, because a part of it is a secret, and it could stand elsewhere in the
    recording, where nothing would recognize it. A name that is a registered value is no problem.
    """
    inside = [(first, last) for first, last in spans if first < end and last > start]
    rest = _without_spans(text[start:end], _inside(inside, start, end)).replace(REDACTED, "")
    if inside and (rest.strip(" '\"") or inside[0][0] < start or inside[-1][1] > end):
        raise FixtureError("a registered value and a name overlap in a path")


def _without_spans(text: str, spans: Sequence[tuple[int, int]]) -> str:
    """Return the text with a replacement for each span in it."""
    pieces, position = [], 0
    for first, last in spans:
        pieces += [text[position:first], REDACTED]
        position = last
    return "".join([*pieces, text[position:]])


def _end(shape: re.Pattern[str], text: str, position: int) -> int:
    match = shape.match(text, position)
    return match.end() if match else position


def _unquoted(word: str) -> str:
    """Return what a quoted word stands for."""

    def part(match: re.Match[str]) -> str:
        if match[1] is not None:
            return match[1]
        return match[3] if match[2] is None else re.sub(r"\\(.)", r"\1", match[2], flags=re.DOTALL)

    return _WORD_PART.sub(part, word)


def _identifies(address: ipaddress.IPv4Address) -> bool:
    """Tell whether the address can belong to a device, unlike a netmask or an example."""
    documentation = ("192.0.2.0/24", "198.51.100.0/24", "203.0.113.0/24")
    return not (
        address.is_multicast
        or address.is_reserved
        or int(address) >> 24 == 0
        or any(address in ipaddress.IPv4Network(network) for network in documentation)
    )


def _is_address(text: str) -> bool:
    try:
        ipaddress.ip_address(text)
    except ValueError:
        return _OCTETS.fullmatch(text) is not None
    return True


def _json_container(text: str) -> tuple[Any] | None:
    """Parse a JSON object or list. Anything else gives None."""
    if not text.lstrip().startswith(("{", "[")):
        return None
    try:
        return (json.loads(text),)
    except (ValueError, RecursionError):
        return None


def _compact(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


# Recording.

_NAME = re.compile("[a-z0-9]+(?:[_-][a-z0-9]+)*")
_PROTOCOL_WORD = re.compile("[A-Z]+|[a-z0-9]+(?:[_-][a-z0-9]+)*")


@dataclass
class FixtureRecorder:
    """Collects the exchanges of one scenario and saves them once, at the end."""

    root: Path  # the folder `fixtures`
    integration: str
    scenario: str
    sanitizer: Sanitizer
    redactor: Redactor
    scan: Scan
    adapter_version: str
    firmware: str | None = None
    clock: Clock = SYSTEM_CLOCK
    exchanges: list[tuple[int, Exchange]] = field(default_factory=list)

    def __post_init__(self) -> None:
        if not (_NAME.fullmatch(self.integration) and _NAME.fullmatch(self.scenario)):
            raise FixtureError("a name of a fixture has only a-z, 0-9, - and _")

    @property
    def folder(self) -> Path:
        return self.root / self.integration / self.scenario

    def add(self, exchange: Exchange) -> None:
        self.exchanges.append((self.clock.now_ms(), exchange))

    def save(self) -> list[Path]:
        """Sanitize and scan every exchange, and only then write the files."""
        if not self.exchanges:
            raise FixtureError("nothing was recorded")
        if self.folder.exists():
            raise FixtureError(f"{self.folder} exists already; remove it to record it again")
        for _, exchange in self.exchanges:  # learn every name, so that the next pass finds it
            self.sanitizer.exchange(exchange)
        files: dict[Path, bytes] = {}
        for number, (at, exchange) in enumerate(self.exchanges, 1):
            text, operation = self._render(at, exchange)
            path = self.folder / f"{number:03}-{operation}.json"
            self._check(path, text)
            files[path] = text.encode()
        self.folder.mkdir(parents=True)
        for path, data in files.items():
            path.write_bytes(data)
        return list(files)

    def _render(self, at: int, exchange: Exchange) -> tuple[str, str]:
        clean, macs = self.sanitizer.exchange(exchange)
        operation = clean.operation
        if not operation:  # an HTTP exchange is named after its sanitized path
            last = re.sub("[^a-z0-9]+", "-", clean.request["path"].lower().rpartition("/")[2])
            operation = f"{clean.request['method'].lower()}-{last}".strip("-")
        if not _NAME.fullmatch(operation):
            raise FixtureError("the name of an operation has only a-z, 0-9, - and _")
        meta: dict[str, Any] = {
            "integration": self.integration,
            "operation": operation,
            "recorded_at": to_rfc3339(at),
            "adapter_version": self.adapter_version,
            "firmware": self.firmware,
        }
        if macs:
            meta["macs"] = macs
        data = {"meta": meta, "request": clean.request, "response": clean.response}
        return json.dumps(data, ensure_ascii=False, indent=2) + "\n", operation

    def _check(self, path: Path, text: str) -> None:
        """Step 6. The finding is not shown, because the file does not exist."""
        findings = self.scan(str(path), text)
        if findings:
            rules = sorted({str(getattr(finding, "rule", "unknown")) for finding in findings})
            raise FixtureError(f"nothing was saved: {path.name} has {', '.join(rules)}")
        if _ACCOUNT_MARKER in str(self.redactor.fixture(text)):
            raise FixtureError(f"nothing was saved: {path.name} has a registered secret")


# These describe the transfer, which a replay does not repeat.
_TRANSFER_HEADERS = frozenset({
    "accept-encoding", "connection", "content-encoding", "content-length", "date", "host",
    "keep-alive", "transfer-encoding", "user-agent",
})  # fmt: skip


def _headers(headers: httpx.Headers) -> dict[str, str]:
    return {name: value for name, value in headers.items() if name not in _TRANSFER_HEADERS}


def _body(content: bytes, content_type: str) -> dict[str, Any]:
    """Return a body in the form in which it can be sanitized."""
    if not content:
        return {}
    try:
        text = content.decode()
    except UnicodeDecodeError:
        raise FixtureError("a body is not text, so it cannot be sanitized") from None
    if parsed := _json_container(text):
        return {"json": parsed[0]}
    if "form-urlencoded" in content_type:
        pairs = parse_qsl(text, keep_blank_values=True)
        if pairs and len(dict(pairs)) == len(pairs):
            return {"form": dict(pairs)}
        raise FixtureError("a form has a repeated or unreadable field")
    return {"text": text}


def _request(request: httpx.Request, content: bytes) -> dict[str, Any]:
    pairs = parse_qsl(request.url.query.decode(), keep_blank_values=True)
    query: dict[str, list[str]] = {}
    for name, value in pairs:
        query.setdefault(name, []).append(value)
    data: dict[str, Any] = {"method": request.method, "path": request.url.path}
    if query:
        data["query"] = query
    data["headers"] = _headers(request.headers)
    return data | _body(content, request.headers.get("content-type", ""))


class RecordingTransport(httpx.AsyncBaseTransport):
    """Passes requests on and gives each exchange to the recorder."""

    def __init__(self, inner: httpx.AsyncBaseTransport, recorder: FixtureRecorder) -> None:
        self._inner = inner
        self._recorder = recorder

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        sent = _request(request, await request.aread())
        response = await self._inner.handle_async_request(request)
        try:
            content = await response.aread()  # without its content encoding
        finally:
            await response.aclose()
        headers = _headers(response.headers)
        received = {"status": response.status_code, "headers": headers}
        received |= _body(content, response.headers.get("content-type", ""))
        self._recorder.add(Exchange("", sent, received))
        kept = [pair for pair in response.headers.multi_items() if pair[0] in headers]
        return httpx.Response(response.status_code, headers=kept, content=content)

    async def aclose(self) -> None:
        await self._inner.aclose()


def recording_ssh(run: SshExec, recorder: FixtureRecorder) -> SshExec:
    """Return an exec function that gives each exchange to the recorder."""

    async def recorded(command: str, params: Mapping[str, str]) -> SshResult:
        result = await run(command, params)
        response = {
            "exit_status": result.exit_status,
            "stdout": result.stdout,
            "stderr": result.stderr,
        }
        recorder.add(Exchange(command, {"command": command, "params": dict(params)}, response))
        return result

    return recorded


@dataclass(frozen=True)
class Recording:
    """A scenario that an adapter module offers in ``RECORDINGS``, by its name.

    ``kind`` is ``write`` if anything in ``run`` changes a device or a service. Shadow mode refuses
    such a scenario before anything is contacted.
    """

    run: Callable[[Any], Awaitable[object]]  # gets the adapter
    kind: Literal["read", "write"]


# Replay.


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_exchange(request: Any, response: Any) -> bool:
    """Tell whether a replay can use the exchange. The format is in ``fixtures/README.md``."""
    if not isinstance(request, dict) or not isinstance(response, dict):
        return False
    if "command" in request:
        return (
            request.keys() == {"command", "params"}
            and isinstance(request["command"], str)
            and isinstance(request["params"], dict)
            and response.keys() == {"exit_status", "stdout", "stderr"}
            and _is_int(response["exit_status"])
            and isinstance(response["stdout"], str)
            and isinstance(response["stderr"], str)
        )
    return (
        isinstance(request.get("method"), str)
        and isinstance(request.get("path"), str)
        and isinstance(request.get("query", {}), dict)
        and _is_int(response.get("status"))
        and all(
            isinstance(part.get("headers"), dict)
            and len(part.keys() & {"json", "form", "text"}) <= 1
            and isinstance(part.get("form", {}), dict)
            and isinstance(part.get("text", ""), str)
            for part in (request, response)
        )
    )


def load_scenario(folder: Path) -> list[Exchange]:
    """Read the files of a scenario in their order."""
    exchanges = []
    for path in sorted(folder.glob("[0-9][0-9][0-9]-*.json")):
        try:
            data = json.loads(path.read_text())
            exchange = Exchange(data["meta"]["operation"], data["request"], data["response"])
            usable = isinstance(exchange.operation, str)
        except (ValueError, KeyError, TypeError):
            usable = False
        if not usable or not _is_exchange(exchange.request, exchange.response):
            raise FixtureError(f"{path} is not a fixture file")
        exchanges.append(exchange)
    if not exchanges:
        raise FixtureError(f"{folder} has no fixture files")
    return exchanges


class _Script:
    """Answers in the recorded order. The last match repeats, as polls do."""

    def __init__(self, exchanges: Sequence[Exchange]) -> None:
        self._exchanges = exchanges
        self._used: set[int] = set()

    def answer(self, what: str, matches: Callable[[dict[str, Any]], bool]) -> dict[str, Any]:
        found = [i for i, item in enumerate(self._exchanges) if matches(item.request)]
        if not found:
            raise FixtureError(f"the scenario has no answer to {what}")
        index = next((i for i in found if i not in self._used), found[-1])
        self._used.add(index)
        return self._exchanges[index].response


def _same(recorded: object, sent: object) -> bool:
    """Compare with what a test sends. A redacted value matches any other."""
    if recorded == REDACTED:
        return True
    if isinstance(recorded, dict) and isinstance(sent, dict):
        return recorded.keys() == sent.keys() and all(_same(recorded[k], sent[k]) for k in recorded)
    if isinstance(recorded, list) and isinstance(sent, list):
        return len(recorded) == len(sent) and all(map(_same, recorded, sent))
    return recorded == sent


def _same_path(recorded: str, sent: str) -> bool:
    pattern = "[^/]*".join(re.escape(part) for part in recorded.split(REDACTED))
    return re.fullmatch(pattern, sent) is not None


class ReplayTransport(httpx.AsyncBaseTransport):
    """Answers HTTP requests from a scenario. Headers are not compared."""

    def __init__(self, exchanges: Sequence[Exchange]) -> None:
        self._script = _Script([item for item in exchanges if "method" in item.request])

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        sent = _request(request, await request.aread())
        parts = ("query", "json", "form", "text")

        def matches(recorded: dict[str, Any]) -> bool:
            return (
                recorded["method"] == sent["method"]
                and _same_path(recorded["path"], sent["path"])
                and all(_same(recorded.get(part), sent.get(part)) for part in parts)
            )

        answer = self._script.answer(f"{request.method} {request.url.path}", matches)
        if "json" in answer:
            content = _compact(answer["json"])
        elif "form" in answer:
            content = urlencode(answer["form"])
        else:
            content = answer.get("text", "")
        return httpx.Response(answer["status"], headers=answer["headers"], content=content)


def replay_ssh(exchanges: Sequence[Exchange]) -> SshExec:
    """Return an exec function that answers from a scenario."""
    script = _Script([item for item in exchanges if "command" in item.request])

    async def run(command: str, params: Mapping[str, str]) -> SshResult:
        def matches(recorded: dict[str, Any]) -> bool:
            return recorded["command"] == command and _same(recorded["params"], dict(params))

        return SshResult(**script.answer(command, matches))

    return run
