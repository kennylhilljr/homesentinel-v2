"""Serves the built UI from its manifest (spec 13.6).

The files that ``manifest.json`` lists are read into memory when the app is built. A request only
looks up a name there, so no request path ever reaches the file system. Authentication runs before
this, as for every route.
"""

import hashlib
import json
import logging
import re
import unicodedata
from pathlib import Path, PurePosixPath
from urllib.parse import unquote_to_bytes

from fastapi import FastAPI
from fastapi.responses import Response
from starlette.types import Receive, Scope, Send

from homesentinel.runtime.peer import ListenerKind

WEB_DIST = Path(__file__).parents[1] / "web_dist"  # written by tools/build_web.py

_INDEX = "index.html"
_HEADERS = {
    "Content-Security-Policy": (
        "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
        "connect-src 'self'; font-src 'self'; frame-ancestors 'none'; base-uri 'none'; "
        "form-action 'self'"
    ),
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
}
# Fixed here, because the table of the system differs from one machine to the next.
_TYPES = {
    ".css": "text/css; charset=utf-8",
    ".html": "text/html; charset=utf-8",
    ".ico": "image/x-icon",
    ".js": "text/javascript; charset=utf-8",
    ".json": "application/json",
    ".png": "image/png",
    ".svg": "image/svg+xml",
    ".webmanifest": "application/manifest+json",
    ".woff2": "font/woff2",
}
_DECODINGS = 8  # a path that is encoded more often than this is not an honest one

_log = logging.getLogger(__name__)


def _load(folder: Path) -> dict[str, bytes]:
    """Return the files of the manifest that are there unchanged; none without a usable one."""
    try:
        manifest = json.loads((folder / "manifest.json").read_bytes())
        entries = dict(manifest.items())
    except FileNotFoundError:
        return {}
    except (OSError, ValueError, AttributeError) as error:
        _log.error("ui_manifest_unreadable error=%s", type(error).__name__)
        return {}
    files, left_out = {}, 0
    for name, digest in entries.items():
        path = PurePosixPath(name)
        try:
            if path.is_absolute() or ".." in path.parts:
                raise ValueError(name)
            content = (folder / path).read_bytes()
        except (OSError, ValueError):
            left_out += 1
            continue
        if hashlib.sha256(content).hexdigest() == digest:
            files[name] = content
        else:
            left_out += 1
    if left_out:
        _log.error("ui_files_left_out count=%d", left_out)
    # Half a UI without its page helps nobody.
    return files if _INDEX in files else {}


def _is_traversal(raw_path: bytes) -> bool:
    """Tell whether the path, decoded as often as it can be, tries to leave its folder."""
    for _ in range(_DECODINGS):
        decoded = unquote_to_bytes(raw_path)
        if decoded == raw_path:
            break
        raw_path = decoded
    else:
        return True
    try:
        # Overlong forms of "." and "/" are not UTF-8; NFKC turns look-alike dots into dots.
        path = unicodedata.normalize("NFKC", raw_path.decode())
    except UnicodeDecodeError:
        return True
    if "\x00" in path or re.search(r"%u[0-9a-fA-F]{4}", path):
        return True
    # Some servers drop what follows ";" in a segment.
    return any(part.partition(";")[0] == ".." for part in re.split(r"[/\\]", path))


def _file_response(name: str, content: bytes) -> Response:
    cache = "public, max-age=31536000, immutable" if name.startswith("assets/") else "no-cache"
    kind = _TYPES.get(PurePosixPath(name).suffix, "application/octet-stream")
    return Response(content, headers=_HEADERS | {"Content-Type": kind, "Cache-Control": cache})


def mount_ui(app: FastAPI) -> None:
    """Serve the UI for the requests that no route takes, on the proxy listener only."""
    files = _load(WEB_DIST)
    not_found = app.router.default  # answers with the JSON 404 of the API

    async def serve(scope: Scope, receive: Receive, send: Send) -> None:
        connection = scope.get("state", {}).get("connection")
        if (
            scope["type"] != "http"
            or scope["method"] not in ("GET", "HEAD")
            or connection is None
            or connection.listener is not ListenerKind.PROXY
            or _is_traversal(scope["raw_path"])
        ):
            await not_found(scope, receive, send)
            return
        path: str = scope["path"]
        name = path.removeprefix("/")
        if path.startswith("/api/") or (name not in files and path.startswith("/assets/")):
            await not_found(scope, receive, send)
            return
        if name not in files:
            name = _INDEX
        if name not in files:  # there is no built UI
            await not_found(scope, receive, send)
            return
        await _file_response(name, files[name])(scope, receive, send)

    app.router.default = serve
