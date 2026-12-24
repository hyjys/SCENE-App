"""Session folders for decoded PCM, reclaimed even after a crash or power loss."""

from __future__ import annotations

import ctypes
import os
from pathlib import Path
import re
import sys
import tempfile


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


def _process_running(pid: int) -> bool:
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.restype = ctypes.c_void_p
    kernel32.GetExitCodeProcess.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_ulong)]
    kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
    handle = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return ctypes.get_last_error() != 87  # ERROR_INVALID_PARAMETER: no such process.
    try:
        code = ctypes.c_ulong()
        return not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)) or code.value == 259  # STILL_ACTIVE
    finally:
        kernel32.CloseHandle(handle)


def clear_abandoned(parent: Path) -> None:
    """A crash leaves a whole show as PCM; reclaim that space from ended processes."""
    if sys.platform != "win32":
        return
    for directory in parent.glob(_PREFIX + "*"):
        owner = re.fullmatch(re.escape(_PREFIX) + r"([0-9]+)-\w+", directory.name)
        if owner and int(owner[1]) != os.getpid() and not _process_running(int(owner[1])):
            clear(directory)
