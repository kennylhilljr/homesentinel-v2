"""The redaction layer: no secret passes a sink in any form listed in spec 8.5.

Three steps work on text. Registered values and their derived forms go first, because only they
are exact. Then the value of every key with a secret name goes, and last the known shapes. No
pattern here may backtrack over long input, because upstream bodies reach this code.
"""

import json
import re
from base64 import b64encode, urlsafe_b64encode
from collections.abc import Callable, Iterator, Mapping
from collections.abc import Set as AbstractSet
from dataclasses import dataclass
from threading import Lock
from types import MappingProxyType
from typing import Literal
from urllib.parse import quote, unquote

type NameRule = Callable[[str], bool]
"""Tells whether the value under a name must go."""

REDACTED = "[REDACTED]"
MAX_ERROR_LENGTH = 300

_MIN_COOKIE_PART = 8
_MAX_DEPTH = 50

# The scrub list of spec 8.5. Every entry matches anywhere in a name.
_SECRET_NAME = re.compile(
    "password|passwd|passphrase|secret|token|cookie|authorization|stok|sysauth|sid|csrf|session"
    "|pin|hmac|signature|api[_-]?key|private[_-]?key",
    re.IGNORECASE,
)
# Complete names of the spec that the list matches by accident. Their values still pass the other
# steps.
_NOT_SECRET = frozenset(
    {
        "ping",
        "ping_ms",
        "ping_avg",
        "ssid",
        "pinned_node_mac",
        "pinned_mesh_node_mac",
        "pin_mode",
        "pin_match",
        "pin_max_attempts",
        "pin_lockout_s",
        "mesh.pin_mode",
        "mesh.pin_match",
        "auth.pin_max_attempts",
        "auth.pin_lockout_s",
        "secret.changed",
        "system.stopping",
    }
)
# Confirmation ids are never logged (spec 8.9), but the prepare API and the CLI must deliver them.
_CONFIRMATION_NAME = re.compile("confirmation[_-]?id", re.IGNORECASE)
_CONFIRMATION_ID = re.compile(r"cnf_[A-Za-z0-9_-]++")
# "SessionExpired: reason" in an exception text is a class name and its message.
_EXCEPTION_NAME = re.compile(r"(?:\w+\.)*[A-Z]\w*(?:Error|Exception|Expired)")
_WHOLE_LINE_NAME = re.compile("cookie|authorization", re.IGNORECASE)
_COOKIE_ATTRIBUTES = {"domain", "expires", "max-age", "path", "priority", "samesite", "version"}

