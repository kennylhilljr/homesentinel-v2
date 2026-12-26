"""Recording, sanitizing and replay of fixtures (spec 4.6)."""

import hashlib
import io
import json
import logging
import sys
import time
from base64 import b64decode, b64encode
from collections.abc import Mapping
from contextlib import closing
from pathlib import Path
from types import ModuleType
from typing import Any
from urllib.parse import parse_qsl, quote

import httpx
import pytest

from homesentinel.adapters.fixtures import (
    Exchange,
    FixtureError,
    FixtureRecorder,
    Layout,
    Recording,
    RecordingTransport,
    ReplayTransport,
    Sanitizer,
    SshResult,
    load_scenario,
    recording_ssh,
    replay_ssh,
)
from homesentinel.adapters.registry import AdapterEntry
from homesentinel.db.connection import open_read_write
from homesentinel.db.migrate import migrate
from homesentinel.runtime.lockfile import InstanceLock, lock_path
from homesentinel.secrets.memory import MemorySecretStore
from homesentinel.secrets.redact import Redactor
from homesentinel.timeutil import ManualClock

ROOT = Path(__file__).parents[2]
PHRASE = "correct horse/battery+staple"
MAC = "11:22:33:44:55:66"
OTHER_MAC = "aa:bb:cc:dd:ee:ff"
PUBLIC = "8.8.4.4"
OTHER_PRIVATE = ".".join(["192", "168", "7", "9"])


def pseudonym(mac: str) -> str:
    digest = hashlib.sha256(f"hs-fixture:{mac}".encode()).hexdigest()
    return f"{mac[:9]}{digest[:2]}:{digest[2:4]}:{digest[4:6]}"


@pytest.fixture
def tools(monkeypatch: pytest.MonkeyPatch) -> dict[str, ModuleType]:
    monkeypatch.syspath_prepend(str(ROOT / "tools"))
    import record_fixtures
    import scan_secrets

    return {"record": record_fixtures, "scan": scan_secrets}


@pytest.fixture
def redactor() -> Redactor:
    redactor = Redactor()
    redactor.register("router/password", PHRASE)
    return redactor


def sanitizer(redactor: Redactor, integration: str = "router", **more: Any) -> Sanitizer:
    values: dict[str, Any] = {
        "subnet": "192.0.2.0/24",
        "gateway": "192.0.2.254",
        "fixture_subnet": "10.77.0.0/24",
    } | more
    return Sanitizer(redactor, integration=integration, **values)


def clean(data: Any, redactor: Redactor, integration: str = "router") -> Any:
    exchange = Exchange("x", {"command": "x", "params": {}}, {"json": data})
    return sanitizer(redactor, integration).exchange(exchange)[0].response["json"]


# Step 1: registered values.


@pytest.mark.parametrize(
    "form",
    [
        PHRASE,
        b64encode(PHRASE.encode()).decode(),
        quote(PHRASE, safe=""),
        PHRASE.encode().hex(),
    ],
)
def test_registered_values_go_in_every_form(redactor: Redactor, form: str) -> None:
    shown = json.dumps(clean({"note": f"got {form} back", form: 1, "list": [form]}, redactor))
    assert form not in shown
    assert shown.count("REDACTED") == 3
    assert "router/password" not in shown
    assert "[" not in shown.replace('["REDACTED"]', "")


# Step 2: names.


@pytest.mark.parametrize(
    "name",
    ["stok", "sysauth", "sid", "csrf", "Authorization", "Set-Cookie", "password", "serial_number",
     "serialNumber", "sn", "imei", "accessToken", "wpa_key", "key"],
)  # fmt: skip
def test_denied_fields_go_whatever_they_hold(redactor: Redactor, name: str) -> None:
    for value in ("plain", 123456, ["plain"], {"a": "plain"}):
        assert clean({name: value}, redactor) == {name: "REDACTED"}
    # Presence and emptiness are part of the shape.
    for empty in (None, "", [], {}):
        assert clean({name: empty}, redactor) == {name: empty}


def test_denied_fields_go_in_text(redactor: Redactor) -> None:
    text = "wireless.@wifi-iface[0].key='open sesame'\nIMEI: 490154203237518\nserial=A1B2 up=1"
    assert sanitizer(redactor).text(text) == (
        "wireless.@wifi-iface[0].key='REDACTED'\nIMEI: REDACTED\nserial=REDACTED up=1"
    )


QUOTED = [
    r"wireless.@wifi-iface[0].{name}='first'\''remaining'",
    r"wireless.@wifi-iface[0].{name}=''\''first'\'''\''remaining'\'''",
    r"""wireless.x.{name}='first'"'"'remaining'""",
    r"wireless.x.{name}='first'\''remaining",  # cut off
    r"wireless.x.{name}='first' 'remaining'",
    r"wireless.x.{name}='first'remaining",
    r"wireless.x.{name}=first\'remaining",
    r'"{name}": "first\"remaining"',
    r'"{name}": "first\\\"remaining',
    "wireless.x.{name}='first\nremaining'",
    r"option {name} 'first'\''remaining'",
    r'{name} "first remaining"',
]


@pytest.mark.parametrize("text", QUOTED)
@pytest.mark.parametrize("name", ["key", "password", "ssid"])
def test_no_part_of_a_quoted_value_is_left(recorder: FixtureRecorder, text: str, name: str) -> None:
    output = text.format(name=name) + "\nwireless.x.mode='ap'"
    recorder.add(ssh_exchange(output))
    saved = recorder.save()[0].read_text()
    assert "first" not in saved and "remaining" not in saved
    if text.endswith(("'", '"')):  # otherwise all that follows can belong to it
        assert "wireless.x.mode='ap'" in saved


def test_quoting_does_not_hide_a_registered_value_or_a_name(redactor: Redactor) -> None:
    redactor.register("deco/password", "it's hidden")
    one = sanitizer(redactor)
    one.text("dhcp.@host[0].name='Ken'\\''s'")
    text = "x.a='it'\\''s hidden'\nx.b='for Ken'\\''s use'\nx.c='it'\\''s fine'"
    assert one.text(text) == "x.a='REDACTED'\nx.b='REDACTED'\nx.c='it'\\''s fine'"


def test_an_unquoted_secret_ends_at_the_next_name(redactor: Redactor) -> None:
    text = "psk=my, own; pass'word up=1\nkey=a b"
    assert sanitizer(redactor).text(text) == "psk=REDACTED up=1\nkey=REDACTED"


def test_the_encrypted_part_of_a_deco_call_goes(redactor: Redactor) -> None:
    assert clean({"sign": "ab12", "data": "c2VjcmV0"}, redactor, "deco") == {
        "sign": "REDACTED",
        "data": "REDACTED",
    }
    assert clean({"data": {"x": 1}}, redactor, "deco") == {"data": {"x": 1}}


# Step 3: MAC addresses.


def test_macs_keep_the_vendor_and_map_the_same_way_everywhere(redactor: Redactor) -> None:
    new = pseudonym(MAC)
    assert new.startswith("11:22:33:") and new != MAC
    one, two = sanitizer(redactor), sanitizer(redactor, "deco")
    assert one.text(f"lladdr {MAC} REACHABLE") == f"lladdr {new} REACHABLE"
    assert two.text(f"at {MAC}") == f"at {new}"
    bare = MAC.replace(":", "")
    assert one.text(f"dhcp.hs_{bare}.dns='1'") == f"dhcp.hs_{new.replace(':', '')}.dns='1'"
    assert one.text(f"id {bare}") == f"id {new.replace(':', '')}"  # known by now


