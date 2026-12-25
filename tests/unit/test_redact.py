"""AT-PLAT-55: every secret shape through every sink, and what must survive redaction."""

import json
import re
import threading
import time
from base64 import b64encode, urlsafe_b64encode
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import quote, quote_plus

import pytest

from homesentinel.secrets.memory import MemorySecretStore
from homesentinel.secrets.names import KEYCHAIN_ITEMS
from homesentinel.secrets.redact import MAX_ERROR_LENGTH, SINKS, Redactor, is_secret_name

# With characters that each encoding writes in its own way, and bytes that give "+" and "/".
VALUE = "HSCANARY ü/+&=?'\"\\~>>>???-7f3a"
COOKIE = "device=HSCANARYcookie1; Path=/interface/home; id=short; other=HSCANARY%2Fcookie2"


def armor(word: str, kind: str = "") -> str:
    """Return a header or footer line of a key file.

    It is put together here, so that no secret scanner takes this file for one with a key in it.
    """
    return "-----" + " ".join(filter(None, [word, kind, "PRIVATE", "KEY"])) + "-----"


def fake_key(kind: str) -> str:
    body = "HSCANARY not a key\n" * 2
    return f"{armor('BEGIN', kind)}\n{body}{armor('END', kind)}"


PRIVATE_KEY = fake_key("OPENSSH")


def redactor_with(**values: str) -> Redactor:
    redactor = Redactor()
    for field, value in values.items():
        redactor.register(f"router/{field}", value)
    return redactor


DATA = VALUE.encode()
REGISTERED = {
    "plain": VALUE,
    "base64": b64encode(DATA).decode(),
    "base64 without padding": b64encode(DATA).decode().rstrip("="),
    "url-safe base64": urlsafe_b64encode(DATA).decode(),
    "percent-encoded base64": quote(b64encode(DATA).decode(), safe=""),
    "percent-encoded": quote(VALUE, safe=""),
    "percent-encoded path": quote(VALUE),
    "percent-encoded form": quote_plus(VALUE),
    "percent-encoded in lower case": re.sub("%..", lambda m: m[0].lower(), quote(VALUE, safe="")),
    "hex": DATA.hex(),
    "upper case hex": DATA.hex().upper(),
    "json": json.dumps(VALUE)[1:-1],
    "json with unicode": json.dumps(VALUE, ensure_ascii=False)[1:-1],
    "repr": repr(VALUE)[1:-1],
    "repr of bytes": repr(DATA)[2:-1],
    "cookie string": COOKIE,
    "first cookie part": "HSCANARYcookie1",
    "encoded cookie part": "HSCANARY%2Fcookie2",
    "decoded cookie part": "HSCANARY/cookie2",
    "hex of a cookie part": b"HSCANARYcookie1".hex(),
}

