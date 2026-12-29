"""Archive the application's sources and those of everything it is distributed with.

    uv run --group build tools/package_sources.py [--app-only]

dist/ receives the application's source ZIP, the PyPI source distributions of the
locked Python packages, the Qt, MIDI, AppImage and FFmpeg sources, and their checksums. Every
download is checked against uv.lock or vendor/*.json.
"""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import json
from pathlib import Path
import subprocess
import tomllib
import zipfile

from build import license_files
from fetch_vendor import download
from release import BUILD, DIST, ROOT, SOURCE_URL, VERSION, digest, write_checksum


VENDOR = ROOT / "vendor"
CACHE = BUILD / "sources"


def write_zip(name: str, files: dict[str, Path], texts: dict[str, str]) -> None:
    """Pack already compressed sources as they are, and check the result."""
    DIST.mkdir(exist_ok=True)
    output, partial = DIST / name, DIST / (name + ".part")
    try:
        with zipfile.ZipFile(partial, "w") as archive:
            for target, source in files.items():
                packed = source.suffix in {".xz", ".gz", ".bz2", ".zip", ".sf3"}
                archive.write(source, target, compress_type=zipfile.ZIP_STORED if packed else zipfile.ZIP_DEFLATED)
            for target, text in texts.items():
                archive.writestr(target, text, compress_type=zipfile.ZIP_DEFLATED)
        with zipfile.ZipFile(partial) as archive:
            if corrupt := archive.testzip():
                raise RuntimeError(f"Source ZIP integrity check failed: {corrupt}")
        partial.replace(output)
    finally:
        partial.unlink(missing_ok=True)
    write_checksum(output)


def package_app() -> None:
    """Exactly the files under version control, so nothing local can slip in."""
    listed = subprocess.run(["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"], cwd=ROOT,
                            capture_output=True, check=True).stdout.decode("utf-8")
    names = sorted(name for name in listed.split("\0") if name and (ROOT / name).is_file())
    required = {"scene_app.py", "pyproject.toml", "uv.lock", "LICENSE", "tools/build.py", "vendor/FluidR3_GM.sf3", "installer/sceneapp.iss"}
    if missing := required.difference(names):
        raise FileNotFoundError(f"Required source files missing: {sorted(missing)}")
    folder = f"SCENE-App-v{VERSION}"
    manifest = {"application": "SCENE App", "version": VERSION, "source": SOURCE_URL,
                "files": {name: {"bytes": (ROOT / name).stat().st_size, "sha256": digest(ROOT / name)} for name in names}}
    write_zip(f"{folder}-source.zip", {f"{folder}/{name}": ROOT / name for name in names},
              {f"{folder}/SOURCE-MANIFEST.json": json.dumps(manifest, ensure_ascii=False, indent=2) + "\n"})


def package_python() -> None:
    """The source distributions that uv.lock pins. Qt for Python has none; see package_pinned."""
    packages, missing = [], []
    for entry in tomllib.loads((ROOT / "uv.lock").read_text(encoding="utf-8"))["package"]:
        if "registry" not in entry["source"]:
            continue  # This application.
        (packages if "sdist" in entry else missing).append(entry)
    unexpected = {entry["name"] for entry in missing} - {"pyside6-essentials", "pyside6-addons", "pyside6-webengine", "shiboken6"}
    if unexpected:
        raise RuntimeError(f"No source distribution for {sorted(unexpected)}")

    def fetch(entry: dict) -> dict:
        source = entry["sdist"]
        filename = source["url"].rsplit("/", 1)[1]
        path = download(source["url"], CACHE / "python" / filename, source["size"], source["hash"].removeprefix("sha256:"))
        return {"name": entry["name"], "version": entry["version"], "filename": filename, "source_url": source["url"],
                "bytes": source["size"], "sha256": source["hash"].removeprefix("sha256:"), "path": path}

    with ThreadPoolExecutor(max_workers=6) as executor:
        fetched = list(executor.map(fetch, packages))
    files = {}
    for entry in fetched:
        files[f"sources/{entry['name']}/{entry['filename']}"] = entry.pop("path")
        try:
            files.update({f"licenses/{entry['name']}/{name}": path for path, name in license_files(entry["name"])})
        except ModuleNotFoundError:
            pass  # Locked for another Python implementation; not part of a release.
    manifest = {"application": "SCENE App", "version": VERSION, "created_utc": datetime.now(timezone.utc).isoformat(),
                "description": "Unmodified PyPI source distributions of the locked Python packages.", "packages": fetched}
    write_zip(f"third-party-python-sources-v{VERSION}.zip", files,
              {"manifest.json": json.dumps(manifest, ensure_ascii=False, indent=2) + "\n"})


def package_pinned(kind: str, notices: list[Path]) -> None:
    """The sources listed in vendor/<kind>-sources.json."""
    pins = VENDOR / f"{kind}-sources.json"
    entries = json.loads(pins.read_text(encoding="utf-8"))
    with ThreadPoolExecutor(max_workers=4) as executor:
        paths = list(executor.map(lambda entry: download(entry["url"], CACHE / kind / entry["filename"], entry["bytes"], entry["sha256"]), entries))
    files = {f"sources/{path.name}": path for path in paths} | {"manifest.json": pins, "THIRD_PARTY_SOURCES.md": ROOT / "THIRD_PARTY_SOURCES.md"}
    write_zip(f"third-party-{kind}-sources-v{VERSION}.zip", files | {f"licenses/{path.name}": path for path in notices}, {})


def mirror_source(name: str) -> None:
    """Copy upstream's complete corresponding source under its original name."""
    entry = json.loads((VENDOR / f"{name}.json").read_text(encoding="utf-8"))["corresponding_source"]
    write_checksum(download(entry["url"], DIST / entry["filename"], entry["bytes"], entry["sha256"]))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--app-only", action="store_true", help="only the application's own sources")
    args = parser.parse_args()
    package_app()
    if not args.app_only:
        package_python()
        package_pinned("qt", [VENDOR / "LGPL-3.0.txt", VENDOR / "GPL-3.0.txt", VENDOR / "CHROMIUM-LICENSE.txt"])
        package_pinned("midi", [VENDOR / "fluidsynth.json"] + [VENDOR / name for name in (
            "FLUIDSYNTH-LICENSE.txt", "FLUIDR3-LICENSE.txt", "MIDI-DEPENDENCY-LICENSES.txt")])
        package_pinned("appimage", [VENDOR / "appimage.json", VENDOR / "APPIMAGE-RUNTIME-LICENSES.txt"])
        mirror_source("ffmpeg")
        mirror_source("webengine")


if __name__ == "__main__":
    main()