# A percent escape of any character except ":" and "=", itself perhaps encoded again.
_ESCAPE = r"%(?!(?:25){0,3}+3[AaDd])[0-9A-Fa-f]{2}"
# A name and what separates it from its value: `a=`, `"a": `, `\"a\": `, `u[a]=`, `a%3D`, or the
# comma in `('a', 'value')`, which is how lists of header pairs print. A name with escapes and no
# separator matches too, without a group, so that no part of it is searched again.
_KEY = re.compile(
    rf"""(?<![\w.-])(?:(?P<name>(?:[\w.-]++|{_ESCAPE})++)"""
    r"""(?:(?P<separator>[\\"'\]]{0,8}+[ \t]{0,8}+"""
    r"""(?:[:=]=?>?|%(?:25){0,3}+3[AaDd])[ \t]*+)|(?P<pair>["'],[ ]?)(?=b?["']))"""
    rf"""|[\w.-]*+{_ESCAPE}(?:[\w.-]++|{_ESCAPE})*+)"""
)
# Everything in front of an assignment in a query string or form, whatever characters the name has.
# The text is cut at each "=" and "&", so a run can still have a path before the name. An escaped
# "=" or ":" is part of the name when a real "=" follows. Only after that do nested queries count.
_PARAMETER = re.compile(r"""(?P<name>[^\s=&"<>]++)(?P<separator>=++)?+""")
_NESTED_PARAMETER = re.compile(
    r"""(?P<name>(?:[^\s=&"<>%]++|%(?!(?:25){0,3}+3[AaDd]))++)"""
    r"""(?P<separator>=++|%(?:25){0,3}+3[AaDd])?+"""
)
_CALL = re.compile(r"[\w.]++\((?=[^()]*+\Z)")  # the start of a repr, as in "Token(rate=5"
_BEFORE_LAST_NAME = re.compile(r"(?:.*[^\w.-])?", re.DOTALL)
_PAIR_START = re.compile(r"""\(b?["']\Z""")
_QUOTED = re.compile(
    r"""b?(?:"(?P<double>(?:[^"\\]++|\\.)*+)|'(?P<single>(?:[^'\\]++|\\.)*+))""", re.DOTALL
)
_ESCAPED_QUOTED = re.compile(
    r"""b?(?P<slashes>\\{1,16}+)(?P<quote>["'])(?P<body>.*?)(?:(?<!\\)(?P=slashes)(?P=quote)|\Z)""",
    re.DOTALL,
)
# The word before a credential, which must not pass for the whole value. A digest has many parts.
_SCHEME = re.compile(r"(?:(?:bearer|basic|negotiate|ntlm|token)[ \t]++)++", re.IGNORECASE)
# What an unquoted value can end with although it belongs to the text after the space.
_LAST_SCHEME = re.compile(
    r"(?:(?<![A-Za-z0-9_])|(?<=%[0-9A-Fa-f]{2}))(?:bearer|basic|digest|negotiate|ntlm|token)\Z",
    re.IGNORECASE,
)
_LAST_KEY = re.compile(rf"(?<![\w.%-])(?:[\w.-]++|{_ESCAPE})++(?=[\]:=]*+\Z)")
_KEY_BEFORE = re.compile(
    rf"""(?<![\w.%-])(?P<name>(?:[\w.-]++|{_ESCAPE})++)[\\"'\]]*+[ \t]*+[:=][ \t]++\Z"""
)
_LAST_LENGTH = 200
_COOKIE_OBJECT = re.compile(r"<Cookie [^>]*+")
_DIGEST = re.compile(r"digest[ \t][^\r\n]*+", re.IGNORECASE)
_NO_VALUE = re.compile(r"""(?:None|null|[Tt]rue|[Ff]alse)(?=[\s,;&)}\]"']|\Z)""")
_RUN = re.compile(r"""[^\s&"]*+""")
# The start of a word that is or has an open Python string, as in `url='http:`. A quote after a "?"
# or "&" belongs to the query.
_OPENS_STRING = re.compile(r"(?:[^?&'/]*[=(\[{,:])?b?'")
_CLOSING_QUOTE = re.compile(r"""\\*+["']""")
_QUOTE_START = re.compile(r"""b?\\{0,16}+["']""")
_OPEN_STRING = re.compile(r"""b?\\{0,16}+'[^']*+\Z""")
_NOTHING = ("", "None", "null", "true", "True", "false", "False")
_PUNCTUATION = "'\\])},;:."  # what can follow a closing quote without being part of a value
_MAX_WORD = 512
_MAX_AFTER_QUOTE = 200
# An apostrophe that is escaped, or that a letter or digit follows, does not close a string.
_UNQUOTED = re.compile(r"""(?:[^\s&"'\\]++|\\[^\s&"]?+|'(?=\w))*+""")
_ESCAPED = re.compile(r"\\.")
_LINE = re.compile(r"[^\r\n]*+")
_BRACKET_TOKEN = re.compile(
    r""""(?:[^"\\]++|\\.)*+"?|'(?:[^'\\]++|\\.)*+'?|[\[{(]|[\])}]|[^"'\[\](){}]++""", re.DOTALL
)

