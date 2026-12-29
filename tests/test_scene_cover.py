"""The Qt cover of macOS and Linux, on Qt's invisible platform."""

import os
import subprocess
import sys
import unittest
from unittest.mock import Mock, patch

from support import ROOT, QtCase
from PySide6.QtWidgets import QApplication

import scene_cover
import scene_displays
from scene_displays import Monitor, choose_secondary

PRIMARY = Monitor("Main (0, 0)", 0, 0, 1920, 1080, True)
SECOND = Monitor("Projector (1920, 0)", 1920, 0, 3200, 720, False)


class ScreenCoverTests(QtCase):
    def setUp(self):
        super().setUp()
        self.monitors = [PRIMARY, SECOND]
        self.states = []
        self.awake = Mock()
        for name, value in (("list_monitors", lambda: self.monitors), ("_stay_awake", lambda: self.awake),
                            ("show_on", lambda window, _monitor: window.show())):
            change = patch.object(scene_cover, name, value)
            change.start()
            self.addCleanup(change.stop)
        self.cover = scene_cover.ScreenCover(lambda state, detail: self.states.append((state, detail)))
        self.addCleanup(self.cover.close)

    def test_on_and_off_cover_only_the_secondary_display_and_let_it_sleep_again(self):
        self.cover.start()
        self.cover.start()
        self.assertTrue(self.cover.running)
        self.assertTrue(self.cover._window.isVisible())
        self.cover.stop()
        self.cover.stop()
        self.assertEqual(self.states, [("starting", ""), ("on", SECOND.device), ("stopping", ""), ("off", "")])
        self.awake.terminate.assert_called_once()

    def test_unplugging_hides_the_cover_until_a_display_returns(self):
        self.cover.start()
        window = self.cover._window
        self.monitors = [PRIMARY]
        self.cover._refresh()
        self.cover._refresh()
        self.assertFalse(window.isVisible())
        self.monitors = [PRIMARY, SECOND]
        self.cover._refresh()
        self.assertTrue(window.isVisible())
        self.assertEqual([state for state, _detail in self.states], ["starting", "on", "waiting", "on"])

    def test_without_a_secondary_display_nothing_is_shown(self):
        self.monitors = [PRIMARY]
        self.cover.start()
        self.assertFalse(self.cover.running)
        self.assertEqual(self.states[-1], ("error", "no_secondary_monitor"))

    def test_a_second_cover_is_refused_and_the_systems_close_command_turns_off(self):
        self.cover.start()
        other_states = []
        other = scene_cover.ScreenCover(lambda state, detail: other_states.append((state, detail)))
        with patch.object(scene_cover, "QLockFile") as lock:  # One process may lock a file twice.
            lock.return_value.tryLock.return_value = False
            other.start()
        self.assertEqual(other_states[-1], ("error", "already_running"))
        self.cover._window.close()
        self.wait(lambda: not self.cover.running)
        self.assertEqual(self.states[-1], ("off", ""))


class DisplayTests(QtCase):
    def test_displays_are_listed_from_qt_and_the_primary_one_is_never_chosen(self):
        with patch.object(scene_displays, "WINDOWS", False):
            monitors = scene_displays.list_monitors()
        self.assertEqual(len(monitors), len(QApplication.screens()))
        self.assertTrue(monitors[0].primary)
        self.assertGreater(monitors[0].right, monitors[0].left)
        self.assertIsNone(choose_secondary(monitors[:1]))


@unittest.skipUnless(sys.platform == "win32", "Native window placement")
class NativePlacementTests(unittest.TestCase):
    def test_a_new_window_covers_exactly_the_chosen_area(self):
        """Qt once restored its default size, which offscreen tests cannot notice."""
        script = """
import ctypes, sys
from ctypes import wintypes
sys.path.insert(0, sys.argv[1])
from ui_theme import prepare_ui
app = prepare_ui()
from scene_cover import _Black
from scene_displays import Monitor, show_on
from scene_projector import ProjectorWindow
for window in (ProjectorWindow(lambda: None), _Black(lambda: None)):
    for area in ((0, 0, 61, 31), (10, 5, 50, 37)):
        show_on(window, Monitor("test", *area, False))
        app.processEvents()
        found = wintypes.RECT()
        ctypes.windll.user32.GetWindowRect(wintypes.HWND(int(window.winId())), ctypes.byref(found))
        assert (found.left, found.top, found.right, found.bottom) == area, (type(window), area, (found.left, found.top, found.right, found.bottom))
    window.hide()
"""
        environment = {**os.environ, "QT_QPA_PLATFORM": "windows"}
        result = subprocess.run([sys.executable, "-c", script, str(ROOT)], env=environment, capture_output=True, text=True, timeout=60)
        self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == "__main__":
    unittest.main()