@pytest.mark.parametrize(
    ("written", "expected"),
    [
        (OTHER_MAC.upper().replace(":", "-"), pseudonym(OTHER_MAC).upper().replace(":", "-")),
        (quote(OTHER_MAC, safe=""), quote(pseudonym(OTHER_MAC), safe="")),
        ("aabb.ccdd.eeff", pseudonym(OTHER_MAC)),
        (
            ":".join("abc123"),
            pseudonym(":".join(f"0{digit}" for digit in "abc123")),
        ),  # how `arp -an` prints it
        (f"01:{OTHER_MAC}", "REDACTED"),  # a client identifier
        ("ff:ff:ff:ff:ff:ff", "ff:ff:ff:ff:ff:ff"),
        ("12:34:56", "12:34:56"),
    ],
)
def test_macs_in_other_notations(redactor: Redactor, written: str, expected: str) -> None:
    assert sanitizer(redactor).text(f"at {written} on en0") == f"at {expected} on en0"


def test_a_mac_without_separators_is_known_by_its_name(redactor: Redactor) -> None:
    new = pseudonym(OTHER_MAC).replace(":", "")
    assert clean({"mac": "AABBCCDDEEFF", "count": "123456789012"}, redactor) == {
        "mac": new.upper(),
        "count": "123456789012",
    }


@pytest.mark.parametrize("name", ["bssid", "BSSID", "ap_bssid", "wlan-bssid-5g", "hwaddr"])
@pytest.mark.parametrize("form", ["value", "list", "key", "json in text", "text"])
def test_a_bare_bssid_that_appears_once_is_replaced(
    recorder: FixtureRecorder, name: str, form: str
) -> None:
    bare = "".join(["3C", "5A", "B4", "10", "20", "3F"])
    data: Any = {"value": {name: bare}, "list": {name: [bare]}, "key": {"clients": {bare: {}}}}
    if form in data:
        get = {"method": "GET", "path": "/", "headers": {}}
        recorder.add(Exchange("x", get, {"status": 200, "headers": {}, "json": data[form]}))
    else:
        text = f"{name}: {bare}" if form == "text" else json.dumps({name: bare})
        recorder.add(ssh_exchange(text))
    saved = recorder.save()[0].read_text()
    assert bare not in saved
    new = pseudonym(":".join(["3c", "5a", "b4", "10", "20", "3f"])).replace(":", "").upper()
    # In plain text the redactor takes "bssid" for a name with "sid", which is safe as well.
    assert new in saved or (form == "text" and f"{name}: REDACTED" in saved)


# Step 4: IP addresses.


def test_addresses_move_to_the_documented_networks(redactor: Redactor) -> None:
    text = (
        f"gw 192.0.2.254 a 192.0.2.17 first 192.0.2.1 net 192.0.2.0/24 all 192.0.2.255 "
        f"wan {PUBLIC} vpn {OTHER_PRIVATE} again {PUBLIC} mask 255.255.255.0 me 127.0.0.1"
    )
    assert sanitizer(redactor).text(text) == (
        "gw 10.77.0.1 a 10.77.0.17 first 10.77.0.254 net 10.77.0.0/24 all 10.77.0.255 "
        "wan 203.0.113.1 vpn 198.51.100.1 again 203.0.113.1 mask 255.255.255.0 me 127.0.0.1"
    )


def test_hosts_of_a_larger_subnet_stay_apart(redactor: Redactor) -> None:
    large = sanitizer(redactor, subnet="172.32.0.0/16", gateway="172.32.0.1")
    addresses = [f"172.32.{net}.{host}" for net in (0, 1, 2) for host in (0, 1, 9, 255)]
    new = [large.text(address) for address in addresses]
    assert len(set(new)) == len(new)
    assert all(address.startswith("10.77.0.") for address in new)
    assert new[1] == "10.77.0.1"
    with pytest.raises(FixtureError, match="more hosts"):
        for host in range(256):
            large.text(f"172.32.3.{host}")


def test_ipv6_addresses_go(redactor: Redactor) -> None:
    link = "fe" + "80::1322:33ff:fe44:5566"
    text = sanitizer(redactor).text(f"{link} dev br-lan; 2600:1:2:3::4; ::1; {link}")
    assert text == "2001:db8::1 dev br-lan; 2001:db8::2; ::1; 2001:db8::1"


def test_a_firmware_version_is_no_address(redactor: Redactor) -> None:
    assert clean({"firmware_version": "1.6.4.2"}, redactor) == {"firmware_version": "1.6.4.2"}


# Step 5: names of people, devices and networks.


def test_names_become_stable_placeholders(redactor: Redactor) -> None:
    data = {
        "hostname": "kens-tv", "nickname": "Ken's TV", "ssid": "The Smiths", "ssid_5g": "Smiths 5",
        "bssid": OTHER_MAC, "username": "ken@example.com", "cell_id": 123456, "pci": 77,
        "nci": "99887766", "note": "kens-tv joined The Smiths, ask ken@example.com",
        "clients": [{"name": "kens-tv"}, {"name": "phone"}],
    }  # fmt: skip
    assert clean(data, redactor) == {
        "hostname": "host-01", "nickname": "host-02", "ssid": "ssid-1", "ssid_5g": "ssid-2",
        "bssid": pseudonym(OTHER_MAC), "username": "user@example.invalid", "cell_id": 1, "pci": 1,
        "nci": "cell-2", "note": "host-01 joined ssid-1, ask user@example.invalid",
        "clients": [{"name": "host-01"}, {"name": "host-03"}],
    }  # fmt: skip


def test_public_names_of_a_speed_test_stay(redactor: Redactor) -> None:
    line = {"type": "result", "server": {"host": "speed.example.net", "name": "Example"}}
    line |= {"interface": {"name": "wwan0", "externalIp": PUBLIC}}
    text = sanitizer(redactor).text("starting\n" + json.dumps(line))
    line["interface"]["externalIp"] = "203.0.113.1"
    assert text.startswith("starting\n")
    assert json.loads(text.split("\n")[1]) == line


def test_a_deco_name_stays_encoded(redactor: Redactor) -> None:
    name = b64encode(b"Kens laptop").decode()
    new = clean({"name": name}, redactor, "deco")["name"]
    assert b64decode(new) == b"host-01"


def test_leases_and_reservations(redactor: Redactor) -> None:
    one = sanitizer(redactor)
    leases = (
        f"1700000000 {MAC} 192.0.2.17 kens-tv 01:{MAC}\n"
        f"1700000001 {OTHER_MAC} 192.0.2.18 * *\n"
        "duid 0001000112345678aabbccddeeff\n"
    )
    assert one.text(leases) == (
        f"1700000000 {pseudonym(MAC)} 10.77.0.17 host-01 id-1\n"
        f"1700000001 {pseudonym(OTHER_MAC)} 10.77.0.18 * *\n"
        "duid REDACTED\n"
    )
    uci = (
        f"dhcp.tv=host\ndhcp.tv.mac='{MAC} {OTHER_MAC}'\ndhcp.tv.name='kens-tv'\n"
        "dhcp.cfg0a1b2c=host\ndhcp.cfg0a1b2c.name='My phone'\ndhcp.lan.start='100'"
    )
    assert one.text(uci) == (
        f"dhcp.section_1=host\ndhcp.section_1.mac='{pseudonym(MAC)} {pseudonym(OTHER_MAC)}'\n"
        "dhcp.section_1.name='host-01'\n"
        "dhcp.cfg0a1b2c=host\ndhcp.cfg0a1b2c.name='host-02'\ndhcp.lan.start='100'"
    )