# "[ ]" keeps secret scanners from taking this pattern for a key.
_PRIVATE_KEY = re.compile(
    r"-{4,5} ?BEGIN [A-Z0-9 ]{0,40}PRIVATE[ ]KEY ?-{4,5}"
    r".*?(?:-{4,5} ?END [A-Z0-9 ]{0,40}PRIVATE[ ]KEY ?-{4,5}|\Z)",
    re.DOTALL,
)
_SHAPES = (
    re.compile(r"""(?P<head>\bbearer(?:[ \t]++|%20|\+))(?P<value>[^\s"',;&]++)""", re.IGNORECASE),
    # Prose such as "Basic settings" has no digit, capital or padding in the second word.
    re.compile(r"(?P<head>\bBasic[ \t]++)(?P<value>(?=[a-z]*+[A-Z0-9+/=])[A-Za-z0-9+/_-]{4,}+=*+)"),
    # How http.cookiejar, and so httpx, prints a cookie.
    re.compile(r"(?P<head><Cookie )(?P<value>[^>]++)"),
)


def is_secret_name(name: str) -> bool:
    """Tell whether the value under this key, parameter or header is a secret by its name."""
    name = _decoded(name)
    return bool(_SECRET_NAME.search(name)) and name.lower() not in _NOT_SECRET


def _is_unloggable_name(name: str) -> bool:
    return is_secret_name(name) or bool(_CONFIRMATION_NAME.search(_decoded(name)))


def _ends_run_with_secret(run: str, secret: NameRule) -> bool:
    """Judge a name that may have other text before it, such as an encoded path.

    An exempt name stays exempt there, but only as the last name after harmless text.
    """
    run = _decoded(run)
    before = _BEFORE_LAST_NAME.match(run)
    cut = before.end() if before else 0
    return secret(run[:cut]) or secret(run[cut:])


def _decoded(name: str) -> str:
    """Undo percent encoding, which can be applied more than once."""
    for _ in range(4):
        if "%" not in name:
            break
        name = unquote(name)
    return name


@dataclass(frozen=True)
class _Registry:
    """What is registered at one moment. It is replaced as a whole, so readers need no lock."""

    accounts: Mapping[str, str]  # every form of every value, and the account it belongs to
    values: Mapping[str, str]
    forms: tuple[str, ...]  # the longest first, so that no value hides a longer one
    marker: str  # the pattern of a marker, which must stay as it is
    marked: re.Pattern[str]  # nothing but a marker, perhaps after an authorization scheme


def _build(accounts: Mapping[str, str], values: Mapping[str, str]) -> _Registry:
    names = "|".join(re.escape(name) for name in sorted(set(accounts.values())))
    marker = rf"\[REDACTED(?::(?:{names}))?\]" if names else r"\[REDACTED\]"
    return _Registry(
        accounts,
        values,
        tuple(sorted(accounts, key=len, reverse=True)),
        marker,
        re.compile(rf"(?:(?i:bearer|basic) )?{marker}[\s,;)}}\]]*"),
    )


