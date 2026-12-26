"""The secret scanner and the pre-commit hook (NFR-2.63). Every planted value is built here."""

import json
import os
import shutil
import subprocess
import sys
from base64 import b64encode
from pathlib import Path
from types import ModuleType
from uuid import uuid4

import pytest

from homesentinel.adapters.fixtures import load_scenario

ROOT = Path(__file__).parents[2]
SCANNER = ROOT / "tools/scan_secrets.py"
TOKEN = "ghp_" + "a1B2" * 9
CANARY = f"HSCANARY-{uuid4()}"
PRIVATE = ".".join(["192", "168", "1", "20"])
REAL_MAC = ":".join(["3c", "5a", "b4", "10", "20", "3f"])


@pytest.fixture
def scanner(monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    monkeypatch.syspath_prepend(str(ROOT / "tools"))
    import scan_secrets

    return scan_secrets


PLANTED = {
    "private key": ("private-key", "-----BEGIN RSA " + "PRIVATE KEY-----"),
    "bare private key": ("private-key", "-----BEGIN " + "PRIVATE KEY-----"),
    "own token": ("homesentinel-token", "hs_cli_" + "aB3_" * 10 + "aB3"),
    "github": ("github-token", TOKEN),
    "github fine": ("github-token", "github_pat_" + "a1B2" * 12),
    "aws": ("aws-key", "AKIA" + "A1B2" * 4),
    "google": ("google-key", "AIza" + "a1B2_" * 7),
    "slack": ("slack-token", "xoxb-" + "123456789012"),
    "tailscale": ("tailscale-key", "tskey-" + "auth-k1B2c3D4e5F6"),
    "api key": ("api-key", "sk-" + "ant-api03-" + "a1B2" * 8),
    "jwt": ("json-web-token", "eyJ" + "a1B2" * 5 + ".eyJ" + "a1B2" * 5 + ".x-y"),
    "fernet": ("fernet-token", "gAAAAA" + "a1B2" * 20),
    "bearer": ("bearer-token", "Authorization: Bearer " + "a1B2" * 8),
    "stok in a path": ("session-token", "GET /;stok=" + "0a1b" * 8 + "/admin"),
    "sysauth in json": ("session-token", '"sysauth_http": "' + "0a1b" * 8 + '"'),
    "canary": ("canary", CANARY),
    "canary in hex": ("canary", CANARY.encode().hex()),
    "canary in base64": ("canary", b64encode(CANARY.encode()).decode()),
    "home address": ("private-address", PRIVATE),
    "home network": ("private-address", f"{PRIVATE[:-2]}0/24"),
    "ten network": ("private-address", "http://10" + ".0.0.138/"),
    "beside the fixture subnet": ("private-address", "10" + ".77.1.1"),
    "overlay address": ("private-address", "100" + ".101.102.103"),
    "local ipv6": ("private-address", "inet6 fe" + "80::1322:33ff:fe44:5566%en0"),
    "unique local ipv6": ("private-address", "addr:fd" + "12:3456::1"),
    "site prefix": ("private-address", "fd" + "12:3456:789a:42::/64"),
    "short site prefix": ("private-address", "fd" + "12:3456:789a::/48"),
    "generic prefix with another length": ("private-address", "fd" + "00::/48"),
    "mac": ("mac-address", REAL_MAC),
    "mac with dashes": ("mac-address", REAL_MAC.upper().replace(":", "-")),
    "mac in a url": ("mac-address", REAL_MAC.replace(":", "%3A")),
    "mac of arp": ("mac-address", ":".join(["3c", "5a", "b4", "0", "2", "f"])),
    "mac with dots": ("mac-address", ".".join(["3c5a", "b410", "203f"])),
    "mac after a colon": ("mac-address", f"MAC:{REAL_MAC}"),
    "client identifier": ("mac-address", f"01:{REAL_MAC}"),
}


@pytest.mark.parametrize("name", PLANTED)
def test_a_planted_value_is_found(scanner: ModuleType, name: str) -> None:
    rule, value = PLANTED[name]
    found = scanner.scan_text("a.txt", f"first line\nx = '{value}'\n")
    assert [str(finding) for finding in found] == [f"a.txt:2: {rule}"]


@pytest.mark.parametrize(
    "text",
    [
        "192.0.2.1 198.51.100.7 203.0.113.9 127.0.0.1 0.0.0.0 255.255.255.0 8.8.8.8",
        "fc00::/7 fd00::/8 fe80::/10 fe80::/64",
        "10.77.0.1 and 10.77.0.0/24",
        "the ranges 10" + ".0.0.0/8, 172" + ".16.0.0/12, 192" + ".168.0.0/16",
        "version 1.10.0.0.1 or 10.0.0.999",
        "::1 fe80::/10 2001:db8::1 std::string a[::2] 12:34:56",
        "aa:bb:cc:dd:ee:ff 11:22:33:44:55:66 02:00:00:aa:bb:cc 02:00:00:00:00:01",
        "00:00:5e:00:53:7f 00:00:00:00:00:00 FF-FF-FF-FF-FF-FF",
        ":".join(f"{number:02x}" for number in range(32)),  # a fingerprint
        "stok=REDACTED sysauth=REDACTED Authorization: Bearer REDACTED",
        "Authorization: Bearer <the token of the command line client>",
        "HSCANARY-<uuid4> hs_cli_ hs_list_devices eyJrIjoxNz... sk-short",
        "sha256:" + "0a1b2c3d" * 8,
    ],
)
def test_allowed_text_is_not_found(scanner: ModuleType, text: str) -> None:
    assert scanner.scan_text("a.txt", text) == []


def exchange(stdout: str, **meta: object) -> dict[str, dict[str, object]]:
    names = ("integration", "operation", "recorded_at", "adapter_version")
    return {
        "meta": dict.fromkeys(names, "x") | {"macs": [REAL_MAC]} | meta,
        "request": {"command": "x", "params": {}},
        "response": {"exit_status": 0, "stdout": stdout, "stderr": ""},
    }


def test_a_fixture_may_hold_the_macs_that_it_lists(scanner: ModuleType, tmp_path: Path) -> None:
    path = tmp_path / "fixtures/router/basic/001-x.json"
    path.parent.mkdir(parents=True)

    def findings(data: object, place: Path = path) -> int:
        place.parent.mkdir(parents=True, exist_ok=True)
        place.write_text(json.dumps(data, indent=1))
        return len(scanner.scan_path(place)[1])

    good = exchange(f"at {REAL_MAC.upper()} mac={REAL_MAC.replace(':', '')}")
    assert findings(good) == 0
    assert findings(exchange(REAL_MAC[:-2] + "40")) == 1  # one that is not on the list

    # The list counts nowhere else, and in no file with a flaw.
    for place in ("001-x.json", "other/router/basic/001-x.json", "fixtures/router/001-x.json"):
        assert findings(good, tmp_path / place) > 0
    assert findings({"meta": {"macs": [REAL_MAC]}, "device": REAL_MAC}) > 0
    assert findings(exchange("", synthesized=True)) > 0
    assert findings(exchange("", macs=REAL_MAC)) > 0
    assert findings(exchange("", macs=[REAL_MAC, 1])) > 0
    assert findings(exchange("", macs=[REAL_MAC.upper()])) > 0
    assert findings(exchange("", operation=None)) > 0
    assert findings(good | {"request": {}}) > 0
    assert findings(good | {"more": 1}) > 0
    (tmp_path / ".git").mkdir()
    assert findings(good) == 0
    assert findings(good, tmp_path / "web/fixtures/router/basic/001-x.json") > 0


def http(**changes: dict[str, object]) -> dict[str, dict[str, object]]:
    request: dict[str, object] = {"method": "GET", "path": "/", "query": {"a": ["b"]}}
    whole = exchange("") | {
        "request": request | {"headers": {"a": "b"}, "form": {"a": "b"}},
        "response": {"status": 200, "headers": {}, "json": {"at": REAL_MAC}},
    }
    return whole | {part: whole[part] | change for part, change in changes.items()}


@pytest.mark.parametrize(
    "change",
    [
        {"request": {"method": None}},
        {"request": {"path": 1}},
        {"request": {"query": ["a"]}},
        {"request": {"query": {"a": "b"}}},
        {"request": {"query": {"a": [1]}}},
        {"request": {"headers": []}},
        {"request": {"headers": {"a": 1}}},
        {"request": {"form": {"a": 1}}},
        {"request": {"text": "a second body"}},
        {"request": {"more": 1}},
        {"response": {"status": "200"}},
        {"response": {"status": True}},
        {"response": {"headers": None}},
        {"response": {"text": "a second body"}},
        {"response": {"more": 1}},
        {"meta": {"operation": ""}},
        {"meta": {"firmware": 1}},
        {"meta": {"synthesized": 0}},
        {"meta": {"more": 1}},
    ],
    ids=str,
)
def test_a_malformed_http_exchange_exempts_no_mac(
    scanner: ModuleType, change: dict[str, dict[str, object]]
) -> None:
    assert scanner.exchange_macs(json.dumps(http()))
    assert not scanner.exchange_macs(json.dumps(http(**change)))


@pytest.mark.parametrize(
    "change",
    [
        {"request": {"command": 1}},
        {"request": {"params": []}},
        {"request": {"params": {"a": 1}}},
        {"request": {"more": 1}},
        {"response": {"exit_status": "0"}},
        {"response": {"exit_status": False}},
        {"response": {"stdout": {}}},
        {"response": {"stderr": None}},
        {"response": {"more": 1}},
    ],
    ids=str,
)
def test_a_malformed_ssh_exchange_exempts_no_mac(
    scanner: ModuleType, change: dict[str, dict[str, object]]
) -> None:
    good = exchange("")
    assert scanner.exchange_macs(json.dumps(good))
    bad = good | {part: good[part] | more for part, more in change.items()}
    assert not scanner.exchange_macs(json.dumps(bad))


def test_the_scanner_accepts_no_exchange_that_a_replay_refuses(
    scanner: ModuleType, tmp_path: Path
) -> None:
    """Put a value of every type at every place, and leave every key out."""
    accepted = 0
    for whole in (exchange(""), http()):
        for part, content in whole.items():
            for key in content:
                changes = [content | {key: value} for value in (None, 1, True, "x", [], {}, [1])]
                changes.append({name: item for name, item in content.items() if name != key})
                for changed in changes:
                    text = json.dumps(whole | {part: changed})
                    if scanner.exchange_macs(text):
                        accepted += 1
                        (tmp_path / "001-x.json").write_text(text)
                        assert load_scenario(tmp_path)
    assert accepted > 10


@pytest.mark.parametrize("name", PLANTED)
@pytest.mark.parametrize("escape", ["\\n", "\\\\n", "\\t", "\\u000a", "\\x0a", "\\/"])
def test_an_escape_before_a_value_does_not_hide_it(
    scanner: ModuleType, name: str, escape: str
) -> None:
    rule, value = PLANTED[name]
    found = scanner.scan_text("a.json", f'{{"a": 1,\n"x": "first line{escape}{value}"}}')
    assert [str(finding) for finding in found] == [f"a.json:2: {rule}"]


@pytest.mark.parametrize(
    "text",
    [
        '{{"bssid": "{0}"}}',
        '{{"macAddr": "{0}"}}',
        '{{"macs": [\n"020000000001",\n"{0}"\n]}}',
        '{{"mac_table": {{\n"{0}": 1}}}}',
        "BSSID: {0}",
        "lladdr {0} STALE",
        "dhcp.x.mac='020000000001 {0}'",
    ],
)
def test_a_bare_mac_is_found_in_a_mac_field(scanner: ModuleType, text: str) -> None:
    bare = REAL_MAC.replace(":", "")
    for value in (bare, bare.upper()):
        found = scanner.scan_text("a.json", text.format(value))
        assert [finding.rule for finding in found] == ["mac-address"]
    assert scanner.scan_text("a.json", text.format("020000000002")) == []
    assert scanner.scan_text("a.json", f'{{"count": "{bare}", "hmac": "{bare}"}}') == []


def run(*arguments: str, cwd: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCANNER), *arguments], cwd=cwd, capture_output=True, text=True
    )


