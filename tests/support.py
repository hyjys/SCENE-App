"""Shared helpers: the bundled programs, and Qt without a visible window."""

import faulthandler
import os
from pathlib import Path
import shutil
import sys
import time
import unittest

# Nothing appears on the operator's screen, and machines without one can run the tests.
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
if os.environ.get("CI"):  # A test that hangs shows where, instead of using up the job's time.
    faulthandler.dump_traceback_later(240, exit=True)
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from PySide6.QtCore import QEvent, QEventLoop, QPoint, QTimer, Qt  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication, QWidget  # noqa: E402

import backend  # noqa: E402
from ui_theme import prepare_ui  # noqa: E402


FFMPEG = backend.tool_path("ffmpeg")
_PROGRAMS = {name: backend.tool_path(name).relative_to(ROOT / "vendor" / name) for name in ("ffmpeg", "deno", "fluidsynth")}
NO_WINDOW = backend._creation_flags()
LEFT = Qt.MouseButton.LeftButton


def link_tool(workspace: Path, name: str) -> Path:
    """Give an isolated app folder a bundled program without copying it."""
    source, target = ROOT / "vendor" / name, workspace / "vendor" / name
    shutil.copytree(source, target, copy_function=os.link)
    return target / _PROGRAMS[name]


def touch_ffmpeg(workspace: Path) -> Path:
    """An empty stand-in for tests that must never start FFmpeg."""
    path = workspace / FFMPEG.relative_to(ROOT)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.touch()
    return path


class QtCase(unittest.TestCase):
    """Runs the event loop by hand and fails when a slot raised an exception."""

    def setUp(self):
        prepare_ui()
        self.slot_errors = []
        previous = sys.excepthook
        sys.excepthook = lambda kind, error, trace: (self.slot_errors.append(error), previous(kind, error, trace))
        self.addCleanup(self._check_slots, previous)

    def _check_slots(self, previous):
        self.settle()
        sys.excepthook = previous
        self.assertEqual(self.slot_errors, [], "Slots must not fail silently")

    @staticmethod
    def settle():
        """Handle everything that is waiting. A loop of its own, since processEvents()
        does not return on macOS while timers are running."""
        for _ in range(2):
            loop = QEventLoop()
            QTimer.singleShot(1, loop.quit)  # A real timer, so that the others get their turn.
            loop.exec()
            QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete.value)

    def wait(self, condition, seconds=8, message=None):
        deadline = time.monotonic() + seconds
        while not condition() and time.monotonic() < deadline:
            self.settle()
            time.sleep(.003)
        self.assertTrue(condition(), message() if callable(message) else message)

    @staticmethod
    def drag(widget: QWidget, start: tuple[float, float], end: tuple[float, float], *, modifier=Qt.KeyboardModifier.NoModifier):
        first, last = QPoint(*map(round, start)), QPoint(*map(round, end))
        QTest.mousePress(widget, LEFT, modifier, first)
        QTest.mouseMove(widget, last)
        QTest.mouseRelease(widget, LEFT, modifier, last)

    def assert_inside(self, window: QWidget, widget: QWidget):
        """A control is shown completely inside its window."""
        self.assertTrue(widget.isVisible(), widget)
        corner = widget.mapTo(window, QPoint(0, 0))
        self.assertTrue(window.rect().contains(widget.rect().translated(corner)), (widget, corner, widget.size(), window.size()))
        hint = widget.minimumSizeHint()
        self.assertGreaterEqual(widget.width(), hint.width(), widget)