# Never registered: only the name or the shape gives them away.
SHAPES = {
    "bearer": "sent Bearer HSCANARY.a-b_c/d+e== to it",
    "bearer in lower case": "authorization failed for bearer HSCANARYx",
    "basic": f"sent Basic {b64encode(b'HSCANARY:x').decode()} to it",
    "authorization header": "Authorization: Custom HSCANARY HSCANARY2\r\nHost: x",
    "cookie header": "Cookie: a=HSCANARY1; b=HSCANARY2",
    "set-cookie header": "Set-Cookie: a=HSCANARY1; Path=/; HttpOnly",
    "cookie object": "<Cookie lang=HSCANARY for router.test/>",
    "stok in a path": "GET /cgi-bin/luci/;stok=HSCANARY/admin/x?form=login",
    "stok in a query": "http://router.test/?a=1&stok=HSCANARY&b=2",
    "sysauth": "sysauth_http=HSCANARY; path=/",
    "encoded query": "next=%2Fx%3Ftoken%3DHSCANARY",
    "bracket name": "user[password]=HSCANARY&x=1",
    "python repr": str({"password": "HSCANARY it's", "x": 1}),
    "json text": json.dumps({"token": 'HSCANARY " HSCANARY2', "x": 1}),
    "json in json": json.dumps(json.dumps({"token": 'HSCANARY " HSCANARY2', "x": 1})),
    "json list": json.dumps({"tokens": ["HSCANARY1", ["HSCANARY2 ]"]], "x": 1}, indent=1),
    "open bracket": "session: {'a': 'HSCANARY1', 'b': 'HSCANARY2'",
    "open quote": "password='HSCANARY1 HSCANARY2",
    "header pairs": str([(b"cookie", b"a=HSCANARY"), ("X-Csrf", "HSCANARY")]),
    "ssh key": f"key {PRIVATE_KEY} end",
    "cut ssh key": PRIVATE_KEY[:80],
    "ssh key in json": json.dumps({"x": PRIVATE_KEY}),
    "rsa key": fake_key("RSA"),
    "bearer under a key": "access_token=Bearer HSCANARY123",
    "basic under a key": "token: basic HSCANARY123 and more",
    "schemes under a key": "token=Bearer Bearer HSCANARY123",
    "quoted after a scheme": 'token=Bearer "HSCANARY1 HSCANARY2"',
    "digest under a key": 'token=Digest username="HSCANARY1", response="HSCANARY2"',
    "scheme in json": json.dumps({"access_token": "Bearer HSCANARY123"}),
    "encoded name": "https://router.test/?pass%77ord=HSCANARY123&x=1",
    "encoded underscore": "a=1&api%5Fkey=HSCANARY123",
    "encoded name in lower case": "a=1&api%5fkey=HSCANARY123",
    "encoded first letter": "?%70%61ssword=HSCANARY123",
    "name encoded twice": "?pass%2577ord%253DHSCANARY123",
    "encoded brackets": "user%5Bpassword%5D=HSCANARY123",
    "encoded nested query": "next=%2Fx%3Fa%3D1%26t%6Fken%3DHSCANARY123",
    "encoded cookie name": "co%6Fkie: a=HSCANARY1; b=HSCANARY2",
    **{
        f"parameter name with {mark}": f"https://router.test/?password{mark}hint=HSCANARY123&x=1"
        for mark in (
            *(f"%{code:02X}" for code in (0, *range(0x20, 0x30), *range(0x3A, 0x41), 0x5B, 0x5D)),
            *("%7B", "%7e", "%C3%BC", "%2520", "%", *"+/!*'(),;:@$~?[]|."),
        )
    },
    **{
        f"exempt name before {mark} in {start!r}": f"{start}ssid{mark}hint=HSCANARY123&x=1"
        for mark in ("%3A", "%3a", "%3D", "%253A", "%253D", ":")
        for start in ("https://router.test/?", "/x?a=1&", "")
    },
    **{
        f"{key} in {quote_mark} after {start}{mark}": (
            f"{start}{mark}{key}{quote_mark}HSCANARY1 HSCANARY2{quote_mark}"
        )
        for start in ("token=abc", "token=abc;Bearer first", "token: abc", "/?token+x=abc")
        for mark in ",;"
        for key in ("password=", "password:", "password%20hint=")
        for quote_mark in ('"', "'", '\\"')
    },
    "bracket after a value": "token=abc;pins=[HSCANARY1, HSCANARY2]",
    "assignment after a bracket": 'token=[abc],password="HSCANARY1 HSCANARY2"',
    **{
        f"value with {mark} at {start!r}": f"{start}abc{mark}HSCANARY123{end}"
        for mark in (*"'!$()*+,;:@/?[]~|\\#=", "','", "'),", "%27", "%26")
        for start in ("https://router.test/?password%20hint=", "/x?a=it's&pin=", "password=")
        for end in ("&x=1", "")
    },
    **{
        f"escaped apostrophe, {rest}{end} in {start}": f"{start}abc\\'{rest}{end}"
        for start in (
            "url='https://router.test/?password=",
            "'/?a=1&token=",
            "'token=",
            "'token: ",
            "b'/?password%20hint=",
        )
        for rest in ("HSCANARY123", "HSCANARY1\\'HSCANARY2", ",HSCANARY123")
        for end in ("&x=1'", "'", "")
    },
    "repr with both quotes": repr({"u": "https://router.test/?password=abc'HSCANARY1\"&x=1"}),
    "repr of a repr": repr(repr({"u": "/?password=abc'HSCANARY1\"&x=1", "b": 'c"'})),
    "repr of an object": repr(SimpleNamespace(url="/?token=abc'HSCANARY1&x=1", text="\"'")),
    "exception with both quotes": repr(ValueError('GET "/" /?token=abc\'HSCANARY1&x=1')),
    **{
        f"{key}{quote_mark} with an ampersand after {start} before {end!r}": (
            f"{start}{key}{quote_mark}first&HSCANARY1 &HSCANARY2{quote_mark}{end}"
        )
        for start in ("/?token=abc;", "/?token=abc,", "/?a=1&token=abc;", "/?", "token=abc;", "")
        for key in ("password=", "password%20hint=")
        for quote_mark in ('"', "'", '\\"', "\\'")
        for end in ("", "&x=1")
    },
    **{
        f"{value} in a quoted url": repr({"u": f"/?a=1&token={value}", "x": 1})
        for value in ("(abc)HSCANARY1", "[abc]|HSCANARY1", "None]HSCANARY1", "null;HSCANARY1")
    },
    **{
        f"chain of {len(keys)} with {quote_mark} and {gap!r} after {start}": start
        + mark.join(
            f"{key}{quote_mark}HSCANARY{index}{gap}HSCANARY{index}{quote_mark}"
            for index, key in enumerate(keys)
        )
        for start, mark in (
            ("/?token=a;", ";"),
            ("/?token=a,", ","),
            ("/?", ";"),
            ("token=a;", ";"),
        )
        for keys in (
            ("password=", "pin="),
            ("password=", "pin=", "secret="),
            ("password=", "x+pin=", "secret:", "sid=", "token="),
        )
        for quote_mark in ("'", '"', "\\'", '\\"')
        for gap in ("&", " ", "&x=1&pin=")
    },
    "assignment in a quoted value": "secret:'x=1;HSCANARY1'; sid: '&HSCANARY2'",
    "assignment in an escaped quoted value": r"/?sid:\'x=1;HSCANARY1\',pin: \'&HSCANARY2\'",
    "secret name in a quoted value": r"sid: \'pin=;HSCANARY1\'; sid: \'x&HSCANARY2\'",
    "secret name in a quoted value before &": "sid: 'a pin=;HSCANARY1'&sid: 'x&HSCANARY2'",
    "secret name in a quoted value before a key": (
        r"/?sid: \'pin=;HSCANARY1\',x+pin=" + '"HSCANARY2"&' + r"secret:\'a&HSCANARY3\'"
    ),
    "secret path before a colon": "/?token/x:'a=HSCANARY1&x=1",
    **{
        f"parameter name with a colon and {quote_mark}, {value} after {start!r}": (
            f"{start}{colon}{quote_mark}hint{equals}{value}{end}"
        )
        for start in ("/?token", "/x?a=1&token", "a=1&token", "token", "/?my+pin/x")
        for colon in (":", "%3A:")
        for quote_mark in ("'", "\\'", "b'")
        for equals in ("=", "%3D")
        for value in ("abc'HSCANARY123", "abc\\'HSCANARY123", "a'b'HSCANARY123", "'HSCANARY123")
        for end in (" status=200", "&x=1", "")
    },
    "comma after a quote in a query value": "/?token:'hint=abc',HSCANARY123 status=200",
    "comma after a quote in a later value": "a=1&token:'hint=abc',HSCANARY123 status=200",
    "bracket before a quote in a later name": "a=1&token[:'=abc',HSCANARY123 status=200",
    "secret parameter in a string after a space": "token: 'pin=abc'HSCANARY123 status=200",
    "two quoted parts in a name": "/?pin:'token:'hint=HSCANARY123 status=200",
    "quote from an earlier parameter": "/?pin:'x&token:'hint=HSCANARY123 status=200",
    "string after an exception name": "SessionExpired: '/my/pin+hint=HSCANARY123' status=200",
    "ampersand in an open quote": "/?token=abc;password='first&HSCANARY123",
    "text after a quoted value": "/?token=abc;password='a&b'HSCANARY123&x=1",
    "text after a quoted query value": "/?password='a&b',HSCANARY123&x=1",
    "query value in apostrophes": "/?password='abc'HSCANARY123&x=1",
    "query value in brackets": "/?password=(abc)HSCANARY123&x=1",
    "nested query value with an apostrophe": "next=%2Fx%3Ftoken%3Dabc'HSCANARY123",
    "text value with an apostrophe": "password: abc'HSCANARY123",
    "compact repr": "{'u':'/?token=x','password':'HSCANARY1 HSCANARY2'}",
    "compact repr after a space": "'GET /?token=x','password':'HSCANARY1 HSCANARY2'",
    "encoded slash in a name": "?token%2Fvalue=HSCANARY123",
    "form with a space in the name": "password+hint=HSCANARY123&x=1",
    "later parameter": "a=1&my+token/value=HSCANARY123",
    "exempt name with more": "?ssid%20hint=HSCANARY123",
    "index after a name": "filter[token][0]=HSCANARY123",
    "encoded query with a slash": "next=%2Fx%3Ftoken/value%3DHSCANARY123",
    "encoded query with a space": "next=%2Fx%3Fpassword%2520hint%3DHSCANARY123",
    "encoded json": "q=%7B%22password%22%3A%22HSCANARY123%22%7D",
    "encoded space in a json name": '{"password%20hint": "HSCANARY123"}',
    **{
        f"{scheme} after {mark!r}": f"token=abc{mark}{scheme} HSCANARY123"
        for mark in (",", ";", "|", "%3B")
        for scheme in ("Bearer", "bearer", "Basic", "basic", "Negotiate")
    },
    "scheme in a query value": "https://router.test/?token+x=abc;Bearer HSCANARY123",
    "two schemes after a value": "token=abc;Bearer HSCANARY1,Basic HSCANARY2",
    "quoted credential after a value": 'token=abc;Bearer "HSCANARY1 HSCANARY2"',
    "digest after a value": 'token=abc,Digest username="HSCANARY1", response="HSCANARY2"',
    "cookie object after a value": "token=abc;<Cookie lang=HSCANARY for router.test/>",
    "cookie header after a value": "token=abc;Cookie: a=HSCANARY1; b=HSCANARY2",
    "key after a value": "token=abc,password: HSCANARY123",
    "spaced key after a value": "token=abc;password = HSCANARY123",
    "prefix of an exempt name": "password.ssid=HSCANARY123",
    "exception name as a parameter": "a=1&TokenError=HSCANARY123",
    "exception name in json": json.dumps({"TokenError": "HSCANARY123"}),
    "partly registered": "password=HSCANARYknownHSCANARYunknown",
}
LEAK = re.compile("HSCANARY|SFNDQU5BUl|48534341", re.IGNORECASE)


