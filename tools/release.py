"""What every build and packaging tool has to agree on."""

from __future__ import annotations

import hashlib
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scene_platform import EXE, MACOS, WINDOWS  # noqa: E402


# The one place for the version is ui_theme.py; a test compares pyproject.toml with it.
VERSION = re.search(r'^VERSION = "([0-9]+(?:\.[0-9]+){1,3})"', (ROOT / "ui_theme.py").read_text(encoding="utf-8"), re.MULTILINE)[1]
SOURCE_URL = f"https://github.com/hyjys/SCENE-App/tree/v{VERSION}"
BUILD, DIST = ROOT / "build", ROOT / "dist"
# The finished application, before it is packed.
STAGE = BUILD / "stage" / ("SCENE App.app" if MACOS else "SCENE-App")
RESOURCES = STAGE / "Contents" / "Resources" if MACOS else STAGE
EXECUTABLE = (STAGE / "Contents" / "MacOS" if MACOS else STAGE) / ("sceneapp" + EXE)
# The main download. Its name is what scene_updates looks for on macOS and Linux.
ARCHIVE = DIST / ("scene-app.zip" if WINDOWS else f"sceneapp-{VERSION}-macos-arm64.dmg" if MACOS else
                  f"sceneapp-{VERSION}-linux-x86_64.tar.xz")
# Linux gets this too: one file that runs without unpacking.
APPIMAGE = DIST / f"sceneapp-{VERSION}-linux-x86_64.AppImage"
LINUX = not (WINDOWS or MACOS)


def digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def write_checksum(path: Path) -> None:
    path.with_name(path.name + ".sha256").write_text(f"{digest(path)}  {path.name}\n", encoding="ascii")
    print(f"Packaged {path} ({path.stat().st_size:,} bytes)", flush=True)


def app_sources() -> dict[str, str]:
    """The application's own modules, to recognise a build from other sources."""
    return {path.name: digest(path) for path in sorted(ROOT.glob("*.py"))}
