"""Copy the built UI into the package and write its manifest (spec 13.6).

    python tools/build_web.py    after `npm --prefix web run build`

``web/dist`` becomes ``src/homesentinel/web_dist``, with ``manifest.json``: the path of each file
and its SHA-256. The service serves only what the manifest lists. It uses only the standard library.
"""

import hashlib
import json
import shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DIST = ROOT / "web" / "dist"
TARGET = ROOT / "src" / "homesentinel" / "web_dist"
MANIFEST = "manifest.json"


def build(dist: Path, target: Path) -> int:
    """Replace ``target`` with a copy of ``dist`` and its manifest. Returns the number of files."""
    if not (dist / "index.html").is_file():
        raise SystemExit(f"{dist} has no index.html; run `npm --prefix web run build` first")
    if (dist / MANIFEST).exists():
        raise SystemExit(f"{dist} already has a {MANIFEST}, which this tool writes")
    if target.exists():
        shutil.rmtree(target)
    shutil.copytree(dist, target)
    hashes = {
        path.relative_to(target).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted(target.rglob("*"))
        if path.is_file()
    }
    (target / MANIFEST).write_text(json.dumps(hashes, indent=2, sort_keys=True) + "\n")
    return len(hashes)


def main() -> None:
    count = build(DIST, TARGET)
    print(f"build_web: {count} files in {TARGET.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