@pytest.fixture
def redactor() -> Redactor:
    return redactor_with(login=VALUE, cookie=COOKIE, other="HSCANARYknown")


def carriers(text: str) -> dict[str, object]:
    """The ways in which one text can reach a sink."""
    return {
        "text": text,
        "bytes": text.encode(),
        "bytearray": bytearray(text.encode()),
        "memoryview": memoryview(text.encode()),
        "exception": RuntimeError(text),
        "nested": {"a": [1, {"b": (text, {text})}]},
        "mapping key": {text: 1},
        "object": SimpleNamespace(name=text) if "\\" not in text else Path(text),
    }


@pytest.mark.at("AT-PLAT-55")
@pytest.mark.parametrize("sink", SINKS)
@pytest.mark.parametrize("shape", [*REGISTERED, *SHAPES])
def test_at_plat_55_no_shape_passes_a_sink(redactor: Redactor, sink: str, shape: str) -> None:
    secret = {**REGISTERED, **SHAPES}[shape]
    for carrier, value in carriers(secret).items():
        shown = repr(SINKS[sink](redactor, value))
        assert not LEAK.search(shown), carrier
        assert secret not in shown, carrier
        assert "[REDACTED" in shown, carrier


@pytest.mark.at("AT-PLAT-55")
@pytest.mark.parametrize("sink", SINKS)
def test_at_plat_55_every_keychain_value_read_from_a_store(sink: str) -> None:
    redactor = Redactor()
    values = {name: f"HSCANARY-{index}-x" for index, name in enumerate(KEYCHAIN_ITEMS)}
    store = MemorySecretStore(values, on_read=redactor.register)
    for name, value in values.items():
        assert store.get(name) == value
        assert SINKS[sink](redactor, f"got {value}.") == f"got [REDACTED:{name}]."


