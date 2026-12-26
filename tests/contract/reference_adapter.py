"""A small adapter and its fake vendor, which exist only to exercise the runner.

The adapter answers to the name ``deco``, because a secret store accepts only registered names.
"""

import json
from typing import Any, ClassVar

import httpx

from homesentinel.adapters.base import (
    AdapterContext,
    AuthError,
    Capability,
    ProtocolError,
    RateLimited,
    SessionExpired,
    TransientError,
    VerifyStatus,
    WriteResult,
)
from homesentinel.timeutil import Clock

URL = "http://192.0.2.1"


class ReferenceFake:
    """A vendor with one session, one password and one value. It answers over HTTP."""

    def __init__(self, clock: Clock, password: str) -> None:
        self._clock = clock
        self._password = password
        self._session = 0
        self._valid = False
        self._failures: dict[str, tuple[str, str]] = {}
        self.contacts: list[int] = []
        self.logins: list[int] = []
        self.reads = 0
        self.value = "off"
        self.ignore_writes = False
        self.hide_writes = False
        self._hidden = False
        self.retry_after = "120"
        self.transport = httpx.MockTransport(self._answer)

    def fail_logins(self, kind: str | None, text: str = "") -> None:
        self._fail("login", kind, text)

    def fail_reads(self, kind: str | None, text: str = "") -> None:
        self._fail("state", kind, text)

    def expire_session(self) -> None:
        self._valid = False

    def _fail(self, path: str, kind: str | None, text: str) -> None:
        self._failures.pop(path, None)
        if kind is not None:
            self._failures[path] = (kind, text)

    async def _answer(self, request: httpx.Request) -> httpx.Response:
        now = self._clock.now_ms()
        self.contacts.append(now)
        path = request.url.path.strip("/")
        if path == "login":
            self.logins.append(now)
        kind, text = self._failures.get(path, ("", ""))
        if kind == "auth":
            return httpx.Response(401, text=text)
        if kind == "transient":
            return httpx.Response(503, text=text)
        if kind == "protocol":
            return httpx.Response(200, text=f"<html>{text}</html>")
        if kind == "rate_limited":
            return httpx.Response(429, text=text, headers={"Retry-After": self.retry_after})
        if path == "login":
            if json.loads(request.content)["password"] != self._password:
                return httpx.Response(401)
            self._session += 1
            self._valid = True
            return httpx.Response(200, json={"session": self._session})
        if not self._valid or request.headers["X-Session"] != str(self._session):
            return httpx.Response(440)
        if request.method == "PUT":
            self._hidden = self.hide_writes
            if not self.ignore_writes:
                self.value = json.loads(request.content)["value"]
            return httpx.Response(200, json={})
        self.reads += 1
        return httpx.Response(200, json={"value": None if self._hidden else self.value})


class ReferenceAdapter:
    name: ClassVar[str] = "deco"

    def __init__(self) -> None:
        self.ctx: AdapterContext[Any]
        self.stopped = False
        self._session = ""

    async def start(self, ctx: AdapterContext[Any]) -> None:
        self.ctx = ctx

    async def stop(self) -> None:
        self.stopped = True

    async def login(self) -> None:
        body = {"password": await self.ctx.secret("password")}
        self._session = str((await self._send("POST", "/login", body))["session"])

    async def probe(self) -> None:
        await self.read()

    async def capabilities(self) -> list[Capability]:
        return [
            Capability("reference.value.read", "read", True, None, None),
            Capability("reference.value.write", "write", True, None, None),
        ]

    async def read(self) -> str:
        await self.ctx.ensure_login()
        return str((await self._send("GET", "/state"))["value"])

    async def write(self, value: str = "on") -> WriteResult:
        await self.ctx.ensure_login()
        await self._send("PUT", "/state", {"value": value})
        observed = (await self._send("GET", "/state"))["value"]
        if observed is None:  # the device does not tell
            return WriteResult(VerifyStatus.UNVERIFIED, {"value": value}, None, None, None)
        status = VerifyStatus.VERIFIED if observed == value else VerifyStatus.FAILED
        return WriteResult(status, {"value": value}, {"value": observed}, None, None)

    async def _send(self, method: str, path: str, body: object = None) -> dict[str, Any]:
        response = await self.ctx.http.request(
            method, URL + path, json=body, headers={"X-Session": self._session}
        )
        status, text = response.status_code, response.text
        if status == 401:
            raise AuthError(message=text, status=status)
        if status == 440:
            raise SessionExpired(message=text, status=status)
        if status == 429:
            hint = float(response.headers["Retry-After"])
            raise RateLimited(message=text, status=status, retry_after_s=hint)
        if status >= 500:
            raise TransientError(message=text, status=status)
        try:
            answer: dict[str, Any] = response.json()
        except ValueError as error:
            raise ProtocolError(message=text) from error
        return answer