def test_an_address_under_a_name_is_replaced_once(redactor: Redactor) -> None:
    text = f"host=192.0.2.17 mac: {MAC}\nname='192.0.2.18'"
    assert sanitizer(redactor).text(text) == (
        f"host=10.77.0.17 mac: {pseudonym(MAC)}\nname='10.77.0.18'"
    )


@pytest.mark.parametrize(
    "part",
    ["a", "a:", "aa:", "aa-", "1.", "aaaa.", "x=", "name='", "::", "key='a'\\''", "a b", "key=a ",
     "mac 0"],
)  # fmt: skip
def test_long_input_takes_no_long_time(redactor: Redactor, part: str) -> None:
    started = time.process_time()  # what other programs do does not count
    sanitizer(redactor).text(part * 20_000)
    assert time.process_time() - started < 5  # a pattern that backtracks needs minutes


def test_names_in_prose_go_to_the_end_of_the_line(redactor: Redactor) -> None:
    text = "Name:   Ken's big TV\nSSID: The Smiths\nmode: ap\nssid=The Smiths"
    assert sanitizer(redactor).text(text) == "Name:   host-01\nSSID: ssid-1\nmode: ap\nssid=ssid-1"


# Recording and step 6.


def ssh_exchange(stdout: str) -> Exchange:
    response = {"exit_status": 0, "stdout": stdout, "stderr": ""}
    return Exchange("x", {"command": "x", "params": {}}, response)


@pytest.fixture
def recorder(tmp_path: Path, redactor: Redactor, tools: dict[str, ModuleType]) -> FixtureRecorder:
    return FixtureRecorder(
        root=tmp_path / "fixtures",
        integration="router",
        scenario="basic",
        sanitizer=sanitizer(redactor),
        redactor=redactor,
        scan=tools["scan"].scan_recording,
        adapter_version="2.0.0",
        clock=ManualClock(1_800_000_000_000),
    )


async def ssh(command: str, params: Mapping[str, str]) -> SshResult:
    return SshResult(0, f"192.0.2.17 dev br-lan lladdr {MAC} STALE\n", f"asked for {PHRASE}")


async def test_an_ssh_session_is_recorded_and_replayed(
    recorder: FixtureRecorder, tools: dict[str, ModuleType]
) -> None:
    run = recording_ssh(ssh, recorder)
    real = await run("neigh_probe", {"mac": MAC, "ip": "192.0.2.17"})
    assert MAC in real.stdout  # the adapter gets the real answer
    assert not recorder.root.exists()  # and nothing is on the disk yet

    [path] = recorder.save()
    assert path == recorder.root / "router/basic/001-neigh_probe.json"
    new = pseudonym(MAC)
    stdout = f"10.77.0.17 dev br-lan lladdr {new} STALE\n"
    assert json.loads(path.read_text()) == {
        "meta": {
            "integration": "router",
            "operation": "neigh_probe",
            "recorded_at": "2027-01-15T08:00:00.000Z",
            "adapter_version": "2.0.0",
            "firmware": None,
            "macs": [new],
        },
        "request": {"command": "neigh_probe", "params": {"mac": new, "ip": "10.77.0.17"}},
        "response": {"exit_status": 0, "stdout": stdout, "stderr": "asked for REDACTED"},
    }
    assert tools["scan"].scan_path(recorder.root) == (1, [])

    replay = replay_ssh(load_scenario(path.parent))
    for _ in range(2):  # the last answer repeats
        result = await replay("neigh_probe", {"mac": new, "ip": "10.77.0.17"})
        assert result == SshResult(0, stdout, "asked for REDACTED")
    with pytest.raises(FixtureError, match="no answer to whoami"):
        await replay("whoami", {})


async def test_an_http_session_is_recorded_and_replayed(recorder: FixtureRecorder) -> None:
    token = "ab" * 16
    polls = iter(["online", "offline"])

    def device(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/login"):
            assert request.content == b"password=correct+horse%2Fbattery%2Bstaple"
            cookies = [("Set-Cookie", f"sysauth={token}; path=/"), ("Set-Cookie", "a=b")]
            return httpx.Response(200, json={"stok": token}, headers=cookies)
        return httpx.Response(200, json={"clients": [{"mac": MAC, "state": next(polls)}]})

    transport = RecordingTransport(httpx.MockTransport(device), recorder)
    async with httpx.AsyncClient(transport=transport, base_url="http://192.0.2.254") as client:
        login = await client.post("/login", data={"password": PHRASE})
        assert login.headers.get_list("set-cookie") == [f"sysauth={token}; path=/", "a=b"]
        stok = login.json()["stok"]
        for _ in range(2):
            answer = await client.get(f"/;stok={stok}/admin/clients", params={"form": "list"})
            assert answer.json()["clients"][0]["mac"] == MAC

    paths = recorder.save()
    assert [path.name for path in paths] == [
        "001-post-login.json",
        "002-get-clients.json",
        "003-get-clients.json",
    ]
    text = "".join(path.read_text() for path in paths)
    for real in (token, MAC, "192.0.2", "horse", "sysauth"):
        assert real not in text
    assert json.loads(paths[1].read_text())["request"]["path"] == "/;stok=REDACTED/admin/clients"

    replay = ReplayTransport(load_scenario(recorder.folder))
    async with httpx.AsyncClient(transport=replay, base_url="http://10.77.0.1") as client:
        stok = (await client.post("/login", data={"password": "any"})).json()["stok"]
        url = f"/;stok={stok}/admin/clients?form=list"
        states = [(await client.get(url)).json()["clients"][0]["state"] for _ in range(3)]
        assert states == ["online", "offline", "offline"]
        with pytest.raises(FixtureError):
            await client.get("/other")
        with pytest.raises(FixtureError):
            await client.post("/login", data={"user": "any"})


async def test_calls_to_one_address_are_told_apart_by_their_body(
    recorder: FixtureRecorder,
) -> None:
    def device(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"result": json.loads(request.content)["method"]})

    transport = RecordingTransport(httpx.MockTransport(device), recorder)
    async with httpx.AsyncClient(transport=transport, base_url="http://192.0.2.254") as client:
        for method in ("system", "cell"):
            await client.post("/api", json={"method": method})
    recorder.save()
    replay = ReplayTransport(load_scenario(recorder.folder))
    async with httpx.AsyncClient(transport=replay, base_url="http://10.77.0.1") as client:
        answer = await client.post("/api", json={"method": "cell"})
        assert answer.json() == {"result": "cell"}


def test_what_turns_up_late_is_removed_from_earlier_exchanges(
    recorder: FixtureRecorder, redactor: Redactor
) -> None:
    request = {"command": "x", "params": {}}
    recorder.add(Exchange("first", request, {"stdout": "kens-tv said late-secret-value"}))
    recorder.add(Exchange("second", request, {"json": {"hostname": "kens-tv"}}))
    redactor.register("deco/password", "late-secret-value")
    first = json.loads(recorder.save()[0].read_text())
    assert first["response"]["stdout"] == "host-01 said REDACTED"


def test_a_finding_stops_the_whole_recording(recorder: FixtureRecorder) -> None:
    token = "ghp_" + "a1B2" * 9
    request = {"command": "x", "params": {}}
    recorder.add(Exchange("first", request, {"stdout": "fine"}))
    recorder.add(Exchange("second", request, {"stdout": f"value {token}"}))
    with pytest.raises(FixtureError, match="github-token") as caught:
        recorder.save()
    assert token not in str(caught.value)
    assert not recorder.root.exists()


def test_a_token_after_a_line_end_stops_it(recorder: FixtureRecorder) -> None:
    recorder.add(ssh_exchange("first line\n" + "ghp_" + "a1B2" * 9))
    with pytest.raises(FixtureError, match="github-token"):
        recorder.save()
    assert not recorder.root.exists()