class Redactor:
    """Removes secrets from text and from data.

    ``register`` is the read hook of a ``SecretStore``. A replaced value stays registered, since
    it can still turn up in an old message.

    There is one method for each type of sink, listed in ``SINKS``. All of them accept any value
    and return JSON-like data; an object of another type becomes its redacted text. ``log`` and
    ``error_message`` also remove confirmation ids.
    """

    def __init__(self) -> None:
        self._lock = Lock()
        self._registry = _build({}, {})

    def __repr__(self) -> str:
        return f"<Redactor: {len(self._registry.values)} values>"

    def register(self, account: str, value: str) -> None:
        """Remove this value, and every derived form of it, from now on."""
        if not value or value in self._registry.values:
            return
        with self._lock:
            old = self._registry
            accounts = dict(old.accounts)
            for secret in (value, *_cookie_parts(value)):
                for form in _forms(secret):
                    accounts.setdefault(form, account)
            self._registry = _build(accounts, {**old.values, value: account})

    # The sinks.

    def log(self, value: object) -> object:
        return self._data(value, (), _is_unloggable_name)

    def event(self, value: object) -> object:
        return self.redact(value)

    def alert(self, value: object) -> object:
        return self.redact(value)

    def api_response(self, value: object) -> object:
        return self.redact(value)

    def cli_output(self, value: object) -> object:
        return self.redact(value)

    def mcp_output(self, value: object) -> object:
        return self.redact(value)

    def fixture(self, value: object) -> object:
        return self.redact(value)

    def error_message(self, value: object) -> str:
        """Return a summary of an error or an upstream body, at most 300 characters long."""
        # Data first, while its keys are known and its text is not yet escaped by a repr.
        text = self._text(self.log(value), _is_unloggable_name)
        if len(text) <= MAX_ERROR_LENGTH:
            return text
        # Not through a marker: half of one would be redacted again, and grow, at the next sink.
        start = text.rfind("[REDACTED", 0, MAX_ERROR_LENGTH + len("[REDACTED") - 1)
        if start >= 0 and text.find("]", start) >= MAX_ERROR_LENGTH:
            return text[:start]
        return text[:MAX_ERROR_LENGTH]

    # The work.

    def redact(self, value: object) -> object:
        """Return a redacted copy of nested data."""
        return self._data(value, (), is_secret_name)

    def text(self, text: str) -> str:
        """Return the text without registered values, values of secret names and known shapes."""
        return self._clean(text, is_secret_name)

    def registered_spans(self, text: str) -> list[tuple[int, int]]:
        """Return where registered values stand, in any form and in order. No spans overlap."""
        found = [
            (match.start(), match.start() + len(form))
            for form in self._registry.forms
            if form in text
            for match in re.finditer(f"(?={re.escape(form)})", text)  # they can overlap
        ]
        spans: list[tuple[int, int]] = []
        for start, end in sorted(found):
            if spans and start < spans[-1][1]:
                spans[-1] = (spans[-1][0], max(end, spans[-1][1]))
            else:
                spans.append((start, end))
        return spans

    def _clean(self, text: str, secret: NameRule) -> str:
        registry = self._registry

        def registered(match: re.Match[str]) -> str:
            account = registry.accounts.get(match[0])
            return match[0] if account is None else f"[REDACTED:{account}]"

        def shaped(match: re.Match[str]) -> str:
            if registry.marked.fullmatch(match["value"]):
                return match[0]
            return match["head"] + REDACTED

        # A pattern of every form would be slow to compile and slow on long text.
        if found := [re.escape(form) for form in registry.forms if form in text]:
            text = re.sub("|".join([registry.marker, *found]), registered, text)
        text = _PRIVATE_KEY.sub(REDACTED, text)
        for pattern, is_secret in _ASSIGNMENTS:
            text = "".join(_scrub(text, pattern, is_secret, registry.marked, secret))
        for shape in _SHAPES:
            text = shape.sub(shaped, text)
        if secret is _is_unloggable_name:
            text = _CONFIRMATION_ID.sub(REDACTED, text)
        return text

    def _data(self, value: object, parents: tuple[int, ...], secret: NameRule) -> object:
        if value is None or isinstance(value, bool):
            return value
        if isinstance(value, int | float):
            try:
                shown = str(value)
            except ValueError:  # too many digits, which would fail again in the sink
                return _without_text(value)
            clean = self._clean(shown, secret)
            return value if clean == shown else clean
        if not isinstance(value, Mapping | list | tuple | AbstractSet):
            return self._text(value, secret)
        if id(value) in parents or len(parents) >= _MAX_DEPTH:
            return REDACTED
        parents = (*parents, id(value))
        if isinstance(value, Mapping):
            return {
                self._name(name, secret): self._named(_to_text(name), item, parents, secret)
                for name, item in value.items()
            }
        if isinstance(value, tuple):
            # Headers often come as pairs.
            if len(value) == 2 and isinstance(value[0], str | bytes):
                name = _to_text(value[0])
                return (self._clean(name, secret), self._named(name, value[1], parents, secret))
            return tuple(self._data(item, parents, secret) for item in value)
        return [self._data(item, parents, secret) for item in value]

    def _name(self, name: object, secret: NameRule) -> object:
        if name is None or isinstance(name, int):
            return self._data(name, (), secret)
        return self._text(name, secret)

    def _text(self, value: object, secret: NameRule) -> str:
        return self._clean(_to_text(value), secret)

    def _named(
        self, name: str, value: object, parents: tuple[int, ...], secret: NameRule
    ) -> object:
        """Redact a value that stands under a name."""
        if value is None or isinstance(value, bool) or not secret(name):
            return self._data(value, parents, secret)
        if isinstance(value, str | bytes | bytearray):
            clean = self._text(value, secret)
            if not clean or self._registry.marked.fullmatch(clean):
                return clean  # which says more than the plain marker
        return REDACTED