def test_sinks_name_every_sink_of_the_requirement() -> None:
    assert set(SINKS) == {
        "log",
        "event",
        "alert",
        "api_response",
        "cli_output",
        "mcp_output",
        "error_message",
        "fixture",
    }


def test_the_account_is_shown_only_for_registered_values() -> None:
    redactor = redactor_with(login="hunter22")
    assert redactor.text("a hunter22 b") == "a [REDACTED:router/login] b"
    assert redactor.text("password=other") == "password=[REDACTED]"
    assert redactor.text("password=hunter22&a=1") == "password=[REDACTED:router/login]&a=1"
    assert redactor.text("Authorization: Bearer hunter22") == (
        "Authorization: Bearer [REDACTED:router/login]"
    )
    assert redactor.redact({"password": "hunter22", "token": "x"}) == {
        "password": "[REDACTED:router/login]",
        "token": "[REDACTED]",
    }


def test_text_around_a_known_value_is_not_kept_under_a_secret_name() -> None:
    redactor = redactor_with(login="hunter22")
    for text in ('password="tail99 hunter22"', "password=hunter22tail99", "pin=tail99hunter22"):
        assert "tail99" not in redactor.text(text)
    assert redactor.redact({"token": "tail99 hunter22"}) == {"token": "[REDACTED]"}