async def test_devices_named_like_fields_do_not_break_the_file(recorder: FixtureRecorder) -> None:
    names = ["stdout", "path", "name", "command", "mac", "clients", "start", "whoami", "kens-tv"]
    recorder.sanitizer = sanitizer(
        recorder.redactor,
        layout=Layout(("/clients",), frozenset({"stdout", "path"}), frozenset({"map"})),
    )
    answers = {
        "whoami": SshResult(0, json.dumps({"stdout": 1, "path": "stdout"})),
        "list": SshResult(0, json.dumps([{"name": name, "mac": MAC} for name in names])),
        "uci": SshResult(0, "dhcp.lan.start='100'\ndhcp.@host[0].name='start'"),
        "map": SshResult(0, json.dumps({"kens-tv": {"up": 1}, "path": {"up": 0}})),
    }

    async def device(command: str, params: Mapping[str, str]) -> SshResult:
        return answers[command]

    def web(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"clients": {"path": {"name": "path"}}})

    run = recording_ssh(device, recorder)
    for command in answers:
        await run(command, {"mac": MAC})
    transport = RecordingTransport(httpx.MockTransport(web), recorder)
    async with httpx.AsyncClient(transport=transport, base_url="http://192.0.2.254") as client:
        await client.get("/clients", params={"name": "x"})
    recorder.save()

    exchanges = load_scenario(recorder.folder)
    replay = replay_ssh(exchanges)
    new = {"mac": pseudonym(MAC)}
    assert json.loads((await replay("whoami", new)).stdout) == {"stdout": 1, "path": "host-01"}
    listed = json.loads((await replay("list", new)).stdout)
    assert [sorted(item) for item in listed] == [["mac", "name"]] * len(names)
    assert not {item["name"] for item in listed} & set(names)
    uci = (await replay("uci", new)).stdout
    assert uci == "dhcp.lan.start='100'\ndhcp.@host[0].name='host-07'"
    assert set(json.loads((await replay("map", new)).stdout)) == {"host-09", "host-02"}
    async with httpx.AsyncClient(
        transport=ReplayTransport(exchanges), base_url="http://10.77.0.1"
    ) as client:
        answer = await client.get("/clients", params={"name": "host-10"})
        assert answer.json() == {"clients": {"host-02": {"name": "host-02"}}}


LEARN = [{"hostname": "officeprinter"}, {"hostname": "Office Printer"}, {"hostname": "a/b"}]


async def record_http(
    recorder: FixtureRecorder, answers: Mapping[str, Any], headers: Mapping[str, str] | None = None
) -> list[Path]:
    def web(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=answers[request.url.path], headers=headers)

    transport = RecordingTransport(httpx.MockTransport(web), recorder)
    async with httpx.AsyncClient(transport=transport, base_url="http://192.0.2.254") as client:
        for path in answers:
            await client.get(path)
    return recorder.save()


@pytest.mark.parametrize("routes", [(), ("/devices/{hostname}", "/devices/{hostname}/state")])
async def test_a_device_name_in_a_path_is_replaced(
    recorder: FixtureRecorder, routes: tuple[str, ...]
) -> None:
    recorder.sanitizer = sanitizer(recorder.redactor, layout=Layout(routes))
    # The path comes before the answer that shows what is a name.
    paths = ["/devices/officeprinter", "/devices/officeprinter/state", "/devices/Office Printer"]
    files = await record_http(recorder, {path: {} for path in paths} | {"/list": LEARN})
    assert [path.name for path in files[:3]] == [
        "001-get-host-01.json", "002-get-state.json", "003-get-host-02.json",
    ]  # fmt: skip
    for path in files:
        assert "printer" not in (path.name + path.read_text()).lower()
    assert json.loads(files[1].read_text())["request"]["path"] == "/devices/host-01/state"


async def test_only_a_declared_route_keeps_a_part_that_is_also_a_name(redactor: Redactor) -> None:
    def path_of(path: str, *routes: str) -> str:
        made = sanitizer(redactor, layout=Layout(routes))
        made.text(json.dumps([{"hostname": "devices"}, *LEARN]))
        exchange = Exchange("", {"method": "GET", "path": path, "headers": {}}, {})
        return str(made.exchange(exchange)[0].request["path"])

    route = "/devices/{hostname}"
    assert path_of("/devices/officeprinter") == "/host-01/host-02"
    assert path_of("/devices/officeprinter", route) == "/devices/host-02"
    assert path_of("/devices/devices", route) == "/devices/host-01"
    assert path_of("/devices/new-one", route) == "/devices/host-05"  # learned from the route
    assert path_of("/x/a/b", route) == "/x/host-04"  # a name with a slash
    assert path_of("/;stok=abc/{x}", "/;stok={stok}/{{x}}") == "/;stok=REDACTED/{x}"
    secret = f"/devices/{PHRASE.replace('/', '%2F')}"
    assert "staple" not in path_of(f"/devices/{PHRASE}", route)
    assert "staple" not in path_of(secret, route)


@pytest.mark.parametrize(
    ("path", "route", "expected"),
    [
        ("/;stok=opaque-session/admin", "/;stok={value}/admin", "/;stok=REDACTED/admin"),
        ("/;stok=v1-opaque-session/admin", "/;stok=v1-{value}/admin", "/;stok=REDACTED/admin"),
        ("/x;auth=opaque-session/admin", "/x;auth={value}/admin", "/x;auth=REDACTED/admin"),
        ("/Bearer opaque-session/admin", "/Bearer {value}/admin", "/Bearer REDACTED/admin"),
        ("/x;hostname=opaque-session", "/x;hostname={value}", "/x;hostname=host-01"),
        # A fixed part stays, even if it looks like an assignment.
        ("/token:refresh/opaque.x", "/token:refresh/{hostname}", "/token:refresh/host-01"),
    ],
)
async def test_the_name_in_a_route_does_not_decide_what_is_a_credential(
    recorder: FixtureRecorder, path: str, route: str, expected: str
) -> None:
    recorder.sanitizer = sanitizer(recorder.redactor, layout=Layout((route,)))
    (file,) = await record_http(recorder, {path: {}})
    assert json.loads(file.read_text())["request"]["path"] == expected
    assert "opaque" not in file.name + file.read_text()


@pytest.mark.parametrize("routes", [(), ("/devices/{hostname}",), ("/devices/{value}",)])
@pytest.mark.parametrize("name", ["tv", "7"])
async def test_a_short_device_name_in_a_path_is_replaced(
    recorder: FixtureRecorder, routes: tuple[str, ...], name: str
) -> None:
    recorder.sanitizer = sanitizer(recorder.redactor, layout=Layout(routes))
    (file,) = await record_http(recorder, {f"/devices/{name}": {"hostname": name}})
    saved = json.loads(file.read_text())
    assert file.name == "001-get-host-01.json"
    assert saved["meta"]["operation"] == "get-host-01"
    assert saved["request"]["path"] == "/devices/host-01"
    assert saved["response"]["json"] == {"hostname": "host-01"}


async def test_a_short_device_name_beside_a_registered_value_is_replaced(
    recorder: FixtureRecorder,
) -> None:
    recorder.redactor.register("deco/password", "late-secret-value")
    path = "/tv/late-secret-value/state"
    (file,) = await record_http(recorder, {path: {"hostname": "tv"}})
    assert json.loads(file.read_text())["request"]["path"] == "/host-01/REDACTED/state"


