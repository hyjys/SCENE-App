"""The black cover for a secondary display on macOS and Linux.

Windows keeps the Win32 cover of scene_blackscreen, which runs on a thread of its
own. Both have the same methods and report the same states.
"""

from __future__ import annotations

from collections.abc import Callable
import os
import shutil
import subprocess

from PySide6.QtCore import QDir, QLockFile, QObject, Qt, QTimer
from PySide6.QtGui import QGuiApplication, QPalette
from PySide6.QtWidgets import QWidget

from scene_displays import choose_secondary, cover_window, list_monitors, show_on
from scene_platform import MACOS, WINDOWS


class _Black(QWidget):
    def __init__(self, closed: Callable[[], None]) -> None:
        super().__init__()
        self._closed = closed
        cover_window(self)
        palette = self.palette()
        palette.setColor(QPalette.ColorRole.Window, Qt.GlobalColor.black)
        self.setPalette(palette)
        self.setStyleSheet("background: black;")

    def closeEvent(self, event) -> None:
        event.ignore()
        QTimer.singleShot(0, self, self._closed)  # The system's own close shortcut turns the cover off.


def _stay_awake() -> subprocess.Popen | None:
    """Keep the displays on for as long as the returned process lives."""
    command = (["caffeinate", "-d", "-i", "-w", str(os.getpid())] if MACOS else
               ["systemd-inhibit", "--what=idle:sleep", "--who=SCENE App", "--why=BlackScreen", "sleep", "infinity"])
    if shutil.which(command[0]) is None:
        return None
    try:
        return subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError:
        return None


class ScreenCover(QObject):
    """States are ``starting``, ``on``, ``waiting``, ``stopping``, ``off`` and ``error``."""

    def __init__(self, callback: Callable[[str, str], None]) -> None:
        super().__init__()
        self._callback = callback
        self._window: _Black | None = None
        self._lock: QLockFile | None = None
        self._awake: subprocess.Popen | None = None
        self._last: tuple[str, str] | None = None
        # Displays also change size or place without coming or going.
        self._watch = QTimer(self)
        self._watch.setInterval(1000)
        self._watch.timeout.connect(self._refresh)
        application = QGuiApplication.instance()
        for changed in (application.screenAdded, application.screenRemoved, application.primaryScreenChanged):
            changed.connect(self._refresh)

    @property
    def running(self) -> bool:
        return self._window is not None

    def _publish(self, state: str, detail: str = "") -> None:
        if self._last != (state, detail):
            self._last = state, detail
            self._callback(state, detail)

    def start(self) -> None:
        if self.running:
            return
        self._publish("starting")
        if choose_secondary(list_monitors()) is None:
            self._publish("error", "no_secondary_monitor")
            return
        self._lock = QLockFile(QDir.tempPath() + "/scene-app-blackscreen.lock")
        if not self._lock.tryLock(0):
            self._lock = None
            self._publish("error", "already_running")
            return
        self._window = _Black(self.stop)
        self._awake = _stay_awake()
        self._watch.start()
        self._refresh()

    def _refresh(self, *_changed) -> None:
        if self._window is None:
            return
        try:
            target = choose_secondary(list_monitors())
            if target is None:
                self._window.hide()
                self._publish("waiting")
            elif not self._window.isVisible() or self._last != ("on", target.device):
                show_on(self._window, target)
                self._publish("on", target.device)
        except OSError as exc:
            self._release()
            self._publish("error", str(exc))

    def _release(self) -> None:
        self._watch.stop()
        window, self._window = self._window, None
        if window is not None:
            window.hide()
            window.deleteLater()
        if self._awake is not None:
            self._awake.terminate()
            self._awake.wait()
            self._awake = None
        if self._lock is not None:
            self._lock.unlock()
            self._lock = None

    def stop(self) -> None:
        if self.running:
            self._publish("stopping")
            self._release()
            self._publish("off")

    def close(self, timeout: float = 3.0) -> bool:
        self.stop()
        return True


def create_blackscreen(callback: Callable[[str, str], None]):
    """The cover for this system. On Windows the callback runs on its worker thread."""
    if WINDOWS:
        from scene_blackscreen import BlackScreenController
        return BlackScreenController(callback)
    return ScreenCover(callback)
