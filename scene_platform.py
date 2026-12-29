"""What differs between Windows, macOS and Linux, apart from the displays.

Only the standard library is used, so the build tools can import this module too.
"""

from __future__ import annotations

import os
from pathlib import Path
import platform
import sys


WINDOWS, MACOS = sys.platform == "win32", sys.platform == "darwin"
EXE = ".exe" if WINDOWS else ""
# The three systems that vendor manifests and releases name.
TARGET = {"win32": "win32-x86_64", "darwin": "darwin-arm64"}.get(sys.platform, "linux-" + platform.machine())


def user_folder(kind: str) -> Path:
    """Per-user ``config`` or ``cache`` folder, where this system keeps them."""
    home = Path.home()
    if WINDOWS:
        name, fallback = {"config": ("APPDATA", "Roaming"), "cache": ("LOCALAPPDATA", "Local")}[kind]
        return Path(os.environ.get(name) or home / "AppData" / fallback)
    if MACOS:
        return home / "Library" / {"config": "Application Support", "cache": "Caches"}[kind]
    name, fallback = {"config": ("XDG_CONFIG_HOME", ".config"), "cache": ("XDG_CACHE_HOME", ".cache")}[kind]
    return Path(os.environ.get(name) or home / fallback)


def process_running(pid: int) -> bool:
    """Whether a process exists; doubtful cases count as running."""
    if not WINDOWS:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        except OSError:
            pass  # It belongs to another user.
        return True
    import ctypes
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
