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
_FIXTURE_NETWORK = ipaddress.IPv4Network("10.77.0.0/24")

# MAC addresses. macOS drops the leading zero of an octet, but only between colons.
_OCTET = "[0-9A-Fa-f]{2}"
_MAC = re.compile(
    rf"(?<![0-9A-Za-z])(?:{_OCTET}(?:-{_OCTET}){{5}}(?!-?[0-9A-Za-z])"
    rf"|{_OCTET}(?:%3[Aa]{_OCTET}){{5}}(?![0-9A-Za-z])"
    r"|[0-9A-Fa-f]{1,2}(?::[0-9A-Fa-f]{1,2}){5,}(?![0-9A-Za-z])"
    r"|[0-9A-Fa-f]{4}\.[0-9A-Fa-f]{4}\.[0-9A-Fa-f]{4}(?![0-9A-Za-z.]))"
)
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


def _fixture_macs(text: str) -> frozenset[str]:
    """Return the pseudonyms that a fixture file lists in ``meta.macs``.

    A pseudonym keeps the vendor part, so nothing in it shows that it is one. The recorder lists
    those that it made, and an address that it missed is not on the list.
    """
    try:
        meta = json.loads(text)["meta"]
        return frozenset(_bare(mac) for mac in meta["macs"])
    except (ValueError, KeyError, TypeError, RecursionError):
        return frozenset()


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
        whole_range = line.startswith("/", match.end()) and int(address6) & ((1 << 64) - 1) == 0
        if not whole_range and any(address6 in net for net in _PRIVATE_V6):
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


def scan_text(name: str, text: str) -> list[Finding]:
    """Return what is wrong with this text, at most once for each line and rule."""
    allowed = _fixture_macs(text) if name.endswith(".json") else frozenset()
    found: dict[Finding, None] = {}
    for number, line in enumerate(text.split("\n"), 1):
        for rule, shape in _SHAPES:
            if shape.search(line):
                found[Finding(name, number, rule)] = None
        for _ in _private_addresses(line):
            found[Finding(name, number, "private-address")] = None
        for _ in _real_macs(line, allowed):
            found[Finding(name, number, "mac-address")] = None
    return list(found)


def scan_bytes(name: str, data: bytes) -> list[Finding]:
    encoding = "utf-16" if data.startswith((b"\xff\xfe", b"\xfe\xff")) else "utf-8"
    return scan_text(name, data.decode(encoding, errors="replace"))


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
        findings += scan_bytes(str(file), _read(file))
    return count, findings


def scan_staged(folder: Path) -> tuple[int, list[Finding]]:
    """Scan the content in the index, which can differ from the files in the folder."""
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
        findings += scan_bytes(os.fsdecode(name), _git(folder, "cat-file", "blob", blob))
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