@pytest.mark.parametrize("routes", [(), ("/{a}/{b}/admin",), ("/{a}/x;auth={b}/admin",)])
@pytest.mark.parametrize("name", ["auth", "psk"])
@pytest.mark.parametrize("last", [False, True])
async def test_a_registered_value_in_a_path_does_not_hide_another_credential(
    recorder: FixtureRecorder, routes: tuple[str, ...], name: str, last: bool
) -> None:
    recorder.sanitizer = sanitizer(recorder.redactor, layout=Layout(routes))
    # The redactor must not find a secret name in the account, or it removes the rest by itself.
    recorder.redactor.register("router/host-key", "late-secret/value")  # which has a slash
    path = f"/late-secret/value/x;{name}=opaque-session" + ("" if last else "/admin")
    (file,) = await record_http(recorder, {path: {}})
    saved = json.loads(file.read_text())["request"]["path"]
    assert saved == f"/REDACTED/REDACTED/x;{name}=REDACTED" + ("" if last else "/admin")
    shown = file.name + file.read_text()
    assert "opaque" not in shown and "late-secret" not in shown


@pytest.mark.parametrize(
    ("path", "route", "expected"),
    [
        ("/SECRET/opaque-1", "/{a}/{b}/{auth}", "/REDACTED/REDACTED/REDACTED"),
        ("/SECRET/opaque-1", "/{a}/{b}/{psk}", "/REDACTED/REDACTED/REDACTED"),
        ("/opaque-1/SECRET/state", "/{auth}/{a}/{b}/state", "/REDACTED/REDACTED/REDACTED/state"),
        (
            "/SECRET/x/SECRET/opaque-1",
            "/{a}/{b}/x/{c}/{d}/{key}",
            "/REDACTED/REDACTED/x/REDACTED/REDACTED/REDACTED",
        ),
        # Both in one part.
        ("/x/opaque-1SECRET", "/x/{auth}/{a}", "/x/REDACTED/REDACTED"),
        ("/x/SECRETopaque-1", "/x/{a}/{auth}", "/x/REDACTED/REDACTED"),
        ("/x/opaque-1 other-secret", "/x/{auth}", "/x/REDACTED"),
        # What is done to one part must not leave the other half of the value.
        ("/SECRET/state", "/{b}/{a}/state", "/REDACTED/REDACTED/state"),
        ("/x;auth=SECRET/state", "/x;auth={a}/{b}/state", "/REDACTED/REDACTED/state"),
        ("/x;stok=opaque-1SECRET1/state", "/other", "/REDACTED/REDACTED/state"),
        # A registered value can also be in a fixed part.
        ("/other-secret/tv", "/other-secret/{hostname}", "/REDACTED/host-01"),
        ("/x;id=other-secret/tv", "/x;id={a}/{hostname}", "/x;id=REDACTED/host-01"),
    ],
)
async def test_a_route_and_registered_values_work_together(
    recorder: FixtureRecorder, path: str, route: str, expected: str
) -> None:
    recorder.sanitizer = sanitizer(recorder.redactor, layout=Layout((route,)))
    recorder.redactor.register("router/host-key", "late-secret/tail-value")
    recorder.redactor.register("router/other", "other-secret")
    (file,) = await record_http(recorder, {path.replace("SECRET", "late-secret/tail-value"): {}})
    assert json.loads(file.read_text())["request"]["path"] == expected
    shown = file.name + file.read_text()
    for real in ("opaque", "late-", "tail-", "other-"):
        assert real not in shown


@pytest.mark.parametrize(
    ("path", "route", "secret", "expected"),
    [
        # The registered value has the fixed "-" in it, so without it the route fits elsewhere.
        ("/opaque-session-latevalue", "/{auth}-{a}", "-latevalue", "/REDACTED"),
        ("/opaque-late-value", "/{auth}-{a}", "late-value", "/REDACTED"),
        ("/late-value-opaque-session", "/{a}-{auth}", "late-value", "/REDACTED"),
        ("/opaque.session-latevalue", "/{auth}-{a}", "session-late", "/REDACTED"),
        # Nothing is registered here, but the route fits in two ways.
        ("/one-opaque-session", "/{a}-{auth}", "late-value", "/REDACTED"),
        # Here everything is certain, and what is fixed stays.
        ("/v1.latevalue-opaque", "/v1.{a}-{auth}", "latevalue", "/v1.REDACTED-REDACTED"),
    ],
)
async def test_a_registered_value_does_not_move_the_values_of_a_route(
    recorder: FixtureRecorder, path: str, route: str, secret: str, expected: str
) -> None:
    recorder.sanitizer = sanitizer(recorder.redactor, layout=Layout((route,)))
    recorder.redactor.register("router/host-key", secret)
    (file,) = await record_http(recorder, {path: {}})
    assert json.loads(file.read_text())["request"]["path"] == expected
    shown = file.name + file.read_text()
    for real in ("opaque", "session", "late", "value"):
        assert real not in shown


async def test_a_name_that_a_route_does_not_tell_for_certain_is_refused(
    recorder: FixtureRecorder,
) -> None:
    recorder.sanitizer = sanitizer(recorder.redactor, layout=Layout(("/{hostname}-{a}",)))
    with pytest.raises(FixtureError, match="more than one way") as error:
        await record_http(recorder, {"/office-printer-1": {"note": "office"}})
    assert "office" not in str(error.value)
    assert not recorder.folder.exists()


@pytest.mark.parametrize(
    ("path", "route"),
    [
        ("/officeprinter;id=late-secret/tail-value", "/{hostname};id={a}/{b}"),
        ("/late-secret/tail-value;officeprinter", "/{a}/{b};{hostname}"),
        ("/x;host=officeprinter;id=late-secret/tail-value", "/x;host={a};id={b}/{c}"),
        ("/x;hostname=officeprinter;id=late-secret/tail-value", "/other"),
        # A part that goes because of a registered value in what is fixed.
        ("/other-secret;officeprinter", "/other-secret;{hostname}"),
    ],
)
async def test_a_name_is_learned_from_a_part_that_goes(
    recorder: FixtureRecorder, path: str, route: str
) -> None:
    recorder.sanitizer = sanitizer(recorder.redactor, layout=Layout((route,)))
    recorder.redactor.register("router/host-key", "late-secret/tail-value")
    recorder.redactor.register("router/other", "other-secret")
    answer = {"note": "officeprinter", "more": "late-secret and tail-value"}
    (file,) = await record_http(recorder, {path: answer})
    # Half of a registered value is no name, so it is not replaced as one.
    assert json.loads(file.read_text())["response"]["json"] == answer | {"note": "host-01"}
    assert "officeprinter" not in file.name + file.read_text()


@pytest.mark.parametrize(
    ("path", "route", "secret"),
    [
        ("/officeprinter;id=x/tail", "/{hostname};id={a}/{b}", "printer;id=x/tail"),
        ("/officeprinter;id=x", "/{hostname};id={a}", "printer;id=x"),
        ("/x/officeprinter", "/{a}/{hostname}", "x/office"),
        ("/x;host=officeprinter;id=x", "/x;host={a};id={b}", "printer;id=x"),
        ("/x;host=officeprinter;id=x", "/{a}", "printer;id=x"),
        ("/x;host=officeprinter;id=x/tail", "/other", "printer;id=x/tail"),
        ("/x;host='officeprinter';id=x", "/other", "printer';id=x"),
        ("/x;ssid=officeprinter;id=x-secret", "/other", "x-secret"),
        # The whole name is in the registered value, or the other way round.
        ("/officeprinter;id=x", "/{hostname};id={a}", "officeprinter;id=x"),
        ("/officeprinter/x", "/{hostname}/{a}", "officeprinter/x"),
        ("/officeprinter", "/{hostname}", "printer"),
    ],
)
async def test_a_name_that_shares_text_with_a_registered_value_is_refused(
    recorder: FixtureRecorder, path: str, route: str, secret: str
) -> None:
    recorder.sanitizer = sanitizer(recorder.redactor, layout=Layout((route,)))
    recorder.redactor.register("router/host-key", secret)
    with pytest.raises(FixtureError, match="overlap in a path") as error:
        await record_http(recorder, {path: {"note": "officeprinter"}})
    assert "office" not in str(error.value) and "printer" not in str(error.value)
    assert not recorder.folder.exists()


