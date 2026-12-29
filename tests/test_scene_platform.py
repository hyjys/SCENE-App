"""Folders and processes on the three systems."""

import os
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

import scene_platform as platform


class PlatformTests(unittest.TestCase):
    def folders(self, windows, macos, **environment):
        with patch.object(platform, "WINDOWS", windows), patch.object(platform, "MACOS", macos), \
                patch.dict(os.environ, environment), patch.object(Path, "home", return_value=Path("/home/op")):
            return platform.user_folder("config").as_posix(), platform.user_folder("cache").as_posix()

    def test_each_system_keeps_settings_and_caches_in_its_own_place(self):
        self.assertEqual(self.folders(True, False, APPDATA="C:/Roaming", LOCALAPPDATA="C:/Local"), ("C:/Roaming", "C:/Local"))
        self.assertEqual(self.folders(False, True), ("/home/op/Library/Application Support", "/home/op/Library/Caches"))
        self.assertEqual(self.folders(False, False, XDG_CONFIG_HOME="", XDG_CACHE_HOME="/fast"), ("/home/op/.config", "/fast"))

    @unittest.skipUnless(platform.MACOS, "macOS would download the font")
    def test_a_character_missing_from_the_bundled_font_does_not_wait_for_a_download(self):
        code = ("import support; from ui_theme import prepare_ui, label; prepare_ui(); "
                "print(label('\U0001f600 \u3042').sizeHint().width() > 0)")
        result = subprocess.run([sys.executable, "-c", code], cwd=Path(__file__).parent, capture_output=True, text=True, timeout=60)
        self.assertEqual(result.stdout.strip(), "True", result.stderr)

    def test_running_and_ended_processes_are_told_apart(self):
        self.assertTrue(platform.process_running(os.getpid()))
        ended = subprocess.Popen([sys.executable, "-c", ""])
        ended.wait()
        self.assertFalse(platform.process_running(ended.pid))


if __name__ == "__main__":
    unittest.main()
