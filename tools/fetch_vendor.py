"""Prepare the pinned FFmpeg, Deno and FluidSynth programs for this system.

Every archive and extracted file is checked against vendor/*.json. A file that is
already there is verified and never silently replaced. Upstream has no FluidSynth
program for macOS and Linux; tools/build_fluidsynth.py compiles that one.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import shutil
import sys
import tarfile
import tempfile
import urllib.request
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scene_platform import TARGET  # noqa: E402


VENDOR = ROOT / "vendor"


def digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def verify(path: Path, expected: dict) -> None:
    if not path.is_file():
        raise FileNotFoundError(f"Missing vendor file: {path}")
    actual = digest(path)
    if actual != expected["sha256"]:
        raise RuntimeError(f"SHA-256 mismatch ({actual}); leaving the existing file unchanged: {path}")


def download(url: str, destination: Path, size: int, sha256: str) -> Path:
    """Download one pinned file, or reuse an identical one."""
    if destination.is_file() and destination.stat().st_size == size and digest(destination) == sha256:
        return destination
    destination.parent.mkdir(parents=True, exist_ok=True)
    partial = destination.with_name(destination.name + ".part")
    print(f"Downloading {url}", flush=True)
    try:
        request = urllib.request.Request(url, headers={"User-Agent": "SCENE-App-build"})
        with urllib.request.urlopen(request, timeout=60) as response, partial.open("wb") as output:
            received = 0
            while block := response.read(1024 * 1024):
                received += len(block)
                if received > size:
                    raise RuntimeError(f"Larger than its pinned size: {url}")
                output.write(block)
        if received != size or digest(partial) != sha256:
            raise RuntimeError(f"Size or SHA-256 mismatch: {url}")
        partial.replace(destination)
    finally:
        partial.unlink(missing_ok=True)
    return destination


class Archive:
    """The same few operations on a ZIP or a tar archive."""

    def __init__(self, path: Path) -> None:
        self._file = zipfile.ZipFile(path) if zipfile.is_zipfile(path) else tarfile.open(path)
        self._zip = isinstance(self._file, zipfile.ZipFile)

    def __enter__(self) -> Archive:
        return self

    def __exit__(self, *_error) -> None:
        self._file.close()

    def files(self) -> list[str]:
        if self._zip:
            return [name for name in self._file.namelist() if not name.endswith("/")]
        return [member.name for member in self._file.getmembers() if not member.isdir()]

    def copy(self, name: str, target: Path) -> None:
        """Write one member as an ordinary file; a link becomes the file it names."""
        target.parent.mkdir(parents=True, exist_ok=True)
        with (self._file.open(name) if self._zip else self._file.extractfile(name)) as source, target.open("wb") as output:
            shutil.copyfileobj(source, output, length=1024 * 1024)


def fetch(name: str, *, verify_only: bool = False) -> None:
    manifest = json.loads((VENDOR / f"{name}.json").read_text(encoding="utf-8"))
    folder, build = VENDOR / name, manifest["platforms"].get(TARGET)
    if build is None:
        print(f"{manifest['name']}: no upstream program for {TARGET}; run tools/build_fluidsynth.py.", flush=True)
    else:
        for file, expected in build["files"].items():
            if verify_only or (folder / file).exists():
                verify(folder / file, expected)
        notices = manifest.get("notices", [])
        if not all((folder / file).exists() for file in [*build["files"], *notices]):
            if verify_only:
                raise FileNotFoundError(f"Licence notices are missing: {folder}")
            unpack(name, build, notices)
    if "soundfont" in manifest:
        font = manifest["soundfont"]
        if not verify_only and not (folder / font["file"]).exists():
            folder.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(VENDOR / font["file"], folder / font["file"])
        verify(folder / font["file"], font)
    print(f"Verified {manifest['name']} {manifest['version']}: {folder}", flush=True)


def unpack(name: str, build: dict, notices: list[str]) -> None:
    folder = VENDOR / name
    with tempfile.TemporaryDirectory(prefix=f"{name}-", dir=VENDOR) as temporary:
        staging = Path(temporary) / "files"
        path = download(build["archive_url"], Path(temporary) / "archive", build["archive_bytes"], build["archive_sha256"])
        prefix = build["archive_root"] + "/" if build["archive_root"] else ""
        with Archive(path) as archive:
            members = {file: prefix + entry["archive_member"] for file, entry in build["files"].items()}
            for member in archive.files():
                relative = member.removeprefix(prefix)
                if notices and relative.startswith(tuple(notices)):
                    if ".." in PurePosixPath(relative).parts:
                        raise RuntimeError(f"Unsafe archive member: {member}")
                    members[relative] = member
            for relative, member in members.items():
                archive.copy(member, staging / relative)
        for file, expected in build["files"].items():
            verify(staging / file, expected)
            if os.name != "nt":
                (staging / file).chmod(0o755)
        for relative in members:
            target = folder / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            if not target.exists():
                (staging / relative).rename(target)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("names", nargs="*", default=["ffmpeg", "deno", "fluidsynth"])
    parser.add_argument("--verify-only", action="store_true", help="Verify without downloading")
    args = parser.parse_args()
    for name in args.names:
        fetch(name, verify_only=args.verify_only)


if __name__ == "__main__":
    main()