@pytest.mark.parametrize(
    ("path", "route"), [("/x-secret", "/{hostname}"), ("/x;host='x-secret'", "/other")]
)
async def test_a_name_that_is_a_registered_value_goes(
    recorder: FixtureRecorder, path: str, route: str
) -> None:
    recorder.sanitizer = sanitizer(recorder.redactor, layout=Layout((route,)))
    recorder.redactor.register("router/host-key", "x-secret")
    (file,) = await record_http(recorder, {path: {"note": "x-secret"}})
    assert "x-secret" not in file.name + file.read_text()


@pytest.mark.parametrize(
    ("path", "route", "expected"),
    [
        ("/SECRET;id=office/printer", "/other", "/REDACTED/REDACTED/REDACTED"),
        ("/office/printer;id=SECRET", "/other", "/REDACTED/REDACTED/REDACTED"),
        # The first name takes the part in which the second one begins.
        ("/SECRET;office/printer;den/lamp/on", "/other", "/REDACTED/REDACTED/REDACTED/REDACTED/on"),
        ("/late-secret/on/office/printer", "/other", "/late-secret/on/host-01"),
        # The registered value has a part of the name in it, or the names have one in common.
        ("/office/printer;key-1/on", "/other", "/REDACTED/REDACTED/on"),
        ("/den/office/printer", "/other", "/REDACTED/REDACTED/REDACTED"),
        # A route says which words are fixed, and not that a value is no name.
        ("/x/office/printer", "/x/{a}/{b}", "/x/REDACTED/REDACTED"),
        ("/office/printer", "/office/printer", "/office/printer"),
    ],
)
async def test_no_part_of_a_name_with_a_slash_is_left(
    recorder: FixtureRecorder, path: str, route: str, expected: str
) -> None:
    recorder.sanitizer = sanitizer(recorder.redactor, layout=Layout((route,)))
    recorder.redactor.register("router/host-key", "late-secret/tail-value")
    recorder.redactor.register("router/other", "printer;key-1")
    names = ["office/printer", "den/lamp", "den/office"]
    path = path.replace("SECRET", "late-secret/tail-value")
    (file,) = await record_http(recorder, {path: [{"hostname": name} for name in names]})
    saved = json.loads(file.read_text())
    assert saved["request"]["path"] == expected
    assert [item["hostname"] for item in saved["response"]["json"]] == [
        "host-01", "host-02", "host-03",
    ]  # fmt: skip
    if "office" not in expected:
        for real in ("office", "printer", "den", "lamp"):
            assert real not in file.name + file.read_text()
    async with httpx.AsyncClient(
        transport=ReplayTransport(load_scenario(recorder.folder)), base_url="http://10.77.0.1"
    ) as client:
        assert (await client.get(expected.replace("REDACTED", "fake"))).status_code == 200


async def test_an_address_in_a_part_that_goes_is_known_but_not_listed(
    recorder: FixtureRecorder,
) -> None:
    layout = Layout(("/{mac};id={a}/{b}",))
    recorder.sanitizer = sanitizer(recorder.redactor, layout=layout)
    recorder.redactor.register("router/host-key", "late-secret/tail-value")
    bare = MAC.replace(":", "")
    paths = {f"/{MAC};id=late-secret/tail-value": {}, "/list": {"note": bare}}
    first, second = await record_http(recorder, paths)
    assert "macs" not in json.loads(first.read_text())["meta"]
    assert bare not in second.read_text()


@pytest.mark.parametrize("routes", [(), ("/{a}/{b}/{auth}",)])
async def test_a_path_with_a_slash_in_a_registered_value_is_replayed(
    recorder: FixtureRecorder, routes: tuple[str, ...]
) -> None:
    recorder.sanitizer = sanitizer(recorder.redactor, layout=Layout(routes))
    recorder.redactor.register("router/host-key", "late-secret/tail-value")
    last = "opaque-1" if routes else "state"
    await record_http(recorder, {f"/late-secret/tail-value/{last}": {"up": 1}})
    transport = ReplayTransport(load_scenario(recorder.folder))
    async with httpx.AsyncClient(transport=transport, base_url="http://10.77.0.1") as client:
        sent = "another-session" if routes else "state"
        assert (await client.get(f"/fake/value/{sent}")).json() == {"up": 1}
        with pytest.raises(FixtureError):
            await client.get(f"/fake/{sent}")


async def test_a_number_that_is_also_a_name_can_be_declared_as_an_index(
    recorder: FixtureRecorder,
) -> None:
    layout = Layout(("/state",), fields=frozenset({"7"}))
    recorder.sanitizer = sanitizer(recorder.redactor, layout=layout)
    files = await record_http(recorder, {"/state": {"7": {"up": 1}}, "/list": [{"hostname": "7"}]})
    assert json.loads(files[0].read_text())["response"]["json"] == {"7": {"up": 1}}


@pytest.mark.parametrize("part", ["query", "form", "json"])
def test_a_numeric_name_as_a_key_of_a_request_is_refused(redactor: Redactor, part: str) -> None:
    made = sanitizer(redactor)
    made.text(json.dumps({"hostname": "7"}))
    request = {"method": "POST", "path": "/", "headers": {}, part: {"7": "x"}}
    with pytest.raises(FixtureError, match="LAYOUT"):
        made.exchange(Exchange("", request, {}))


def test_a_short_device_name_is_replaced_as_a_whole_value_only(redactor: Redactor) -> None:
    data = {"hostname": "tv", "selected": "tv", "note": "a tv set", "client_id": "1", "on": "1"}
    assert clean(data, redactor) == {
        "hostname": "host-01", "selected": "host-01", "note": "a tv set", "client_id": "id-1",
        "on": "1",
    }  # fmt: skip
    with pytest.raises(FixtureError, match="LAYOUT"):
        clean([{"hostname": "tv"}, {"tv": {"up": 1}}], redactor)


@pytest.mark.parametrize("device", ["server", "interface", "clients", "version"])
@pytest.mark.parametrize("nested", ["object", "list"])
def test_a_device_in_a_map_is_no_context_for_what_is_under_it(
    redactor: Redactor, device: str, nested: str
) -> None:
    item: Any = {"hostname": "officeprinter", "up": {"count": 1}}
    data = {"neighbors": {device: [item] if nested == "list" else item}}
    made = sanitizer(redactor, layout=Layout(maps_by_name=frozenset({"neighbors"})))
    exchange = Exchange("x", {"command": "x", "params": {}}, {"json": data})
    new: Any = {"hostname": "host-02", "up": {"count": 1}}
    assert made.exchange(exchange)[0].response["json"] == {
        "neighbors": {"host-01": [new] if nested == "list" else new}
    }


def test_a_secret_name_in_a_map_still_hides_its_value(redactor: Redactor) -> None:
    made = sanitizer(redactor, layout=Layout(maps_by_name=frozenset({"neighbors"})))
    data = {"neighbors": {"password": "plain", "token": {"a": "plain"}}}
    exchange = Exchange("x", {"command": "x", "params": {}}, {"json": data})
    assert "plain" not in json.dumps(made.exchange(exchange)[0].response)