SINKS: Mapping[str, Callable[[Redactor, object], object]] = MappingProxyType(
    {
        "log": Redactor.log,
        "event": Redactor.event,
        "alert": Redactor.alert,
        "api_response": Redactor.api_response,
        "cli_output": Redactor.cli_output,
        "mcp_output": Redactor.mcp_output,
        "error_message": Redactor.error_message,
        "fixture": Redactor.fixture,
    }
)
"""Every type of sink of NFR-2.60. A new one belongs here, so that AT-PLAT-55 covers it."""


def _to_text(value: object) -> str:
    """Return the text of any value. An object whose ``str`` fails gives its type."""
    if isinstance(value, str):
        return str.__str__(value)
    if isinstance(value, memoryview):
        value = value.tobytes()
    if isinstance(value, bytes | bytearray):
        return value.decode(errors="backslashreplace")
    try:
        return str(value)
    except Exception:  # whatever a foreign __str__ raises
        return _without_text(value)


def _without_text(value: object) -> str:
    return f"<{type(value).__name__} without text>"


def _cookie_parts(value: str) -> Iterator[str]:
    """Yield the values of a cookie string that are long enough to be secrets."""
    for pair in re.split(r"[;\r\n]", value):
        name, _, part = pair.partition("=")
        if name.strip().lower() in _COOKIE_ATTRIBUTES:
            continue
        part = part.strip().strip('"')
        for form in {part, unquote(part)}:
            if len(form) >= _MIN_COOKIE_PART:
                yield form


def _forms(value: str) -> set[str]:
    """Return the value and every encoding of it that the redactor knows."""
    data = value.encode(errors="surrogatepass")
    encoded = {b64encode(data).decode(), urlsafe_b64encode(data).decode()}
    forms = {value, data.hex(), data.hex().upper(), *encoded}
    forms |= {form.rstrip("=") for form in encoded}
    # Encoders differ in which characters they leave alone, in the case of the digits and in "+".
    for source in (data, *(form.encode() for form in encoded)):
        for safe in ("", "/", "!'()*", "!$&'()*+,;=:/?@"):
            percent = quote(source, safe=safe)
            lower = re.sub("%..", lambda match: match[0].lower(), percent)
            forms |= {percent, lower, percent.replace("%20", "+"), lower.replace("%20", "+")}
    # The value inside the repr of bytes, and inside a JSON string or a repr, once or twice. The
    # added quotes make repr escape both kinds.
    escaped = {value, repr(data)[2:-1], repr(b"'\"" + data)[5:-1]}
    for _ in range(2):
        for text in tuple(escaped):
            escaped |= {json.dumps(text)[1:-1], json.dumps(text, ensure_ascii=False)[1:-1]}
            escaped |= {repr(text)[1:-1], repr("'\"" + text)[4:-1]}
    return forms | escaped


