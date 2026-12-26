"""Find secrets and private network data in files (NFR-2.63, spec 4.6 step 6).

    python tools/scan_secrets.py PATH...    files, folders, or the root of a git repository
    python tools/scan_secrets.py --staged   what the next commit would add (the pre-commit hook)

For the root of a repository it reads what git tracks or would add, and for any other folder every
file. Exit code 0 means nothing was found, 1 that something was, 2 that the scan did not work. A
finding shows the file, the line and the rule, never the value. It uses only the standard library,
so that the hook needs no installed package.
"""

import argparse
import ipaddress
import json
import os
import re
import subprocess
import sys
from base64 import b64encode
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

_SKIPPED_FOLDERS = {".git", ".venv", "node_modules", "__pycache__"}
_GITLINK = "160000"


@dataclass(frozen=True)
class Finding:
    file: str
    line: int
    rule: str

    def __str__(self) -> str:
        return f"{self.file}:{self.line}: {self.rule}"


class ScanError(Exception):
    """The scan could not be done, so nothing is known about the files."""


# Shapes. No pattern may match its own source text here.

_CANARY = "HSCANARY-"
_UUID = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"

_SHAPES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("private-key", re.compile(r"-{4,5} ?BEGIN [A-Z0-9 ]{0,40}PRIVATE[ ]KEY")),
    ("homesentinel-token", re.compile(r"\bhs_(?:cli|mcp)_[A-Za-z0-9_-]{43}(?![A-Za-z0-9_-])")),
    ("github-token", re.compile(r"\b(?:gh[oprsu]_[A-Za-z0-9]{36,}|github_pat_[A-Za-z0-9_]{40,})")),
    ("aws-key", re.compile(r"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b")),
    ("google-key", re.compile(r"\bAIza[A-Za-z0-9_-]{35}")),
    ("slack-token", re.compile(r"\bxox[abeoprs]-[A-Za-z0-9-]{10,}")),
    ("tailscale-key", re.compile(r"\btskey-[a-z]+-[A-Za-z0-9-]{10,}")),
    ("api-key", re.compile(r"\bsk[-_](?:[a-z0-9]+[-_]){0,3}[A-Za-z0-9_-]{20,}")),
    ("json-web-token", re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[\w-]*")),
    ("fernet-token", re.compile(r"\bgAAAAA[A-Za-z0-9_-]{60,}")),
    ("bearer-token", re.compile(r"\b[Bb]earer +(?=[A-Za-z._~+/-]*[0-9])[A-Za-z0-9._~+/-]{24,}")),
    (
        "session-token",
        re.compile(
            r"(?:stok|sysauth\w*|csrf\w*|session_?id)[\"']?\s{0,3}[=:]\s{0,3}[\"']?[0-9a-fA-F]{16,}"
        ),
    ),
    ("canary", re.compile(_CANARY + _UUID, re.IGNORECASE)),
    ("canary", re.compile(_CANARY.encode().hex() + "[0-9a-f]{72}", re.IGNORECASE)),
    ("canary", re.compile(b64encode(_CANARY.encode()).decode() + "[A-Za-z0-9+/_-]{48}")),
)

# Addresses.

_IPV4 = re.compile(r"(?<![\w.])((?:[0-9]{1,3}\.){3}[0-9]{1,3})(/[0-9]{1,2})?(?!\w|\.[0-9])")
_IPV6 = re.compile(r"(?<![0-9A-Za-z])[0-9A-Fa-f:]*:[0-9A-Fa-f:]*(?![0-9A-Za-z])")
_PRIVATE_V4 = tuple(
    ipaddress.IPv4Network(text)
    for text in (
        "10.0.0.0/8",
        "172.16.0.0/12",
        "192.168.0.0/16",
        "100.64.0.0/10",
        "169.254.0.0/16",
    )
)
_PRIVATE_V6 = (ipaddress.IPv6Network("fc00::/7"), ipaddress.IPv6Network("fe80::/10"))
_GENERIC_V6 = frozenset({"fc00::/7", "fd00::/8", "fe80::/10", "fe80::/64"})
_PREFIX_LENGTH = re.compile("/[0-9]{1,3}(?![0-9])")
_FIXTURE_NETWORK = ipaddress.IPv4Network("10.77.0.0/24")

