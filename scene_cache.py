"""Session folders for decoded PCM, reclaimed even after a crash or power loss."""

from __future__ import annotations

import os
from pathlib import Path
import re
import tempfile

from scene_platform import process_running


_PREFIX = "sceneapp-audio-"


def new_directory() -> Path:
    """Create a folder whose name records the process that owns it."""
    return Path(tempfile.mkdtemp(prefix=f"{_PREFIX}{os.getpid()}-"))


def clear(directory: Path) -> None:
    """Remove a session folder.

    Only cache files with this module's exact naming are removed. No recursive
    deletion or source path is involved.
    """
    try:
        for output in directory.iterdir():
            if re.fullmatch(r"[0-9a-f]{32,64}(\.[0-9]+)?\.wav", output.name):
                try:
                    output.unlink()
                except OSError:
                    pass
        directory.rmdir()
    except OSError:
        pass


def clear_abandoned(parent: Path) -> None:
    """A crash leaves a whole show as PCM; reclaim that space from ended processes."""
    for directory in parent.glob(_PREFIX + "*"):
        owner = re.fullmatch(re.escape(_PREFIX) + r"([0-9]+)-\w+", directory.name)
        if owner and int(owner[1]) != os.getpid() and not process_running(int(owner[1])):
            clear(directory)