def test_a_marker_for_an_unknown_account_hides_nothing() -> None:
    assert redactor_with(login="x1").text("token=[REDACTED:hunter2]") == "token=[REDACTED]"


def test_the_longest_value_wins() -> None:
    redactor = redactor_with(short="abcd", long="abcdefgh")
    assert redactor.text("abcdefgh abcd") == "[REDACTED:router/long] [REDACTED:router/short]"


def test_the_first_account_of_a_shared_value_is_kept() -> None:
    assert redactor_with(one="same", two="same").text("same") == "[REDACTED:router/one]"


def test_a_replaced_value_stays_registered() -> None:
    redactor = Redactor()
    store = MemorySecretStore({"router/password": "first-one"}, on_read=redactor.register)
    store.get("router/password")
    store.set("router/password", "second-one")
    store.get("router/password")
    assert "one" not in redactor.text("first-one second-one")


def test_an_empty_value_is_ignored() -> None:
    assert redactor_with(login="").text("abc") == "abc"


def test_a_value_equal_to_a_word_of_the_marker() -> None:
    redactor = redactor_with(login="password", other="REDACTED")
    once = redactor.text("password REDACTED")
    assert once == "[REDACTED:router/login] [REDACTED:router/other]"
    assert redactor.text(once) == once


@pytest.mark.parametrize("text", [*REGISTERED.values(), *SHAPES.values()])
def test_a_second_pass_changes_nothing(redactor: Redactor, text: str) -> None:
    once = redactor.text(text)
    assert redactor.text(once) == once


@pytest.mark.parametrize(
    "name",
    [
        "password",
        "PASSWD",
        "x_secret_y",
        "token",
        "Cookie",
        "Set-Cookie",
        "Authorization",
        "stok",
        "sysauth",
        "sid",
        "X-HS-CSRF",
        "session",
        "pin",
        "security_pin",
        "hmac",
        "signature",
        "api_key",
        "X-Api-Key",
        "apiKey",
        "ssh_key_passphrase",
        "private_key",
        "passwordError",
        "TokenError",
        "SessionExpired",
        "password.ssid",
        "token.ping_ms",
        "pass%77ord",
        "api%5fkey",
    ],
)
def test_secret_names(name: str) -> None:
    assert is_secret_name(name)
    assert Redactor().redact({name: "x"}) == {name: "[REDACTED]"}