# MAC addresses. macOS drops the leading zero of an octet, but only between colons.
_OCTET = "[0-9A-Fa-f]{2}"
_MAC = re.compile(
    rf"(?<![0-9A-Za-z])(?:{_OCTET}(?:-{_OCTET}){{5}}(?!-?[0-9A-Za-z])"
    rf"|{_OCTET}(?:%3[Aa]{_OCTET}){{5}}(?![0-9A-Za-z])"
    r"|[0-9A-Fa-f]{1,2}(?::[0-9A-Fa-f]{1,2}){5,}(?![0-9A-Za-z])"
    r"|[0-9A-Fa-f]{4}\.[0-9A-Fa-f]{4}\.[0-9A-Fa-f]{4}(?![0-9A-Za-z.]))"
)
# Twelve digits alone can be any number, but not after the name of such a field.
_BARE_MAC = re.compile(r"(?<![0-9A-Za-z])[0-9A-Fa-f]{12}(?![0-9A-Za-z])")
_MAC_NAME = re.compile("(?<!h)mac|bssid|hwaddr|lladdr", re.IGNORECASE)
_NAMED_MAC = re.compile(
    r"""(?:(?<!h)mac|bssid|hwaddr|lladdr)[\w-]{0,30}["']?\s{0,3}[:= ]\s{0,3}[\["']{0,4}"""
    r"""((?:[0-9a-f]{12}[\s"',]{1,4})*[0-9a-f]{12})(?![0-9a-z])""",
    re.IGNORECASE,
)
_ESCAPE = re.compile(r"""\\+(?:u([0-9a-fA-F]{4})|x([0-9a-fA-F]{2})|([abfnrtv/"']))""")
_FINGERPRINT_OCTETS = 16  # the shortest; a DUID that ends with a MAC address has 14
_INVENTED_MACS = frozenset({"aabbccddeeff", "112233445566", "020000aabbcc"})
# 02:00:00:00:00:xx, and the documentation range of RFC 7042.
_INVENTED_PREFIXES = ("0200000000", "00005e0053")


def _bare(mac: str) -> str:
    """Return the hex digits of a MAC address in any notation."""
    parts = re.split("[:-]|%3[Aa]", mac)
    return "".join(part.zfill(2) for part in parts).replace(".", "").lower()


def _is_invented(bare: str) -> bool:
    return (
        bare in _INVENTED_MACS or bare.startswith(_INVENTED_PREFIXES) or len(set(bare)) == 1
    )  # the last one covers the null and the broadcast address


_META_TEXTS = ("integration", "operation", "recorded_at", "adapter_version")
_BODIES = {"json", "form", "text"}


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _has_texts(value: Any) -> bool:
    return isinstance(value, dict) and all(isinstance(item, str) for item in value.values())


def _is_query(value: Any) -> bool:
    """Tell whether each name has a list of texts, or the text that replaces a secret."""
    return isinstance(value, dict) and all(
        item == "REDACTED"
        or (isinstance(item, list) and item and all(isinstance(part, str) for part in item))
        for item in value.values()
    )


def _is_http_part(part: dict[str, Any], needed: set[str], optional: set[str]) -> bool:
    """Check the keys, the headers and the body, which has at most one form."""
    return (
        needed <= part.keys() <= needed | optional | _BODIES
        and _has_texts(part["headers"])
        and len(part.keys() & _BODIES) <= 1
        and _has_texts(part.get("form", {}))
        and isinstance(part.get("text", ""), str)
    )


def _is_exchange(data: Any) -> bool:
    """Tell whether this is a recorded exchange in the format of ``fixtures/README.md``.

    It accepts nothing that ``load_scenario`` refuses. This file runs without the package, so the
    rules stand here once more.
    """
    if not isinstance(data, dict) or data.keys() != {"meta", "request", "response"}:
        return False
    meta, request, response = data["meta"], data["request"], data["response"]
    if not all(isinstance(part, dict) for part in (meta, request, response)):
        return False
    if (
        not meta.keys() <= {*_META_TEXTS, "firmware", "macs", "synthesized"}
        or not all(isinstance(meta.get(name), str) and meta[name] for name in _META_TEXTS)
        or not isinstance(meta.get("firmware"), str | None)
        or meta.get("synthesized", False) is not False
    ):
        return False
    if "command" in request:
        return (
            request.keys() == {"command", "params"}
            and isinstance(request["command"], str)
            and _has_texts(request["params"])
            and response.keys() == {"exit_status", "stdout", "stderr"}
            and _is_int(response["exit_status"])
            and isinstance(response["stdout"], str)
            and isinstance(response["stderr"], str)
        )
    return (
        _is_http_part(request, {"method", "path", "headers"}, {"query"})
        and isinstance(request["method"], str)
        and isinstance(request["path"], str)
        and _is_query(request.get("query", {}))
        and _is_http_part(response, {"status", "headers"}, set())
        and _is_int(response["status"])
    )


