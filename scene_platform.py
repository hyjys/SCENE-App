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


def register_font(path: Path) -> None:
    """Make macOS itself know a bundled font, for this process only.

    Nanum Gothic is on Apple's list of fonts to download. When a character is
    missing from it, for example an emoji, Qt asks macOS for the family by name,
    which would wait for that download although Qt already has the file.
    """
    if not MACOS:
        return
    import ctypes
    foundation = ctypes.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
    text = ctypes.CDLL("/System/Library/Frameworks/CoreText.framework/CoreText")
    foundation.CFURLCreateFromFileSystemRepresentation.argtypes = (ctypes.c_void_p, ctypes.c_char_p, ctypes.c_long, ctypes.c_bool)
    foundation.CFURLCreateFromFileSystemRepresentation.restype = ctypes.c_void_p
    foundation.CFRelease.argtypes = (ctypes.c_void_p,)
    foundation.CFRelease.restype = None
    text.CTFontManagerRegisterFontsForURL.argtypes = (ctypes.c_void_p, ctypes.c_uint32, ctypes.c_void_p)
    text.CTFontManagerRegisterFontsForURL.restype = ctypes.c_bool
    name = os.fsencode(path)
    url = foundation.CFURLCreateFromFileSystemRepresentation(None, name, len(name), False)
    if url:
        text.CTFontManagerRegisterFontsForURL(url, 1, None)  # 1: this process
        foundation.CFRelease(url)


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