@pytest.mark.parametrize(
    "name", ["ping_ms", "ssid", "mesh.pin_mode", "secret.changed", "host", "ping%5Fms"]
)
def test_names_that_only_look_secret(name: str) -> None:
    assert not is_secret_name(name)
    assert Redactor().redact({name: "x"}) == {name: "x"}
    # The exemption is for the name, not for a registered value.
    assert redactor_with(login="hunter22").redact({name: "hunter22"}) != {name: "hunter22"}


def test_values_under_a_secret_name() -> None:
    data = {"pin": 123456, "token": None, "session": True, "secret": {"a": "b"}, "cookie": ""}
    assert Redactor().redact(data) == {
        "pin": "[REDACTED]",
        "token": None,
        "session": True,
        "secret": "[REDACTED]",
        "cookie": "",
    }
    assert Redactor().redact({b"token": b"abc", 5: 1.5}) == {"token": "[REDACTED]", 5: 1.5}
    assert Redactor().redact([("cookie", "a=b"), ("host", "h")]) == [
        ("cookie", "[REDACTED]"),
        ("host", "h"),
    ]


def test_a_registered_number_is_found_in_a_number() -> None:
    redactor = redactor_with(login="482913")
    assert redactor.redact([482913, 1, 2.5]) == ["[REDACTED:router/login]", 1, 2.5]


@pytest.mark.parametrize(
    "text",
    [
        "",
        "device 02:00:00:00:00:01 at 192.0.2.7 joined: ok",
        "http://router.test:80/a?form=login&x=1",
        "token: None, password=null",
        "SessionExpired: log in again",
        "adapter failed: homesentinel.adapters.SessionExpired: log in again",
        "https://router.test/?n%61me=a%20b&x=%41",
        "secret is missing: router/password",
        "['password', 'name']",
        "Basic settings",
        '{"ping_ms": 12.5, "ssid": "home"}',
        "password=",
        'password=""',
        "http://router.test/session?x=1&amp;ping_ms=5",
        "next=%2Fx%3Fping_ms%3D5",
        "TokenBucket(rate=5, ssid='home')",
        "mode=token,count=5",
    ],
)
def test_harmless_text_is_unchanged(text: str) -> None:
    assert Redactor().text(text) == text


def test_what_follows_a_value_is_kept() -> None:
    redactor = Redactor()
    assert redactor.text("a=1&token=x&b=2") == "a=1&token=[REDACTED]&b=2"
    assert redactor.text('{"tokens": ["a", "]"], "b": 2}') == '{"tokens": [REDACTED], "b": 2}'
    assert json.loads(redactor.text('{"token": "a\\"b", "b": 2}')) == {
        "token": "[REDACTED]",
        "b": 2,
    }
    assert redactor.text("Cookie: a=b\r\nHost: h") == "Cookie: [REDACTED]\r\nHost: h"


def test_what_follows_a_credential_after_a_value_is_kept() -> None:
    redactor = Redactor()
    assert redactor.text("token=abc;Bearer x1 sent") == "token=[REDACTED] sent"
    assert redactor.text("token=abc sent; password: None") == (
        "token=[REDACTED] sent; password: None"
    )
    assert redactor.text("/?password%20hint=x1&b=2") == "/?password%20hint=[REDACTED]&b=2"


@pytest.mark.parametrize("mark", "'!$()*+,;:@/?[]~|#=")
def test_the_parameter_after_a_query_value_is_kept(mark: str) -> None:
    text = f"/?password%20hint=a{mark}b{mark}&x=1"
    assert Redactor().text(text) == "/?password%20hint=[REDACTED]&x=1"


@pytest.mark.parametrize("name", ["cookie", "Authorization", "session_cookie", "token"])
@pytest.mark.parametrize("value", ["blue", "b", "azure", "\\blue", "a\\b", "\\", "b\\x", "[b"])
def test_what_follows_a_query_parameter_is_kept(name: str, value: str) -> None:
    text = f"/?{name}={value}&x=1 status=200"
    assert Redactor().text(text) == f"/?{name}=[REDACTED]&x=1 status=200"


