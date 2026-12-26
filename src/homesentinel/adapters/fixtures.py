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
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl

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
# A name in text, and its value: `a='b' 'c'`, `a=b`, `"a": "b"` or `a: b c`.
_ASSIGNMENT = re.compile(
    r"""(?<![\w.@\[\]-])(?P<name>[A-Za-z][\w.@\[\]-]*+)["']?[ \t]*+(?P<separator>[=:])[ \t]*+"""
)
_QUOTED_VALUES = re.compile(r"""'[^'\n]*'(?: '[^'\n]*')*|"[^"\n]*\"""")
_WORD = re.compile(r"""[^\s,;&"']*""")
_LINE = re.compile(r"[^\n]*")
_QUOTED = re.compile(r"""(['"])([^'"\n]*)\1""")


def _simple(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", name.lower())


def pseudonym(mac: str) -> str:
    """Return the pseudonym of a normalized MAC address. It keeps the vendor part."""
    digest = hashlib.sha256(f"hs-fixture:{mac}".encode()).digest()
    return mac[:9] + digest[:3].hex(":")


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
    ) -> None:
        self._redactor = redactor
        self._integration = integration
        self._subnet = ipaddress.IPv4Network(subnet)
        self._target = ipaddress.IPv4Network(fixture_subnet)
        if self._target.prefixlen != 24:
            raise ValueError("the fixture subnet must be a /24 network")
        self._denied = _DENIED | _DENIED_FOR.get(integration, frozenset())
        self._opaque = _OPAQUE_FOR.get(integration, frozenset())
        self._macs: set[str] = set()  # pseudonyms in the current exchange
        self._known_macs: set[str] = set()  # real ones, as bare digits
        self._placeholders: dict[tuple[str, str], int] = {}
        self._names: dict[str, str] = {}  # what to replace wherever it stands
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
        request = self._mapping({**exchange.request, "path": ""}, "")
        if "path" in exchange.request:
            request["path"] = self._path(exchange.request["path"])
        else:
            del request["path"]
        response = self._mapping(exchange.response, "")
        return Exchange(exchange.operation, request, response), sorted(self._macs)

    def text(self, text: str) -> str:
        """Sanitize text that has no name, such as the output of a command."""
        if parsed := _json_container(text):
            return _compact(self._value(parsed[0], ""))
        if "\n" in text and any(line.startswith(("{", "[")) for line in text.split("\n")):
            return "\n".join(self.text(line) for line in text.split("\n"))
        text = self._redacted(text)  # step 1, and the names that the redactor knows
        text = _LEASE.sub(self._lease, text)
        text = _LEASE_SERVER.sub(f"duid {REDACTED}", text)
        text = _SECTION.sub(self._section, text)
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
            return self.text(value)
        clean = self._redactor.fixture(value)
        return value if clean == value else REDACTED

    def _mapping(self, value: Mapping[Any, Any], name: str) -> dict[str, Any]:
        clean: dict[str, Any] = {}
        for key, item in value.items():
            new = self._plain(self._redacted(str(key)))
            if new in clean:
                raise FixtureError("two names became the same one")
            # Whatever stands under a denied name goes, whatever its shape.
            if isinstance(item, Mapping | list | tuple) and item and self._is_denied(str(key)):
                clean[new] = REDACTED
            else:
                clean[new] = self._value(item, str(key), name)
        return clean

    def _is_denied(self, name: str) -> bool:
        simple = _simple(name)
        if "ssid" in simple:  # which would match "sid"
            return "password" in simple
        return simple in self._denied or "serialnumber" in simple or is_secret_name(name)

    def _kind(self, name: str, parent: str = "") -> str | None:
        simple = _simple(name)
        if "ssid" in simple:
            return None if "bssid" in simple else "ssid"
        kind = _KINDS.get(simple) or ("mac" if "mac" in simple else None)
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
            if not re.fullmatch("[0-9A-Fa-f]{12}", clean):
                return None
            digits = self._mac(clean)
            return digits.upper() if clean != clean.lower() else digits
        if (
            clean.lower() in _NOT_A_NAME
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
        if len(value) >= 3 and kind in ("host", "ssid", "user", "id"):
            self._names.setdefault(value, new)
        return new

    def _number(self, kind: str, value: str) -> int:
        count = sum(known == kind for known, _ in self._placeholders)
        return self._placeholders.setdefault((kind, value), count + 1)

    # Text.

    def _redacted(self, text: str) -> str:
        return _MARKER.sub(REDACTED, str(self._redactor.fixture(text)))

    def _path(self, path: str) -> str:
        """Sanitize a path. Its parts go one by one, or a ``;stok=`` would take all that follow."""
        whole = str(self._redactor.fixture(path))
        if _ACCOUNT_MARKER in whole:
            return self._plain(_MARKER.sub(REDACTED, whole))
        return "/".join(self.text(part) for part in path.split("/"))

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

    def _assignments(self, text: str) -> str:
        """Replace the value of each name in the text that says what its value is."""
        pieces, position = [], 0
        while match := _ASSIGNMENT.search(text, position):
            pieces.append(text[position : match.end()])
            position = match.end()
            name = re.split(r"[.\]]", match["name"])[-1]
            denied, kind = self._is_denied(name), self._kind(name)
            if not denied and kind is None:
                continue

            def replaced(old: str, denied: bool = denied, kind: str = kind or "") -> str:
                if not old or old == REDACTED:
                    return old
                return REDACTED if denied else self._name_in_text(kind, old)

            if quoted := _QUOTED_VALUES.match(text, position):
                position = quoted.end()
                pieces.append(
                    _QUOTED.sub(lambda part: part[1] + replaced(part[2]) + part[1], quoted[0])
                )
                continue
            # The name of a network often has spaces.
            shape = _LINE if match["separator"] == ":" or kind == "ssid" else _WORD
            if found := shape.match(text, position):
                position = found.end()
                pieces.append(replaced(found[0].rstrip()))
        return "".join([*pieces, text[position:]])

    def _plain(self, text: str) -> str:
        """Replace what is recognized by its shape, and every name that was seen before."""
        text = _EMAIL.sub(_FAKE_EMAIL, text)
        if names := [name for name in self._names if name in text]:
            names.sort(key=len, reverse=True)
            pattern = "|".join(re.escape(name) for name in names)
            text = re.sub(
                rf"(?<![\w-])(?:{pattern})(?![\w-])", lambda match: self._names[match[0]], text
            )
        text = _IPV6.sub(self._ipv6, text)
        text = _IPV4.sub(self._ipv4, text)
        text = _OCTETS.sub(self._octets, text)
        text = _DOTTED_MAC.sub(self._dotted_mac, text)
        return _BARE_MAC.sub(self._bare_mac, text)

    # Addresses.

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
        findings = self.scan(path.name, text)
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


# Replay.


def load_scenario(folder: Path) -> list[Exchange]:
    """Read the files of a scenario in their order."""
    exchanges = []
    for path in sorted(folder.glob("[0-9][0-9][0-9]-*.json")):
        try:
            data = json.loads(path.read_text())
            exchange = Exchange(data["meta"]["operation"], data["request"], data["response"])
        except (ValueError, KeyError, TypeError):
            raise FixtureError(f"{path} is not a fixture file") from None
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
        content = _compact(answer["json"]) if "json" in answer else answer.get("text", "")
        return httpx.Response(answer["status"], headers=answer["headers"], content=content)


def replay_ssh(exchanges: Sequence[Exchange]) -> SshExec:
    """Return an exec function that answers from a scenario."""
    script = _Script([item for item in exchanges if "command" in item.request])

    async def run(command: str, params: Mapping[str, str]) -> SshResult:
        def matches(recorded: dict[str, Any]) -> bool:
            return recorded["command"] == command and _same(recorded["params"], dict(params))

        return SshResult(**script.answer(command, matches))

    return run