@pytest.mark.at("AT-PLAT-56")
def test_at_plat_56_the_scanner_fails_and_never_shows_the_value(tmp_path: Path) -> None:
    (tmp_path / "ok.txt").write_text("fine\n")
    done = run(".", cwd=tmp_path)
    assert (done.returncode, done.stdout) == (0, "")
    (tmp_path / "bad.txt").write_text(f"a\nb\n{TOKEN}\n")
    (tmp_path / "wide.txt").write_text(TOKEN, encoding="utf-16")
    (tmp_path / "link").symlink_to(f"/x/{TOKEN}")
    done = run(".", cwd=tmp_path)
    assert done.returncode == 1
    assert (
        done.stdout == "bad.txt:3: github-token\nlink:1: github-token\nwide.txt:1: github-token\n"
    )
    assert TOKEN not in done.stdout + done.stderr


def test_a_scan_that_cannot_run_does_not_pass(tmp_path: Path) -> None:
    assert run("missing", cwd=tmp_path).returncode == 2
    assert run("--staged", cwd=tmp_path).returncode == 2  # not a repository
    assert run(cwd=tmp_path).returncode == 2
    (tmp_path / ".git").mkdir()  # a broken one
    assert run(".", cwd=tmp_path).returncode == 2


class Repository:
    def __init__(self, path: Path) -> None:
        self.path = path
        # No configuration of the user, and nothing from a commit that runs these tests.
        self.environ = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        self.environ |= {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
        self.git("init", "-q")
        self.git("config", "user.name", "Test")
        self.git("config", "user.email", "test@example.invalid")

    def git(self, *arguments: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["git", *arguments], cwd=self.path, env=self.environ, capture_output=True, text=True
        )


@pytest.fixture
def repository(tmp_path: Path) -> Repository:
    path = tmp_path / "repository"
    shutil.copytree(ROOT / "tools", path / "tools", ignore=shutil.ignore_patterns("__pycache__"))
    (path / ".venv/bin").mkdir(parents=True)
    (path / ".venv/bin/python").symlink_to(sys.executable)
    (path / ".gitignore").write_text(".venv/\nignored.txt\n__pycache__/\n")
    return Repository(path)


@pytest.mark.at("AT-PLAT-56")
def test_at_plat_56_the_hook_refuses_a_commit(repository: Repository) -> None:
    readme = (ROOT / "README.md").read_text()
    assert "git config core.hooksPath tools/hooks" in readme
    repository.git("config", "core.hooksPath", "tools/hooks")
    repository.git("add", ".")
    done = repository.git("commit", "-qm", "first")
    assert done.returncode == 0, done.stderr

    bad = repository.path / "a folder/bad.txt"
    bad.parent.mkdir()
    bad.write_text(f"x\n{TOKEN}\n")
    repository.git("add", ".")
    bad.write_text("clean again, but not staged\n")
    done = repository.git("commit", "-qm", "second")
    assert done.returncode != 0
    assert "a folder/bad.txt:2: github-token" in done.stdout + done.stderr
    assert TOKEN not in done.stdout + done.stderr
    assert repository.git("rev-list", "--count", "HEAD").stdout == "1\n"

    export = repository.path / "device-export.json"
    for data in ({"out": f"first line\n{TOKEN}"}, {"meta": {"macs": [REAL_MAC]}, "x": REAL_MAC}):
        export.write_text(json.dumps(data))
        repository.git("add", ".")
        done = repository.git("commit", "-qm", "second")
        assert done.returncode != 0
        assert "device-export.json:1: " in done.stdout + done.stderr
    export.unlink()

    fixture = repository.path / "fixtures/router/basic/001-x.json"
    fixture.parent.mkdir(parents=True)
    fixture.write_text(json.dumps(exchange(f"at {REAL_MAC}")))
    repository.git("add", ".")
    assert repository.git("commit", "-qm", "second").returncode == 0
    bad.write_text(TOKEN)
    assert repository.git("commit", "-qam", "third").returncode != 0
    bad.unlink()  # a removal adds nothing
    assert repository.git("commit", "-qam", "third").returncode == 0


def test_the_hook_refuses_when_it_cannot_scan(repository: Repository) -> None:
    repository.git("config", "core.hooksPath", "tools/hooks")
    (repository.path / "tools/scan_secrets.py").unlink()
    repository.git("add", ".")
    assert repository.git("commit", "-qm", "first").returncode != 0


def test_a_repository_is_scanned_as_git_sees_it(repository: Repository) -> None:
    for name in ("ignored.txt", "new.txt", "tracked.txt"):
        (repository.path / name).write_text(TOKEN)
    repository.git("add", "tracked.txt", ".gitignore")
    done = run(".", cwd=repository.path)
    assert done.stdout == "new.txt:1: github-token\ntracked.txt:1: github-token\n"
    # A file or folder that is named is read whatever git thinks of it.
    assert run("ignored.txt", cwd=repository.path).returncode == 1


def test_the_repository_itself_is_clean(scanner: ModuleType) -> None:
    count, findings = scanner.scan_path(ROOT)
    assert findings == []
    assert count > 50