def test_what_follows_a_parameter_name_with_a_quote_is_kept() -> None:
    redactor = Redactor()
    for end in (" status=200", "&x=1 status=200"):
        for start in ("/?token:", "a=1&token:", "token:"):
            assert redactor.text(f"{start}'hint=abc'def{end}") == f"{start}[REDACTED]{end}"
            assert redactor.text(f"{start}'hint=abc'{end}") == f"{start}'[REDACTED]'{end}"
    assert redactor.text("{'token':'/?sid=1','b':'c'}") == "{'token':'[REDACTED]','b':'c'}"


def test_the_string_around_a_query_value_is_kept() -> None:
    redactor = Redactor()
    assert redactor.text(r"url='/?token=a\'b&x=1'") == "url='/?token=[REDACTED]&x=1'"
    assert redactor.text("/?token=a;pin='b&c'&x=1") == "/?token=[REDACTED]&x=1"
    assert redactor.text("/?pin='b&c'&x=1") == "/?pin='[REDACTED]'&x=1"
    assert redactor.text("/?pin=(&x=1&token=[a&y=2") == (
        "/?pin=[REDACTED]&x=1&token=[REDACTED]&y=2"
    )
    assert redactor.text("['/?token=x','b']") == "['/?token=[REDACTED]','b']"
    assert redactor.text("for url 'http://h/?a=1&token=x'") == (
        "for url 'http://h/?a=1&token=[REDACTED]'"
    )
    assert redactor.text("('GET /?token=x', 5)") == "('GET /?token=[REDACTED]', 5)"
    assert redactor.text("f(token='x', b='y')") == "f(token='[REDACTED]', b='y')"


def test_input_is_not_changed() -> None:
    data = {"password": "x", "a": ["Bearer y"]}
    Redactor().redact(data)
    assert data == {"password": "x", "a": ["Bearer y"]}


class Broken:
    def __str__(self) -> str:
        raise ValueError("HSCANARY")


def test_strange_input_does_not_crash(redactor: Redactor) -> None:
    cycle: list[object] = [VALUE]
    cycle.append(cycle)
    deep: object = VALUE
    for _ in range(5000):
        deep = [deep]
    strange = [bytes(range(256)) * 10, "\ud800\x00", cycle, deep, Broken(), 10**5000, float("nan")]
    for sink in SINKS.values():
        for value in strange:
            assert not LEAK.search(repr(sink(redactor, value)))
    assert not LEAK.search(redactor.text((b"\xff\x00" + DATA + b"\xfe").decode(errors="replace")))
    assert not LEAK.search(str(redactor.redact(b"\xff\x00" + DATA + b"\xfe")))
    redactor.register("router/odd", "\ud800HSCANARYodd")
    assert not LEAK.search(redactor.text("\ud800HSCANARYodd"))


LONG = [
    "a",
    "pin",
    " ",
    "password=",
    "password='",
    'token:\\"',
    "\\",
    '"',
    "'",
    "[",
    "session: [",
    armor("BEGIN"),
    "-",
    "Bearer ",
    "Basic ",
    "Basic aaaa",
    "a.",
    "A.A",
    "%70",
    "%2570",
    "%25",
    "a%70",
    "token=Bearer ",
    "Bearer Bearer ",
    "token=Digest ",
    "<Cookie ",
    "('a', '",
    "token=a;Bearer ",
    "a;Bearer ",
    "a;token: ",
    "a;<Cookie ",
    "token=a;",
    "token=a'",
    "token=a&",
    "?token=a'&",
    "token=(",
    "token=a;pin=(",
    "a;pin='a'",
    'a;pin="a',
    "a;cookie=",
    "&pin=(",
    "?pin=(",
    "&pin=[a;pin=(",
    "&pin=a;pin=(",
    "&pin=a;pin='",
    "&pin='",
    "&pin='a'b",
    "&pin=\\'",
    "&pin=a\\'",
    '&pin="',
    "&pin=b",
    "&cookie=(",
    "&cookie=b",
    ";pin='a&b'",
    "pin:'a=",
    "pin: 'a=",
    "pin:'a",
    "pin:'a=b ",
    "pin:'a=b' ",
    "pin:'a=b'c ",
    "&pin:'a=b'c",
    "&pin:'a=b',",
    "&pin:\\'a=b",
    "pin: 'pin=b'c ",
    "pin='a&b';",
    "&pin='a';pin='b&c'",
    "token+",
    "a,",
    "?a",
    "%3D",
    "%20",
    "a(",
    "[REDACTED",
    "HSCANARY ",
    "\x00\xff",
]