def _scrub(
    text: str,
    pattern: re.Pattern[str],
    is_secret: "Judge",
    marked: re.Pattern[str],
    secret: NameRule,
) -> Iterator[str]:
    """Yield the text in pieces, with the value of each secret name replaced."""
    done = 0
    position = 0
    while match := pattern.search(text, position):
        position = match.end()
        if not is_secret(text, match, secret):
            continue
        start, end = _value_span(text, match, marked, secret)
        if is_secret is _is_secret_parameter:
            string = _string_around(text, match, secret)
            if string is not None:
                start, end = _with_string(text, match, string, end, marked)
        position = max(position, end)
        if start == end or marked.fullmatch(text, start, end):
            continue
        yield text[done:start]
        yield REDACTED
        done = end
    yield text[done:]


def _is_secret_key(text: str, match: re.Match[str], secret: NameRule) -> bool:
    if not match["name"] or not _ends_run_with_secret(match["name"], secret):
        return False
    if match["pair"]:
        return bool(_PAIR_START.search(text[max(0, match.start() - 3) : match.start()]))
    return not _starts_exception(text, match)


def _string_around(text: str, match: re.Match[str], secret: NameRule) -> int | None:
    """Return where the string begins that the last part of a name is in, as in ``token:'x=1'``.

    Only the string of a secret key counts.
    """
    name = match["name"]
    if "'" not in name:
        return None
    spaced = text[max(0, match.start() - 1) : match.start()] in (" ", "\t")
    if spaced and _OPEN_STRING.match(name):  # "token: 'x=1'", where the name is only "'x"
        before = text[max(0, match.start() - _LAST_LENGTH) : match.start()]
        key = _KEY_BEFORE.search(before)
        return match.start() if key and _ends_run_with_secret(key["name"], secret) else None
    if ":" not in name:
        return None
    for key in _KEY.finditer(name):
        if (
            ":" in (key["separator"] or "")
            and _OPEN_STRING.match(name, key.end())
            and _ends_run_with_secret(key["name"], secret)
        ):
            return match.start() + key.end()
    return None


def _with_string(
    text: str, match: re.Match[str], string: int, end: int, marked: re.Pattern[str]
) -> tuple[int, int]:
    """Return the span of a parameter value and of the string around the end of its name.

    ``token:'x=1'`` can be a key with a quoted value, or a parameter whose value has an apostrophe.
    Nothing tells which, so what either reading takes for the value must go.
    """
    before = text[max(0, match.start() - 1) : match.start()]
    if before == "&" or "?" in text[match.start() : string]:  # certainly a query
        run = _RUN.match(text, match.end())
        end = max(end, run.end() if run else end)
    first, last = _one_value(text, string, "", marked)
    closing = _CLOSING_QUOTE.match(text, last)
    if text[closing.end() if closing else last : end].strip(_PUNCTUATION):
        return string, end  # with the quotes, because one alone would open a string
    return first, last


def _is_secret_parameter(text: str, match: re.Match[str], secret: NameRule) -> bool:
    """Tell whether an assignment in a query string or form has a secret name."""
    if not match["separator"]:
        return False
    name = match["name"]
    before = text[max(0, match.start() - 1) : match.start()]
    if before == "&":
        return secret(name.removeprefix("amp;"))
    path, mark, query = name.partition("?")
    if mark and (not path or "/" in path):
        return secret(query)
    if before == "=":  # the run starts with the value of the assignment before it
        name = re.split("[,;]", name)[-1]
    if call := _CALL.match(name):
        name = name[call.end() :]
    return _ends_run_with_secret(name, secret)


def _starts_exception(text: str, match: re.Match[str]) -> bool:
    """Tell whether this is an exception class in front of its message, not a key."""
    before = text[max(0, match.start() - 1) : match.start()]
    return (
        match["separator"] == ": "
        and (not before or before.isspace())
        and _EXCEPTION_NAME.fullmatch(match["name"]) is not None
    )


