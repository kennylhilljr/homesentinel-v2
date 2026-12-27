"""The built UI: tools/build_web.py and api/static.py (spec 13.6)."""

import hashlib
import importlib.util
import json
import shutil
import tomllib
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from types import ModuleType

import pytest

from homesentinel.api import static
from homesentinel.config.loader import load_settings
from tests.service import HOSTNAME, IDENTITY, Service, code, service_folder

ROOT = Path(__file__).parents[2]

INDEX = b'<!doctype html><div id="root"></div><script src="/assets/app-1a2b.js"></script>'
SCRIPT = b"console.log('ui');"
DIST = {
    "index.html": INDEX,
    "assets/app-1a2b.js": SCRIPT,
    "assets/app-1a2b.css": b"body{}",
    "favicon.svg": b"<svg/>",
}
CSP = (
    "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
    "connect-src 'self'; font-src 'self'; frame-ancestors 'none'; base-uri 'none'; "
    "form-action 'self'"
)
SECURITY_HEADERS = {
    "Content-Security-Policy": CSP,
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
}


def _build_tool() -> ModuleType:
    spec = importlib.util.spec_from_file_location("build_web", ROOT / "tools/build_web.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _dist(folder: Path, files: dict[str, bytes]) -> Path:
    for name, content in files.items():
        (folder / name).parent.mkdir(parents=True, exist_ok=True)
        (folder / name).write_bytes(content)
    return folder


@pytest.fixture
def built(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A built UI in a folder of its own, which the service serves."""
    target = tmp_path / "web_dist"
    _build_tool().build(_dist(tmp_path / "dist", DIST), target)
    monkeypatch.setattr(static, "WEB_DIST", target)
    return target


@asynccontextmanager
async def _service(tmp_path: Path) -> AsyncIterator[Service]:
    # TCP, so that a raw request can be written; the fake peer hook needs the owner of it.
    async with service_folder(tmp_path) as service:
        await service.start()
        yield service


async def _raw_get(service: Service, target: str) -> tuple[int, bytes]:
    """Send a path exactly as written; an HTTP client would resolve its dot segments."""
    async with service.proxy(IDENTITY) as client:
        response = await client.get("/", extensions={"target": target.encode()})
    return response.status_code, response.content


@pytest.mark.at("AT-PLAT-42")
async def test_at_plat_42_the_ui_loads_without_node_and_traversal_gets_404(
    tmp_path: Path, built: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    empty = tmp_path / "empty"
    empty.mkdir()
    (tmp_path / "secret.txt").write_text("outside the build folder")
    async with _service(tmp_path) as service:
        monkeypatch.setenv("PATH", str(empty))
        assert shutil.which("node") is None
        async with service.proxy(IDENTITY) as client:
            page = await client.get("/")
            script = await client.get("/assets/app-1a2b.js")
        assert (page.status_code, page.content) == (200, INDEX)
        assert (script.status_code, script.content) == (200, SCRIPT)
        for target in ("/../secret.txt", "/assets/../../secret.txt", "/%2e%2e/secret.txt"):
            status, body = await _raw_get(service, target)
            assert status == 404 and b"outside" not in body, target


@pytest.mark.parametrize(
    "target",
    [
        "/..",
        "/../index.html",
        "/devices/..",
        "/assets/..%2f..%2findex.html",
        "/assets/%2E%2E/index.html",
        "/%2e./x",
        "/%252e%252e/x",
        "/%25252525252525252525252e/x",
        "/..%5c..%5cx",
        "/a\\..\\x",
        "/%c0%ae%c0%ae/x",
        "/%c0%af",
        "/%u002e%u002e/x",
        "/%ef%bc%8e%ef%bc%8e/x",
        "/%e2%80%a5/x",
        "/..;/x",
        "/x%00",
        "/api/v1/../../x",
    ],
)
async def test_traversal_in_any_encoding_gets_404(tmp_path: Path, built: Path, target: str) -> None:
    async with _service(tmp_path) as service:
        status, body = await _raw_get(service, target)
    assert status == 404 and body != INDEX


async def test_cache_and_security_headers(tmp_path: Path, built: Path) -> None:
    async with _service(tmp_path) as service, service.proxy(IDENTITY) as client:
        for path, kind, cache in [
            ("/", "text/html; charset=utf-8", "no-cache"),
            ("/devices/dev_1", "text/html; charset=utf-8", "no-cache"),
            ("/assets/app-1a2b.js", "text/javascript; charset=utf-8", "immutable"),
            ("/assets/app-1a2b.css", "text/css; charset=utf-8", "immutable"),
            ("/favicon.svg", "image/svg+xml", "no-cache"),
        ]:
            answer = await client.get(path)
            head = await client.head(path)
            assert (answer.status_code, head.status_code, head.content) == (200, 200, b""), path
            assert head.headers["Content-Length"] == str(len(answer.content))
            assert answer.headers["Content-Type"] == kind
            if cache == "immutable":
                cache = "public, max-age=31536000, immutable"
            assert answer.headers["Cache-Control"] == cache
            for name, value in SECURITY_HEADERS.items():
                assert answer.headers[name] == value


async def test_the_path_rules(tmp_path: Path, built: Path) -> None:
    async with _service(tmp_path) as service, service.proxy(IDENTITY) as client:
        for path in ("/", "/index.html", "/devices", "/alerts/events", "/assets", "/api"):
            assert (await client.get(path)).content == INDEX, path
        for path in ("/assets/gone.js", "/assets/", "/%61ssets/gone.js"):
            answer = await client.get(path)
            assert code(answer) == (404, "not_found"), path
        for path in ("/api/", "/api/v1/nothing", "/api/v2/status"):
            assert code(await client.get(path)) == (404, "not_found"), path
        assert (await client.get("/api/v1/status")).status_code == 200
        writes = {"Origin": f"https://{HOSTNAME}", "X-HS-CSRF": "1"}
        assert code(await client.post("/devices", headers=writes)) == (404, "not_found")


async def test_the_ui_needs_an_allowlisted_identity_on_the_proxy_listener(
    tmp_path: Path, built: Path
) -> None:
    async with _service(tmp_path) as service:
        for path in ("/", "/assets/app-1a2b.js"):
            async with service.proxy() as client:
                assert code(await client.get(path)) == (401, "unauthenticated")
            async with service.proxy({"Tailscale-User-Login": "guest@example.invalid"}) as client:
                assert code(await client.get(path)) == (403, "forbidden")
            async with service.local() as client:
                assert code(await client.get(path)) == (401, "unauthenticated")
            # A token opens the API of the local listener; the UI is not served there.
            async with service.local(service.cli_token) as client:
                assert code(await client.get(path)) == (404, "not_found")


def _no_manifest(target: Path) -> None:
    (target / "manifest.json").unlink()


def _broken_manifest(target: Path) -> None:
    (target / "manifest.json").write_text("[")


def _wrong_shape(target: Path) -> None:
    (target / "manifest.json").write_text('["index.html"]')


def _changed_index(target: Path) -> None:
    (target / "index.html").write_text("changed after the build")


@pytest.mark.parametrize("damage", [_no_manifest, _broken_manifest, _wrong_shape, _changed_index])
async def test_without_a_usable_manifest_the_ui_is_404_and_the_api_works(
    tmp_path: Path, built: Path, damage: object
) -> None:
    assert callable(damage)
    damage(built)
    async with _service(tmp_path) as service, service.proxy(IDENTITY) as client:
        for path in ("/", "/index.html", "/devices"):
            assert code(await client.get(path)) == (404, "not_found"), path
        assert (await client.get("/api/v1/status")).status_code == 200


async def test_only_files_of_the_manifest_with_their_hash_are_served(
    tmp_path: Path, built: Path
) -> None:
    (built / "assets/extra.js").write_text("not listed")
    (built / "favicon.svg").write_text("changed after the build")
    (built / "assets/app-1a2b.css").unlink()
    (tmp_path / "outside.js").write_bytes(SCRIPT)
    manifest = json.loads((built / "manifest.json").read_text())
    manifest["assets/../../outside.js"] = hashlib.sha256(SCRIPT).hexdigest()
    (built / "manifest.json").write_text(json.dumps(manifest))
    async with _service(tmp_path) as service:
        async with service.proxy(IDENTITY) as client:
            for path in ("/assets/extra.js", "/assets/app-1a2b.css"):
                assert code(await client.get(path)) == (404, "not_found"), path
            assert (await client.get("/favicon.svg")).content == INDEX
            assert (await client.get("/manifest.json")).content == INDEX
            assert (await client.get("/assets/app-1a2b.js")).content == SCRIPT
        assert (await _raw_get(service, "/assets/../../outside.js"))[0] == 404


def test_build_web_writes_the_hashes_and_replaces_the_old_files(tmp_path: Path) -> None:
    tool = _build_tool()
    dist, target = _dist(tmp_path / "dist", DIST), tmp_path / "web_dist"
    _dist(target, {"assets/old.js": b"old"})
    tool.build(dist, target)
    assert json.loads((target / "manifest.json").read_text()) == {
        name: hashlib.sha256(content).hexdigest() for name, content in DIST.items()
    }
    found = {path.relative_to(target).as_posix() for path in target.rglob("*") if path.is_file()}
    assert found == {*DIST, "manifest.json"}


@pytest.mark.parametrize("files", [{}, {"assets/a.js": b""}, {**DIST, "manifest.json": b"{}"}])
def test_build_web_refuses_a_folder_that_is_no_build(
    tmp_path: Path, files: dict[str, bytes]
) -> None:
    target = _dist(tmp_path / "web_dist", {"index.html": b"old"})
    dist = _dist(tmp_path / "dist", files)
    with pytest.raises(SystemExit):
        _build_tool().build(dist, target)
    assert (target / "index.html").read_bytes() == b"old"


@pytest.mark.skipif(
    not (static.WEB_DIST / "manifest.json").exists(), reason="the UI is not built here"
)
async def test_the_real_build_is_served(tmp_path: Path) -> None:
    manifest = json.loads((static.WEB_DIST / "manifest.json").read_text())
    async with _service(tmp_path) as service, service.proxy(IDENTITY) as client:
        for name, digest in manifest.items():
            answer = await client.get(f"/{name}")
            assert hashlib.sha256(answer.content).hexdigest() == digest, name


def test_the_e2e_settings_are_valid(tmp_path: Path) -> None:
    path = ROOT / "web/e2e/settings.e2e.toml"
    assert tomllib.loads(path.read_text())
    loaded = load_settings(environ={"HOME": str(tmp_path)}, path=path, for_serve=True)
    loaded.require("site.subnet", "router.host")
    server, auth = loaded.settings.server, loaded.settings.auth
    assert (server.port, server.proxy_port, server.proxy_listener) == (18765, 18766, "tcp")
    assert loaded.settings.runtime.adapters == "fake"
    assert auth.overlay_allowed_logins == ["e2e-owner@example.invalid"]
    assert auth.extra_allowed_origins == ["http://127.0.0.1:18766"]
