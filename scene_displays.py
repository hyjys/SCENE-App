"""Which display faces the audience, and how a window covers all of it."""

from __future__ import annotations

from dataclasses import dataclass

from PySide6.QtCore import Qt
from PySide6.QtGui import QGuiApplication, QScreen
from PySide6.QtWidgets import QWidget

from scene_platform import MACOS, WINDOWS


@dataclass(frozen=True)
class Monitor:
    device: str
    left: int
    top: int
    right: int
    bottom: int
    primary: bool

    def contains(self, x: int, y: int) -> bool:
        return self.left <= x < self.right and self.top <= y < self.bottom


def choose_secondary(monitors: list[Monitor]) -> Monitor | None:
    # Never use the primary monitor as a fallback, including in mirror mode.
    secondary = [m for m in monitors if not m.primary
                 and m.right > m.left and m.bottom > m.top]
    return min(secondary, key=lambda m: (
        m.device.upper() != r"\\.\DISPLAY2", m.device.upper())) if secondary else None


def _screen_name(screen: QScreen) -> str:
    # Two projectors of one model share a name, so their place tells them apart.
    area = screen.geometry()
    return f"{screen.name()} ({area.x()}, {area.y()})"


def list_monitors() -> list[Monitor]:
    """Every display: physical pixels on Windows, Qt's desktop coordinates elsewhere."""
    if WINDOWS:
        from scene_blackscreen import list_monitors as native
        return native()
    primary, monitors = QGuiApplication.primaryScreen(), []
    for screen in QGuiApplication.screens():
        area = screen.geometry()
        monitors.append(Monitor(_screen_name(screen), area.x(), area.y(), area.x() + area.width(), area.y() + area.height(),
                                screen is primary or screen.geometry() == primary.geometry()))
    return monitors


def cover_window(widget: QWidget, *, takes_keys: bool = False) -> None:
    """Make a window that stays on top and appears without taking the keyboard from the operator.

    With ``takes_keys`` a click on it still lets it receive keys.
    """
    flags = (Qt.WindowType.Window | Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint
             | Qt.WindowType.NoDropShadowWindowHint)
    widget.setWindowFlags(flags if takes_keys else flags | Qt.WindowType.WindowDoesNotAcceptFocus)
    widget.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
    widget.setCursor(Qt.CursorShape.BlankCursor)


def show_on(widget: QWidget, monitor: Monitor) -> None:
    """Show a window over all of a display, menu bar and dock included."""
    if WINDOWS:
        _place_windows(widget, monitor)
        return
    screen = next((s for s in QGuiApplication.screens() if _screen_name(s) == monitor.device), None)
    if screen is None:
        raise OSError(f"Display disappeared: {monitor.device}")
    widget.winId()  # Creates the native window, which the next lines need.
    widget.windowHandle().setScreen(screen)
    widget.setGeometry(screen.geometry())
    if MACOS:
        # Native full screen would animate into a separate Space.
        widget.show()
        _raise_above_menu_bar(widget)
    else:
        widget.showFullScreen()  # Wayland lets only the compositor choose a position.


def _place_windows(widget: QWidget, monitor: Monitor) -> None:
    import ctypes
    from ctypes import wintypes
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
                                    ctypes.c_int, ctypes.c_int, wintypes.UINT]
    user32.SetWindowPos.restype = wintypes.BOOL
    hwnd = int(widget.winId())

    def place() -> None:
        # Physical monitor coordinates, including negative origins and mixed DPI.
        # SWP_NOACTIVATE: the operator's window keeps the keyboard.
        if not user32.SetWindowPos(hwnd, wintypes.HWND(-1), monitor.left, monitor.top,
                                   monitor.right - monitor.left, monitor.bottom - monitor.top, 0x0010):
            raise ctypes.WinError(ctypes.get_last_error())

    place()  # Appear on the right display at once.
    widget.show()
    # Showing gives the window Qt's default size, and reaching a display with
    # another scale resizes it as well, so the size has to be set again.
    place()
    place()


def _raise_above_menu_bar(widget: QWidget) -> None:
    """Use the screen saver's window level, and stay visible in every Space."""
    import ctypes
    import ctypes.util
    objc = ctypes.CDLL(ctypes.util.find_library("objc"))
    objc.sel_registerName.restype, objc.sel_registerName.argtypes = ctypes.c_void_p, [ctypes.c_char_p]

    def send(target: int, message: bytes, *values: int) -> int:
        kinds = [ctypes.c_void_p, ctypes.c_void_p, *[ctypes.c_long] * len(values)]
        call = ctypes.cast(objc.objc_msgSend, ctypes.CFUNCTYPE(ctypes.c_void_p, *kinds))
        return call(target, objc.sel_registerName(message), *values)

    window = send(int(widget.winId()), b"window")
    send(window, b"setLevel:", 1000)
    send(window, b"setCollectionBehavior:", 1 << 0 | 1 << 4 | 1 << 8)  # All Spaces, stationary, beside full screen apps.