type Extent = Literal["unit", "query", "open"]
"""A unit ends where it ends. A query value can run into a quoted one, an open value into any."""

type Judge = Callable[[str, re.Match[str], NameRule], bool]
_ASSIGNMENTS: tuple[tuple[re.Pattern[str], Judge], ...] = (
    (_PARAMETER, _is_secret_parameter),
    (_NESTED_PARAMETER, _is_secret_parameter),
    (_KEY, _is_secret_key),
)


def _value_span(
    text: str, match: re.Match[str], marked: re.Pattern[str], secret: NameRule
) -> tuple[int, int]:
    """Return where the value of this assignment begins and ends, without its quotes.

    An unquoted value can run into the next credential, as in ``abc;Bearer x`` or
    ``abc;password="x y"``. That credential then belongs to the value as a whole. Otherwise its
    name would go and leave a secret that nothing recognizes.
    """
    position = match.end()
    start, end, extent, parsed = _first_value(text, match, marked)
    if extent != "unit" and text[end : end + 1] == '"':  # the backslash of \\" is not in the value
        end = position + len(text[position:end].rstrip("\\"))
    if extent == "unit" or start == end:
        return start, end
    scanned = [parsed] * len(_ASSIGNMENTS)
    while True:
        before = end
        for index, (pattern, is_secret) in enumerate(_ASSIGNMENTS):
            while inner := pattern.search(text, scanned[index], end):
                scanned[index] = inner.end()
                if not is_secret(text, inner, secret):
                    continue
                if is_secret is _is_secret_parameter and _string_around(text, inner, secret):
                    continue  # as a key it goes with the whole string
                quoted = _QUOTE_START.match(text, inner.end())
                # An unquoted value inside this one cannot end later, unless it starts at the end.
                # Inside a query value nothing but a quoted value can.
                if not quoted and (
                    extent == "query"
                    or (
                        inner.end() < end
                        and text[inner.end()] not in "[{("
                        and not _WHOLE_LINE_NAME.search(_decoded(inner["name"]))
                    )
                ):
                    continue
                value, after = _one_value(text, inner.end(), inner["name"], marked)
                if inner.end() < end or value > inner.end():
                    scanned[index] = max(scanned[index], after)
                if value > inner.end() and after >= end:
                    # The rest is not parsed yet, so the scan goes on in it.
                    end = max(after, _end_of_rest(text, after))
                end = max(end, after)
            scanned[index] = max(scanned[index], end)
        if text[end : end + 1] in (" ", "\t"):
            low = max(position, end - _LAST_LENGTH)
            end = max(end, _end_of_announced(text, low, end, marked, secret))
        if end == before:
            return start, end


def _first_value(
    text: str, match: re.Match[str], marked: re.Pattern[str]
) -> tuple[int, int, Extent, int]:
    """Return the span of a value, what it can run into, and where to look for that from.

    An apostrophe is a valid character of a query value, so it ends a value only inside a string
    in single quotes, or as the last character before a space.
    """
    position = match.end()
    word = _word_before(text, position)
    in_string = bool(_ESCAPED.sub("", word).count("'") % 2 and _OPENS_STRING.match(word))
    is_url = "=" in (match["separator"] or "") and ("?" in word or "&" in word)
    first = text[position : position + 1]
    if is_url and not _QUOTE_START.match(text, position):
        # Before anything that looks for a closing bracket, which could be far behind the "&".
        query = (_UNQUOTED if in_string else _RUN).match(text, position)
        if query and text[query.end() : query.end() + 1] == "&":
            if query[0] in _NOTHING:
                return position, position, "unit", position
            return position, query.end(), "query", position
    start, end = _one_value(text, position, match["name"], marked)
    if is_url and start > position:
        rest = _end_of_rest(text, end)
        return (position, rest, "query", end) if rest else (start, end, "unit", end)
    whole_line = bool(_WHOLE_LINE_NAME.search(_decoded(match["name"])))
    bracket = first in tuple("[{(") and not marked.match(text, position)
    extent: Extent = "unit" if start > position or whole_line or bracket else "open"
    if in_string and is_url:
        whole = _UNQUOTED.match(text, position)
        if whole and whole[0] not in _NOTHING and whole.end() > end:
            return position, whole.end(), "open", position
    if in_string or (start == end and not is_url):
        return start, end, extent, position
    # Repeated quotes would make a long run cost its length each time.
    limit = len(text) if start == position else end + _MAX_AFTER_QUOTE
    run = _RUN.match(text, position, limit)
    if run is None or run[0] in _NOTHING:
        return start, end, extent, position
    joined = text[run.end() : run.end() + 1] == "&"
    if start > position and (not joined or end >= run.end() or not _end_of_rest(text, end)):
        return start, end, "unit", position
    if extent == "unit" and run.end() <= end:
        return position, end, extent, position
    end = max(end, run.end())
    if not (is_url and joined):
        shown = text[position:end].rstrip("])},;:.")
        if shown.endswith("'"):  # which can be escaped
            end = position + len(shown[:-1].rstrip("\\"))
    return position, end, "open", position