async def test_a_map_as_the_whole_answer_leaves_the_request_alone(
    recorder: FixtureRecorder,
) -> None:
    layout = Layout(("/lookup",), maps_by_name=frozenset({"/lookup"}))
    recorder.sanitizer = sanitizer(recorder.redactor, layout=layout)
    network = httpx.MockTransport(
        lambda _: httpx.Response(200, json={"officeprinter": {"up": True}})
    )
    async with httpx.AsyncClient(transport=RecordingTransport(network, recorder)) as client:
        await client.post("http://192.0.2.254/lookup", json={"method": "list"})
    recorder.save()
    replay = ReplayTransport(load_scenario(recorder.folder))
    async with httpx.AsyncClient(transport=replay) as client:
        answer = await client.post("http://10.77.0.1/lookup", json={"method": "list"})
    assert answer.json() == {"host-01": {"up": True}}


@pytest.mark.parametrize(
    ("output", "expected"),
    [
        (
            "wireless.x.key='first\nremaining-secret'\n{\"up\":true}",
            "wireless.x.key='REDACTED'\n{\"up\":true}",
        ),
        (
            '{"up":true}\nwireless.x.key=\'first\n{"remaining-secret":1}\nmore\' x=1\n[1]\n',
            "{\"up\":true}\nwireless.x.key='REDACTED' x=1\n[1]\n",
        ),
        ("[1]\nwireless.x.key='first\n{}\nremaining-secret", "[1]\nwireless.x.key=REDACTED"),
        (
            '{"key":"first"}\na.name=\'My\nremaining-secret\'\n\n{"mac":1}',
            '{"key":"REDACTED"}\na.name=\'host-01\'\n\n{"mac":1}',
        ),
        ("note\n{}\nmulti\n[2]\nline", "note\n{}\nREDACTED\nline"),
    ],
)
async def test_json_beside_a_quoted_value_of_several_lines(
    recorder: FixtureRecorder, output: str, expected: str
) -> None:
    recorder.redactor.register("router/other", "multi\n[2]")

    async def device(command: str, params: Mapping[str, str]) -> SshResult:
        return SshResult(0, output)

    await recording_ssh(device, recorder)("show", {})
    (path,) = recorder.save()
    assert json.loads(path.read_text())["response"]["stdout"] == expected
    assert "remaining" not in path.read_text() and "first" not in path.read_text()


def test_mixed_output_takes_linear_time(redactor: Redactor) -> None:
    def seconds(count: int) -> float:
        text = "a.b='x' c=\"y\" name='z'\n{\"up\":1}\n" * count
        start = time.process_time()
        assert sanitizer(redactor).text(text).count('{"up":1}') == count
        return time.process_time() - start

    # A busy computer slows all of them, so only the growth counts: 8 if linear, 64 if quadratic.
    before, large, after = seconds(1000), seconds(8000), seconds(1000)
    assert large / max(before, after) < 24


async def test_protocol_names_with_a_hyphen_survive(recorder: FixtureRecorder) -> None:
    recorder.sanitizer = sanitizer(
        recorder.redactor, layout=Layout(fields=frozenset({"device-status"}))
    )
    named = [{"hostname": name} for name in ("content-type", "device-status", "x-model")]
    answers = {"/list": named, "/state": {"device-status": "device-status"}}
    await record_http(recorder, answers, {"X-Model": "x-model"})
    transport = ReplayTransport(load_scenario(recorder.folder))
    async with httpx.AsyncClient(transport=transport, base_url="http://10.77.0.1") as client:
        answer = await client.get("/state")
    assert answer.headers["content-type"] == "application/json"
    assert answer.headers["x-model"] == "host-03"
    assert answer.json() == {"device-status": "host-02"}


@pytest.mark.parametrize("name", ["device-status", "officeprinter", "kens-tv.lan", "tv", "7", "42"])
async def test_a_key_that_could_be_a_device_is_refused_until_it_is_declared(
    recorder: FixtureRecorder, name: str
) -> None:
    answers = {"/state": {name: {"up": 1}}, "/list": [{"hostname": name}]}
    with pytest.raises(FixtureError, match="LAYOUT") as caught:
        await record_http(recorder, answers)
    assert name not in str(caught.value)
    assert not recorder.folder.exists()

    layout = Layout(("/state",), maps_by_name=frozenset({"/state"}))
    recorder.sanitizer = sanitizer(recorder.redactor, layout=layout)
    recorder.exchanges.clear()
    files = await record_http(recorder, answers)
    assert json.loads(files[0].read_text())["response"]["json"] == {"host-01": {"up": 1}}


async def test_a_form_in_an_answer_is_replayed(recorder: FixtureRecorder) -> None:
    form = "application/x-www-form-urlencoded"
    body = f"state=on+line%26&count=2&empty=&mac={quote(MAC)}&password=x"

    def device(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=body, headers={"Content-Type": form})

    transport = RecordingTransport(httpx.MockTransport(device), recorder)
    async with httpx.AsyncClient(transport=transport) as client:
        await client.get("http://192.0.2.254/state")
    recorder.save()
    replay = ReplayTransport(load_scenario(recorder.folder))
    async with httpx.AsyncClient(transport=replay) as client:
        answer = await client.get("http://10.77.0.1/state")
    assert answer.headers["content-type"] == form
    assert parse_qsl(answer.text, keep_blank_values=True) == [
        ("state", "on line&"), ("count", "2"), ("empty", ""), ("mac", pseudonym(MAC)),
        ("password", "REDACTED"),
    ]  # fmt: skip


def test_a_registered_value_that_only_the_whole_file_shows_stops_it(
    recorder: FixtureRecorder, redactor: Redactor
) -> None:
    redactor.register("deco/password", '"stdout": "a')
    recorder.add(Exchange("x", {"command": "x", "params": {}}, {"stdout": "a"}))
    with pytest.raises(FixtureError, match="registered secret"):
        recorder.save()
    assert not recorder.root.exists()


def test_a_scenario_is_never_overwritten(recorder: FixtureRecorder) -> None:
    with pytest.raises(FixtureError, match="nothing was recorded"):
        recorder.save()
    recorder.add(Exchange("x", {"command": "x", "params": {}}, {"stdout": "a"}))
    recorder.save()
    with pytest.raises(FixtureError, match="exists already"):
        recorder.save()


@pytest.mark.parametrize("content", [b"\xff\x00\x80", b"a=1&a=2"])
async def test_a_body_that_cannot_be_sanitized_is_refused(
    recorder: FixtureRecorder, content: bytes
) -> None:
    transport = RecordingTransport(httpx.MockTransport(lambda _: httpx.Response(200)), recorder)
    async with httpx.AsyncClient(transport=transport) as client:
        with pytest.raises(FixtureError):
            await client.post(
                "http://192.0.2.1/x",
                content=content,
                headers={"Content-Type": "application/x-www-form-urlencoded"},
            )
    assert recorder.exchanges == []


@pytest.mark.parametrize("name", ["../x", "", "a/b", "A b"])
def test_names_cannot_leave_the_folder(recorder: FixtureRecorder, name: str) -> None:
    with pytest.raises(FixtureError):
        FixtureRecorder(
            recorder.root, "router", name, recorder.sanitizer, recorder.redactor, recorder.scan, "2"
        )


# The command line.


@pytest.mark.parametrize("variable", ["CI", "GITHUB_ACTIONS"])
def test_recording_is_refused_in_ci(
    tools: dict[str, ModuleType],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    variable: str,
) -> None:
    record = tools["record"]
    monkeypatch.setattr(record, "record", None)  # must not be reached
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.delenv("CI", raising=False)
    monkeypatch.setenv(variable, "true")
    assert record.main(["router", "--scenario", "probe"]) == 2
    assert "never recorded in CI" in capsys.readouterr().err