@pytest.mark.parametrize("unit", LONG)
def test_long_input_takes_linear_time(redactor: Redactor, unit: str) -> None:
    """A pattern that backtracks would need minutes or hours here."""
    text = unit * (300_000 // len(unit))
    start = time.process_time()
    redactor.text(text)
    redactor.text("token" + text)
    assert time.process_time() - start < 10


def test_open_brackets_in_many_parameters_take_linear_time() -> None:
    start = time.process_time()
    Redactor().text("/?pin=(" + "&pin=(" * 50_000)
    assert time.process_time() - start < 10


def test_a_secret_deep_in_long_input_is_found(redactor: Redactor) -> None:
    assert not LEAK.search(redactor.text("x " * 500_000 + VALUE + " y" * 500_000))


def test_error_message_is_short_and_stable() -> None:
    """Wherever the cut falls, the next sink neither finds more nor makes the text longer."""
    redactor = redactor_with(login="hunter22")
    assert redactor.error_message(ValueError("no")) == "no"
    for tail in ("hunter22", "password=hunter22", "password='abc'", "Bearer abc", "token: [1, 2]"):
        for length in range(MAX_ERROR_LENGTH - 60, MAX_ERROR_LENGTH + 2):
            message = redactor.error_message("x" * length + " " + tail + " y" * 200)
            assert MAX_ERROR_LENGTH - 60 <= len(message) <= MAX_ERROR_LENGTH
            assert "hunter" not in message
            assert redactor.text(message) == message


def test_escaped_forms_in_exceptions_and_nested_json(redactor: Redactor) -> None:
    for secret in ("HSCANARY'a", 'HSCANARY"a', "HSCANARY\\a", "HSCANARY\na", "HSCANARYé'\"a"):
        redactor.register("router/odd", secret)
        for text in (
            str(KeyError(f"{secret} \"quoted\" 'words'")),
            repr(f'{secret} "x"'.encode()),
            json.dumps(json.dumps({"a": secret})),
            str(KeyError(json.dumps({"a": secret}))),
        ):
            assert not LEAK.search(redactor.text(text)), text


CONFIRMATION = "cnf_" + "A-b_" * 10 + "abc"


@pytest.mark.parametrize("sink", ["log", "error_message"])
def test_confirmation_ids_are_not_logged(sink: str) -> None:
    for value in (
        CONFIRMATION,
        f"confirm {CONFIRMATION}.",
        f"next%3D{CONFIRMATION}",
        "confirmation_id=A-b_other",
        "confirmation%5Fid=A-b_other",
        {"confirmation_id": "A-b_other", "x": [CONFIRMATION]},
        RuntimeError(f"confirmation_id={CONFIRMATION}"),
    ):
        shown = str(SINKS[sink](Redactor(), value))
        assert "A-b_" not in shown
        assert "[REDACTED]" in shown


@pytest.mark.parametrize("sink", ["api_response", "cli_output"])
def test_prepare_can_still_deliver_a_confirmation_id(sink: str) -> None:
    for value in ({"confirmation_id": CONFIRMATION}, f"confirmation_id: {CONFIRMATION}"):
        assert SINKS[sink](Redactor(), value) == value


def test_repr_shows_no_value(redactor: Redactor) -> None:
    assert repr(redactor) == "<Redactor: 3 values>"


def test_registering_from_many_threads_loses_nothing() -> None:
    redactor = Redactor()
    values = [f"HSCANARY-{index:03}" for index in range(40)]
    threads = [
        threading.Thread(target=redactor.register, args=("router/password", value))
        for value in values
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert not LEAK.search(redactor.text(" ".join(values)))