def _end_of_rest(text: str, end: int) -> int:
    """Return the end of what follows a closing quote without a space, or 0 if it is punctuation."""
    rest = _RUN.match(text, end)
    if closing := _CLOSING_QUOTE.match(text, end):
        rest = _RUN.match(text, closing.end())
    return rest.end() if rest and rest[0].strip(_PUNCTUATION) else 0


def _word_before(text: str, position: int) -> str:
    """Return what stands between the last space or double quote and this position."""
    before = text[max(0, position - _MAX_WORD) : position].replace('"', " ")
    return before.rsplit(None, 1)[-1] if before and not before.isspace() else ""


def _end_of_announced(
    text: str, start: int, end: int, marked: re.Pattern[str], secret: NameRule
) -> int:
    """Return the end of the credential that the last word before ``end`` announces, or 0."""
    if scheme := _LAST_SCHEME.search(text, start, end):
        value, after = _one_value(text, scheme.start(), "", marked)
        if after > end:
            return after
    if cookie := _COOKIE_OBJECT.match(text, max(start, end - len("<Cookie"))):
        return cookie.end()
    last = _LAST_KEY.search(text, start, end)
    key = _KEY.match(text, last.start()) if last else None
    if key and key["separator"] and _ends_run_with_secret(key["name"], secret):
        value, after = _one_value(text, key.end(), key["name"], marked)
        return after if after > value else 0
    return 0


def _one_value(text: str, position: int, name: str, marked: re.Pattern[str]) -> tuple[int, int]:
    if _NO_VALUE.match(text, position):
        return position, position
    if quoted := _QUOTED.match(text, position):
        return quoted.span(quoted.lastgroup or 0)
    if escaped := _ESCAPED_QUOTED.match(text, position):
        return escaped.span("body")
    if _WHOLE_LINE_NAME.search(_decoded(name)):
        value = _LINE.match(text, position)
    elif digest := _DIGEST.match(text, position):
        return digest.span()
    elif scheme := _SCHEME.match(text, position):
        start, end = _one_value(text, scheme.end(), name, marked)
        return position, end if end > start else position
    elif text[position : position + 1] in tuple("[{(") and not marked.match(text, position):
        return position, _closing_bracket(text, position)
    else:
        value = _UNQUOTED.match(text, position)
    return position, value.end() if value else position


def _closing_bracket(text: str, position: int) -> int:
    """Return the end of the bracket that opens here, or of the text if it never closes."""
    depth = 0
    for token in _BRACKET_TOKEN.finditer(text, position):
        if token[0] in ("[", "{", "("):
            depth += 1
        elif token[0] in ("]", "}", ")"):
            depth -= 1
            if depth == 0:
                return token.end()
    return len(text)