def test_recording_is_refused_away_from_the_mac(tools: dict[str, ModuleType]) -> None:
    refusal = tools["record"].refusal
    assert "Mac" in refusal({}, "linux")
    assert refusal({"CI": "false"}, "darwin") is None


class ProbeAdapter:
    name = "deco"

    async def start(self, ctx: Any) -> None:
        self.ctx = ctx

    async def stop(self) -> None: ...

    async def login(self) -> None:
        password = await self.ctx.secret("password")
        await self.ctx.http.post("http://192.0.2.9/login", json={"password": password})

    async def probe(self) -> None:
        await self.ctx.ensure_login()
        await self.ctx.http.get("http://192.0.2.9/nodes")


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    module = ModuleType("planted_deco.adapter")
    module.create = lambda build: ProbeAdapter()  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "planted_deco", ModuleType("planted_deco"))
    monkeypatch.setitem(sys.modules, "planted_deco.adapter", module)
    folder = tmp_path / "hs"
    for name in ("data", "run"):
        (folder / name).mkdir(parents=True)
    with closing(open_read_write(folder / "data/homesentinel.db")) as conn:
        migrate(conn, tmp_path / "backups")
    (folder / "settings.toml").write_text(
        '[site]\nsubnet = "192.0.2.0/24"\n[router]\nhost = "192.0.2.254"\n'
        '[deco]\nlocal_endpoint = "http://192.0.2.9"\nlogin_budget_per_hour = 1\n'
    )
    return {"HOME": str(tmp_path), "HS_HOME": str(folder)}


async def test_the_recorder_shares_the_login_budget_of_the_service(
    tools: dict[str, ModuleType], home: dict[str, str], tmp_path: Path
) -> None:
    contacts: list[str] = []

    def device(request: httpx.Request) -> httpx.Response:
        contacts.append(request.url.path)
        return httpx.Response(200, json={"nodes": [{"mac": MAC, "nickname": "Attic"}]})

    async def record(scenario: str, root: str) -> list[Path]:
        redactor = Redactor()
        files: list[Path] = await tools["record"].record(
            "deco",
            scenario,
            environ=home,
            redactor=redactor,
            secrets=MemorySecretStore({"deco/password": PHRASE}, on_read=redactor.register),
            root=tmp_path / root,
            entries=[AdapterEntry("deco", "planted_deco", "deco", ("password",))],
            network=lambda: httpx.MockTransport(device),
        )
        return files

    refused = tools["record"].RecordingError
    lock = InstanceLock(lock_path(Path(home["HS_HOME"])))
    lock.acquire()
    with pytest.raises(refused, match="stop it first"):
        await record("probe", "one")
    lock.release()
    with pytest.raises(refused, match="only these scenarios: probe"):
        await record("other", "one")
    assert contacts == []

    files = await record("probe", "one/fixtures")
    assert [path.name for path in files] == ["001-post-login.json", "002-get-nodes.json"]
    text = "".join(path.read_text() for path in files)
    assert PHRASE not in text and MAC not in text and "Attic" not in text
    assert tools["scan"].scan_path(tmp_path / "one") == (2, [])

    with pytest.raises(Exception, match="budget"):
        await record("probe", "two")
    assert contacts == ["/login", "/nodes"]
    assert not (tmp_path / "two").exists()


@pytest.mark.parametrize("mode", ["shadow", "primary"])
async def test_a_scenario_that_writes_needs_primary_mode(
    tools: dict[str, ModuleType], home: dict[str, str], tmp_path: Path, mode: str
) -> None:
    contacts: list[str] = []

    def device(request: httpx.Request) -> httpx.Response:
        contacts.append(request.method)
        return httpx.Response(200, json={})

    async def change(adapter: Any) -> None:
        contacts.append("callback")
        await adapter.ctx.http.put("http://192.0.2.9/reservation", json={"mac": MAC})

    module = sys.modules["planted_deco.adapter"]
    module.RECORDINGS = {  # type: ignore[attr-defined]
        "change": Recording(change, "write"),
        "undeclared": change,
    }
    built: list[object] = []
    module.create = lambda build: built.append(build) or ProbeAdapter()  # type: ignore[attr-defined]

    async def record(scenario: str, **entry: Any) -> list[Path]:
        files: list[Path] = await tools["record"].record(
            "deco",
            scenario,
            environ=home,
            redactor=Redactor(),
            secrets=MemorySecretStore({"deco/password": PHRASE}),
            root=tmp_path / "fixtures",
            entries=[AdapterEntry("deco", "planted_deco", "deco", **entry)],
            network=lambda: httpx.MockTransport(device),
        )
        return files

    with closing(open_read_write(Path(home["HS_HOME"]) / "data/homesentinel.db")) as conn:
        conn.execute(
            "INSERT INTO settings (key, value_json, updated_at, updated_by) VALUES (?, ?, 1, 'x')",
            ("runtime.mode", json.dumps(mode)),
        )
    refused = tools["record"].RecordingError
    with pytest.raises(refused, match="reads or writes"):
        await record("undeclared")
    if mode == "shadow":
        with pytest.raises(refused, match="no scenario that writes"):
            await record("change")
        with pytest.raises(refused, match="not be contacted"):
            await record("probe", primary_only=True)
        assert contacts == [] and built == []
    else:
        assert [path.name for path in await record("change")] == ["001-put-reservation.json"]
        assert contacts == ["callback", "PUT"]


def test_the_command_logs_without_a_traceback_or_a_secret(
    tools: dict[str, ModuleType],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    async def record(*arguments: Any, redactor: Redactor, **more: Any) -> list[Path]:
        redactor.register("deco/password", PHRASE)
        logging.getLogger("homesentinel.x").error("failed %s", PHRASE, exc_info=ValueError(PHRASE))
        raise RuntimeError(PHRASE)

    logger = logging.getLogger("homesentinel")
    monkeypatch.setattr(logger, "handlers", [])
    monkeypatch.setattr(tools["record"], "record", record)
    monkeypatch.setattr(tools["record"], "refusal", lambda *_: None)
    assert tools["record"].main(["deco", "--scenario", "probe"]) == 1
    shown = capsys.readouterr().err
    assert "failed" in shown and "RuntimeError" in shown
    assert PHRASE not in shown and "Traceback" not in shown


def test_no_other_handler_gets_a_record_of_the_command(
    tools: dict[str, ModuleType],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    names = ("homesentinel", "homesentinel.x", "library.x")

    async def record(*arguments: Any, redactor: Redactor, **more: Any) -> list[Path]:
        redactor.register("deco/password", PHRASE)
        for name in names:
            logging.getLogger(name).error("failed %s", PHRASE, exc_info=ValueError(PHRASE))
        return []

    monkeypatch.setattr(tools["record"], "record", record)
    monkeypatch.setattr(tools["record"], "refusal", lambda *_: None)
    raw = io.StringIO()
    loggers = [logging.getLogger(), *map(logging.getLogger, names)]
    for logger in loggers:
        monkeypatch.setattr(logger, "handlers", [*logger.handlers, logging.StreamHandler(raw)])
        monkeypatch.setattr(logger, "propagate", False)
        monkeypatch.setattr(logger, "level", logging.CRITICAL)

    def state() -> list[object]:
        return [(item.handlers[:], item.level, item.propagate) for item in loggers]

    before = state()
    assert tools["record"].main(["deco", "--scenario", "probe"]) == 0
    shown = capsys.readouterr().err
    assert shown.count("failed") == len(names)
    assert PHRASE not in shown and "Traceback" not in shown
    assert raw.getvalue() == ""
    assert state() == before