def exchange_macs(text: str) -> frozenset[str]:
    """Return the pseudonyms that a recorded exchange lists in ``meta.macs``.

    A pseudonym keeps the vendor part, so nothing in it shows that it is one. The recorder lists
    those that it made, and an address that it missed is not on the list. Any flaw in the file
    makes the list void.
    """
    try:
        data = json.loads(text)
    except (ValueError, RecursionError):
        return frozenset()
    macs = data["meta"].get("macs") if _is_exchange(data) else None
    if not isinstance(macs, list) or not all(
        isinstance(mac, str) and re.fullmatch("[0-9a-f]{2}(?::[0-9a-f]{2}){5}", mac) for mac in macs
    ):
        return frozenset()
    return frozenset(_bare(mac) for mac in macs)


_FIXTURE_FILE = re.compile("[0-9]{3}-[a-z0-9_-]+[.]json")


def _is_fixture_file(path: Path) -> bool:
    """Tell whether this is `fixtures/<integration>/<scenario>/NNN-<operation>.json`.

    In a repository `fixtures` must be at its root.
    """
    path = Path(os.path.abspath(path))
    if not _FIXTURE_FILE.fullmatch(path.name) or len(path.parts) < 5:
        return False
    tree = path.parents[2]
    root = next((folder for folder in path.parents if (folder / ".git").exists()), tree.parent)
    return tree.name == "fixtures" and tree.parent == root


def _named_macs(text: str) -> frozenset[str]:
    """Return the addresses without separators that JSON has under the name of a MAC field."""
    found: set[str] = set()

    def walk(value: Any, name: str) -> None:
        if isinstance(value, dict):
            if _MAC_NAME.search(name):
                found.update(key.lower() for key in value if _BARE_MAC.fullmatch(key))
            for key, item in value.items():
                walk(item, key)
        elif isinstance(value, list):
            for item in value:
                walk(item, name)
        elif isinstance(value, str) and _MAC_NAME.search(name) and _BARE_MAC.fullmatch(value):
            found.add(value.lower())

    try:
        walk(json.loads(text), "")
    except (ValueError, RecursionError):
        return frozenset()
    return frozenset(found)


def _unescaped(line: str) -> str:
    """Undo the escapes of JSON and of source code, however often they were applied.

    Otherwise the "n" of an escaped line end would belong to the word that follows it.
    """

    def plain(match: re.Match[str]) -> str:
        code = match[1] or match[2]
        if code:
            return chr(int(code, 16))
        return match[3] if match[3] in "/\"'" else " "

    for _ in range(3):
        new = _ESCAPE.sub(plain, line)
        if new == line:
            break
        line = new
    return line


def _private_addresses(line: str) -> Iterator[None]:
    for match in _IPV4.finditer(line):
        try:
            address = ipaddress.IPv4Address(match[1])
        except ValueError:
            continue
        # The name of a whole private range, such as the first one above, tells nothing.
        if match[2] and any(match[0] == str(network) for network in _PRIVATE_V4):
            continue
        if address not in _FIXTURE_NETWORK and any(address in net for net in _PRIVATE_V4):
            yield None
    for match in _IPV6.finditer(line):
        try:
            address6 = ipaddress.IPv6Address(match[0])
        except ValueError:
            continue
        suffix = _PREFIX_LENGTH.match(line, match.end())
        # As above, but a prefix of one site names that site.
        if suffix and match[0].lower() + suffix[0] in _GENERIC_V6:
            continue
        if any(address6 in net for net in _PRIVATE_V6):
            yield None


def _real_macs(line: str, allowed: frozenset[str]) -> Iterator[None]:
    for match in _MAC.finditer(line):
        if match[0].count(":") >= _FINGERPRINT_OCTETS - 1:
            continue
        start = match.start()
        while start and line[start - 1] in "0123456789abcdefABCDEF:":
            start -= 1
        try:
            ipaddress.IPv6Address(line[start : match.end()])
            continue  # judged as an address
        except ValueError:
            pass
        bare = _bare(match[0])
        if bare not in allowed and not _is_invented(bare):
            yield None


def scan_text(name: str, text: str, macs: frozenset[str] = frozenset()) -> list[Finding]:
    """Return what is wrong with this text, at most once for each line and rule.

    ``macs`` are pseudonyms, as bare digits, which are no finding.
    """
    named = _named_macs(text) if name.endswith(".json") else frozenset()
    found: dict[Finding, None] = {}
    for number, raw in enumerate(text.split("\n"), 1):
        for line in dict.fromkeys((raw, _unescaped(raw))):
            for rule, shape in _SHAPES:
                if shape.search(line):
                    found[Finding(name, number, rule)] = None
            for _ in _private_addresses(line):
                found[Finding(name, number, "private-address")] = None
            for _ in _real_macs(line, macs):
                found[Finding(name, number, "mac-address")] = None
            bare = {
                mac for match in _NAMED_MAC.finditer(line) for mac in _BARE_MAC.findall(match[1])
            }
            bare |= {mac for mac in _BARE_MAC.findall(line) if mac.lower() in named}
            if any(mac.lower() not in macs and not _is_invented(mac.lower()) for mac in bare):
                found[Finding(name, number, "mac-address")] = None
    return list(found)


