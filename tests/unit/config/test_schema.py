"""The settings schema: keys, defaults, ranges, mutability and cross-field rules."""

import re
import socket
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from homesentinel.config import KEYS, Mutability, Settings, effective_mutability

SPEC = Path(__file__).parents[3] / "docs/spec/SPEC-v1.md"
SITE = {"site": {"subnet": "10.77.0.0/24"}, "router": {"host": "10.77.0.1"}}
ADAPTERS = ("router", "arp", "deco", "hiboost", "speedtest", "ollama")


def settings(key: str = "", value: object = None, **more: object) -> Settings:
    """Validate the site defaults plus one dotted key and further ``section__key`` values."""
    tree: dict[str, Any] = {name: dict(section) for name, section in SITE.items()}
    changes = {key: value} if key else {}
    changes.update({name.replace("__", "."): item for name, item in more.items()})
    for dotted, item in changes.items():
        *sections, name = dotted.split(".")
        node = tree
        for section in sections:
            node = node.setdefault(section, {})
        node[name] = item
    return Settings.model_validate(tree)


def _rows(header: str) -> list[list[str]]:
    lines = SPEC.read_text().split(header)[1].split("\n")[2:]
    rows = []
    for line in lines:
        if not line.startswith("|"):
            break
        rows.append([cell.strip() for cell in line.strip("|").split("|")])
    return rows


def _name(cell: str) -> str:
    return cell.strip("`")


def _adapter_key(adapter: str, suffix: str) -> str:
    prefix = "integrations.hiboost" if adapter == "hiboost" else adapter
    return f"{prefix}{suffix}"


def test_every_key_of_spec_9_2_exists_with_its_mutability() -> None:
    expected: dict[str, str] = {}
    for key, _default, _range, mutability in _rows("| Key | Default | Type and range |"):
        if _name(key) != "retention.*":
            expected[_name(key)] = mutability.split()[0]
    for row in _rows("| Key suffix | router |"):
        for adapter in ADAPTERS:
            expected.setdefault(_adapter_key(adapter, _name(row[0])), "api")
    expected["deco.enabled"] = "command"
    expected["oui.enabled"] = "api"
    retention = {key for key in KEYS if key.startswith("retention.")}
    assert set(KEYS) == set(expected) | retention
    assert {key: KEYS[key].mutability.value for key in expected} == expected


def test_retention_keys_match_spec_5_4() -> None:
    text = SPEC.read_text().split("### 5.4 ")[1].split("### 5.5 ")[0]
    days = dict(re.findall(r"`(?:retention\.)?([a-z_]+_days)` = ([0-9]+)", text))
    days.pop("integrations.hiboost.history_days", None)
    assert len(days) > 15
    for name, value in days.items():
        assert KEYS[f"retention.{name}"].field.default == int(value), name
        assert KEYS[f"retention.{name}"].mutability is Mutability.API
    assert KEYS["retention.event_type_days"].mutability is Mutability.API


def test_every_key_has_a_description() -> None:
    assert [key for key, info in KEYS.items() if not info.field.description] == []


def test_common_adapter_defaults_match_the_spec_table() -> None:
    model = Settings()
    for row in _rows("| Key suffix | router |"):
        for adapter, cell in zip(ADAPTERS, row[1:], strict=True):
            node: Any = model
            for part in _adapter_key(adapter, _name(row[0])).split("."):
                node = getattr(node, part)
            assert str(node).lower() == cell, f"{adapter}{_name(row[0])}"


def test_defaults_are_valid_without_the_required_keys() -> None:
    model = Settings()
    assert model.site.subnet is None
    assert model.router.host is None
    assert model.runtime.mode == "shadow"


def test_deco_enabled_is_a_command_key_in_shadow_mode_only() -> None:
    declared = KEYS["deco.enabled"].mutability
    assert effective_mutability("deco.enabled", declared, "shadow") is Mutability.COMMAND
    assert effective_mutability("deco.enabled", declared, "primary") is Mutability.API
    assert effective_mutability("runtime.mode", Mutability.COMMAND, "primary") is Mutability.COMMAND


@pytest.mark.at("AT-MESH-45")
@pytest.mark.parametrize("budget", [0, 11, 50])
def test_at_mesh_45_deco_login_budget_range(budget: int) -> None:
    with pytest.raises(ValidationError):
        settings("deco.login_budget_per_hour", budget)


@pytest.mark.at("AT-CELL-16")
def test_at_cell_16_ten_minutes_is_too_short() -> None:
    with pytest.raises(ValidationError):
        settings("speedtest.interval_s", 600)
    assert settings("speedtest.interval_s", 900).speedtest.interval_s == 900


@pytest.mark.at("AT-CELL-34")
@pytest.mark.parametrize("host", ["8.8.8.8", f"10.{78}.0.1"])
def test_at_cell_34_router_host_must_be_local_and_in_the_subnet(host: str) -> None:
    with pytest.raises(ValidationError, match=r"router\.host"):
        settings("router.host", host)


