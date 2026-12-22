"""Shared access to the bundled FFmpeg, which only runs beside its DLLs."""

import os
from pathlib import Path


FFMPEG = Path(__file__).resolve().parents[1] / "vendor" / "ffmpeg" / "ffmpeg.exe"


def link_ffmpeg(workspace: Path) -> Path:
    """Give an isolated app folder the bundled FFmpeg without copying it."""
    folder = workspace / "vendor" / "ffmpeg"
    folder.mkdir(parents=True)
    for source in FFMPEG.parent.iterdir():
        if source.is_file():
            os.link(source, folder / source.name)
    return folder / FFMPEG.name


def touch_ffmpeg(workspace: Path) -> Path:
    """An empty stand-in for tests that must never start FFmpeg."""
    path = workspace / "vendor" / "ffmpeg" / FFMPEG.name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.touch()
    return path