def scan_recording(name: str, text: str) -> list[Finding]:
    """Scan an exchange that the recorder is about to write, so its pseudonyms are trusted."""
    return scan_text(name, text, exchange_macs(text))


def scan_bytes(name: str, data: bytes, *, fixture: bool = False) -> list[Finding]:
    """Scan a file. ``fixture`` tells that it is in the place of a recorded exchange."""
    encoding = "utf-16" if data.startswith((b"\xff\xfe", b"\xfe\xff")) else "utf-8"
    text = data.decode(encoding, errors="replace")
    return scan_recording(name, text) if fixture else scan_text(name, text)


# What to scan.


def _git(folder: Path, *arguments: str) -> bytes:
    try:
        done = subprocess.run(  # noqa: S603
            ["git", "-C", str(folder), *arguments],  # noqa: S607
            capture_output=True,
            check=True,
        )
    except (OSError, subprocess.CalledProcessError) as error:
        raise ScanError(f"git {arguments[0]} failed in {folder}") from error
    return done.stdout


def _read(path: Path) -> bytes:
    """Read a file. Of a link only its target counts, because git stores nothing else."""
    try:
        return os.fsencode(os.readlink(path)) if path.is_symlink() else path.read_bytes()
    except OSError as error:
        raise ScanError(f"cannot read {path}: {error.strerror}") from error


def _repository_files(root: Path) -> Iterator[Path]:
    listed = _git(root, "ls-files", "-z", "--cached", "--others", "--exclude-standard")
    for name in sorted(set(listed.split(b"\0")) - {b""}):
        path = root / os.fsdecode(name)
        # A file can be deleted and still tracked. A folder is a repository of its own.
        if path.is_symlink() or path.is_file():
            yield path


def _folder_files(root: Path) -> Iterator[Path]:
    def fail(error: OSError) -> None:
        raise ScanError(f"cannot read {error.filename}: {error.strerror}")

    for parent, folders, files in os.walk(root, onerror=fail):
        folders[:] = sorted(name for name in folders if name not in _SKIPPED_FOLDERS)
        yield from (Path(parent, name) for name in sorted(files))


def scan_path(path: Path) -> tuple[int, list[Finding]]:
    """Scan a file or folder. Returns the number of files and the findings."""
    if path.is_dir():
        files = _repository_files(path) if (path / ".git").exists() else _folder_files(path)
    elif path.exists():
        files = iter([path.resolve()] if path.is_symlink() else [path])
    else:
        raise ScanError(f"{path} does not exist")
    count, findings = 0, []
    for file in files:
        count += 1
        findings += scan_bytes(str(file), _read(file), fixture=_is_fixture_file(file))
    return count, findings


def scan_staged(folder: Path) -> tuple[int, list[Finding]]:
    """Scan the content in the index, which can differ from the files in the folder."""
    root = Path(os.fsdecode(_git(folder, "rev-parse", "--show-toplevel").rstrip(b"\n")))
    listed = _git(
        folder, "diff", "--cached", "--raw", "-z", "--no-renames", "--no-abbrev",
        "--diff-filter=AMT",
    ).split(b"\0")  # fmt: skip
    count, findings = 0, []
    for entry, name in zip(listed[::2], listed[1::2], strict=False):
        _, mode, _, blob, _ = entry.decode().split(" ")
        if mode == _GITLINK:
            continue
        count += 1
        data = _git(folder, "cat-file", "blob", blob)
        file = os.fsdecode(name)
        findings += scan_bytes(file, data, fixture=_is_fixture_file(root / file))
    return count, findings


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Find secrets and private network data.")
    parser.add_argument("paths", nargs="*", type=Path, metavar="PATH")
    parser.add_argument("--staged", action="store_true", help="scan what is staged in git")
    arguments = parser.parse_args(argv)
    if arguments.staged == bool(arguments.paths):
        parser.error("give one or more paths, or --staged")
    scans: list[Callable[[], tuple[int, list[Finding]]]] = [
        lambda path=path: scan_path(path) for path in arguments.paths
    ]
    if arguments.staged:
        scans = [lambda: scan_staged(Path())]
    count, findings = 0, []
    try:
        for scan in scans:
            files, found = scan()
            count += files
            findings += found
    except ScanError as error:
        print(f"scan_secrets: {error}", file=sys.stderr)
        return 2
    for finding in findings:
        print(finding)
    print(f"scan_secrets: {count} files, {len(findings)} findings", file=sys.stderr)
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main())
