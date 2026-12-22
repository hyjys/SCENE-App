"""Fetch the pinned TAS-FFMPEG Windows build, checking every SHA-256 hash.

The build is shared: ffmpeg.exe needs the DLLs beside it, so all of them live in
vendor/ffmpeg together with their licence texts. Existing files are verified and
never silently overwritten. vendor/ffmpeg.json records source provenance.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import shutil
import tempfile
import urllib.request
import zipfile


ROOT = Path(__file__).resolve().parents[1]
VENDOR = ROOT / "vendor"
MANIFEST = VENDOR / "ffmpeg.json"


def digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def verify_file(path: Path, expected: dict) -> None:
    if not path.is_file():
        raise FileNotFoundError(f"FFmpeg file is missing: {path}")
    if path.stat().st_size != expected["bytes"]:
        raise RuntimeError(f"FFmpeg size mismatch; leaving existing file unchanged: {path}")
    actual = digest(path)
    if actual != expected["sha256"]:
        raise RuntimeError(f"FFmpeg SHA-256 mismatch ({actual}); leaving file unchanged: {path}")


def download_archive(manifest: dict, destination: Path) -> None:
    print(f"Downloading FFmpeg {manifest['version']} from TAS-FFMPEG...", flush=True)
    request = urllib.request.Request(manifest["archive_url"], headers={"User-Agent": "SCENE-App-build"})
    with urllib.request.urlopen(request, timeout=60) as response, destination.open("wb") as output:
        shutil.copyfileobj(response, output, length=1024 * 1024)
    if destination.stat().st_size != manifest["archive_bytes"]:
        raise RuntimeError(f"FFmpeg archive size mismatch: {destination.stat().st_size} bytes")
    actual = digest(destination)
    if actual != manifest["archive_sha256"]:
        raise RuntimeError(f"FFmpeg archive SHA-256 mismatch: {actual}")


def extract(archive: zipfile.ZipFile, manifest: dict, staging: Path) -> list[str]:
    """Copy the listed binaries and every licence notice; return their relative names."""
    prefix = manifest["archive_root"] + "/"
    members = {f"{prefix}bin/{name}": name for name in manifest["files"]}
    for member in archive.namelist():
        name = member.removeprefix(prefix)
        if not member.endswith("/") and name.startswith(tuple(manifest["notices"])):
            if ".." in PurePosixPath(name).parts:
                raise RuntimeError(f"Unsafe FFmpeg archive member: {member}")
            members[member] = name
    for member, name in members.items():
        target = staging / name
        target.parent.mkdir(parents=True, exist_ok=True)
        with archive.open(member) as source, target.open("wb") as output:
            shutil.copyfileobj(source, output, length=1024 * 1024)
    return list(members.values())


def fetch(destination: Path, manifest: dict, *, verify_only: bool = False) -> None:
    for name, expected in manifest["files"].items():
        if verify_only or (destination / name).exists():
            verify_file(destination / name, expected)
    complete = (all((destination / name).exists() for name in manifest["files"])
                and all((destination / name).exists() for name in manifest["notices"]))
    if not complete:
        if verify_only:
            raise FileNotFoundError(f"FFmpeg licence notices are missing: {destination}")
        destination.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="ffmpeg-download-", dir=destination.parent) as temporary:
            staging = Path(temporary) / "files"
            download_archive(manifest, Path(temporary) / "ffmpeg.zip")
            with zipfile.ZipFile(Path(temporary) / "ffmpeg.zip") as archive:
                names = extract(archive, manifest, staging)
            for name, expected in manifest["files"].items():
                verify_file(staging / name, expected)
            for name in names:
                target = destination / name
                target.parent.mkdir(parents=True, exist_ok=True)
                try:
                    os.rename(staging / name, target)
                except FileExistsError:
                    if name in manifest["files"]:  # Created by another process during the download.
                        verify_file(target, manifest["files"][name])
    print(f"Verified FFmpeg {manifest['version']}: {destination}", flush=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=VENDOR / "ffmpeg")
    parser.add_argument("--verify-only", action="store_true", help="Verify without downloading")
    args = parser.parse_args()
    manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
    fetch(args.output.resolve(), manifest, verify_only=args.verify_only)


if __name__ == "__main__":
    main()