def test_at_cell_34_a_public_router_is_refused_even_inside_the_subnet() -> None:
    with pytest.raises(ValidationError, match=r"router\.host"):
        settings("router.host", "8.8.8.8", site__subnet="8.8.8.0/24")


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1:11434",
        "http://127.9.9.9",
        "http://[::1]:11434",
        "http://localhost:11434",
    ],
)
def test_literal_loopback_and_localhost_need_no_lookup(
    url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(*args: object) -> None:
        raise AssertionError("looked up")

    monkeypatch.setattr(socket, "getaddrinfo", refuse)
    assert settings("ollama.base_url", url).ollama.base_url == url


@pytest.mark.parametrize(
    ("answers", "valid"),
    [(["127.0.0.1", "::1"], True), (["127.0.0.1", "192.0.2.7"], False), ([], False)],
)
def test_another_name_must_resolve_to_loopback_only(
    answers: list[str], valid: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        socket, "getaddrinfo", lambda *args: [(0, 0, 0, "", (a, 0)) for a in answers]
    )
    if valid:
        settings("ollama.base_url", "http://model.invalid")
    else:
        with pytest.raises(ValidationError, match=r"ollama\.base_url"):
            settings("ollama.base_url", "http://model.invalid")


def test_a_name_that_does_not_resolve_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(*args: object) -> None:
        raise socket.gaierror

    monkeypatch.setattr(socket, "getaddrinfo", fail)
    with pytest.raises(ValidationError, match=r"ollama\.base_url"):
        settings("ollama.base_url", "http://model.invalid")


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("ollama.base_url", "http://192.0.2.1:11434"),
        ("ollama.base_url", "http://0.0.0.0:11434"),
        ("ollama.base_url", "http://user:pw@127.0.0.1"),
        ("ollama.base_url", "ftp://127.0.0.1"),
        ("ollama.base_url", "http://127.0.0.1:99999"),
        ("server.host", "0.0.0.0"),  # noqa: S104
        ("server.host", "192.0.2.1"),
        ("server.port", 80),
        ("server.proxy_port", 8765),
        ("site.subnet", "10.77.0.0/8"),
        ("site.subnet", "10.77.0.0/31"),
        ("site.subnet", "10.77.0.1/24"),
        ("site.subnet", "10.77.0.0"),
        ("site.subnet", "lan"),
        ("site.subnet", "10.77.0.0/255.255.255.0"),
        ("site.subnet", "10.77.0.0/0.0.0.255"),
        ("site.subnet", "10.77.0.0/024"),
        ("router.host", "10.77.0.0"),
        ("router.host", "10.77.0.255"),
        ("deco.local_endpoint", "http://10.77.0.255"),
        ("router.host", "router.invalid"),
        ("router.http_scheme", "https"),
        ("router.https_cert_sha256", "abc"),
        ("presence.interval_s", 29),
        ("presence.interval_s", "60"),
        ("presence.interval_s", True),
        ("presence.absent_after_s", 119),
        ("presence.unknown_after_s", 119),
        ("presence.router_mac", "nope"),
        ("presence.device_types", ["phone"]),
        ("runtime.mode", "live"),
        ("runtime.timezone", "Mars/Olympus"),
        ("runtime.timezone", "../etc"),
        ("auth.confirmation_ttl_s", 121),
        ("auth.pending_request_ttl_s", 60),
        ("auth.extra_allowed_origins", ["https://a.example/path"]),
        ("auth.overlay_hostname", "not a name"),
        ("auth.proxy_peer_path", "bin/tailscaled"),
        ("deco.local_endpoint", "https://10.77.0.2"),
        ("deco.local_endpoint", f"http://10.{78}.0.2"),
        ("deco.cloud_login_budget_per_hour", 4),
        ("speedtest.quiet_hours", ["25:00-26:00"]),
        ("integrations.hiboost.base_url", "http://example.invalid"),
        ("sync.auto_apply_targets", ["router"]),
        ("notifications.types", ["nonsense"]),
        ("backup.restore_drill_at", "29 04:30"),
        ("digest.run_at", "7:00"),
        ("retention.events_days", 0),
        ("retention.event_type_days", {"device.present": 0}),
    ],
)
def test_invalid_values_are_refused(key: str, value: object) -> None:
    with pytest.raises(ValidationError):
        settings(key, value)


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("runtime.timezone", "Europe/Paris"),
        ("presence.absent_after_s", 120),
        ("deco.local_endpoint", "http://10.77.0.2"),
        ("auth.extra_allowed_origins", ["https://a.example:8443"]),
        ("auth.overlay_hostname", "mac.example-tailnet.ts.net"),
        ("speedtest.quiet_hours", ["22:00-06:30"]),
        ("presence.router_mac", "02:00:00:aa:bb:cc"),
        ("retention.event_type_days", {"device.present": 3}),
    ],
)
def test_valid_values_are_accepted(key: str, value: object) -> None:
    settings(key, value)


def test_validation_errors_do_not_show_the_input() -> None:
    with pytest.raises(ValidationError) as caught:
        settings("server.log_level", "HSCANARY")
    assert "HSCANARY" not in str(caught.value)
