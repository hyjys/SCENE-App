"""Engine choice and runtime discovery without loading a page or changing the registry."""

import os
import sys
import unittest
from unittest.mock import Mock, patch

import support  # noqa: F401 - chooses Qt's invisible platform
from backend import AppError
from i18n import set_language
import scene_web

set_language("ko")


@unittest.skipUnless(sys.platform == "win32", "Windows runtime registration")
class RuntimeDiscoveryTests(unittest.TestCase):
    def test_missing_registry_does_not_create_a_web_view(self):
        with patch("winreg.OpenKey", side_effect=FileNotFoundError), patch.object(scene_web, "Browser") as browser:
            self.assertIsNone(scene_web.webview2_runtime_version())
            with self.assertRaisesRegex(AppError, "WebView2 Runtime"):
                scene_web.create_browser(Mock())
        browser.assert_not_called()

    def test_searches_machine_registration_after_missing_user_keys(self):
        import winreg
        opened = Mock()
        opened.__enter__ = Mock(return_value=opened)
        opened.__exit__ = Mock(return_value=False)
        with patch("winreg.OpenKey", side_effect=[FileNotFoundError, FileNotFoundError, opened]) as read, \
                patch("winreg.QueryValueEx", return_value=("156.0.4314.58", winreg.REG_SZ)):
            self.assertEqual(scene_web.webview2_runtime_version(), "156.0.4314.58")
        self.assertEqual(read.call_args.args[0], winreg.HKEY_LOCAL_MACHINE)
        self.assertTrue(read.call_args.args[3] & winreg.KEY_WOW64_32KEY)

    def test_empty_zero_or_malformed_versions_are_not_installed(self):
        import winreg
        for value in ("", "0.0.0.0", "not a version", None):
            with self.subTest(value=value), patch("winreg.OpenKey"), \
                    patch("winreg.QueryValueEx", return_value=(value, winreg.REG_SZ)):
                self.assertIsNone(scene_web.webview2_runtime_version())

    def test_the_system_engine_and_the_profile_of_earlier_versions_are_chosen(self):
        with patch("PySide6.QtWebView.QtWebView.initialize"), patch.dict(os.environ, {"LOCALAPPDATA": r"C:\Local"}):
            os.environ.pop("WEBVIEW2_USER_DATA_FOLDER", None)
            scene_web.prepare_engine()
            self.assertEqual(os.environ["QT_WEBVIEW_PLUGIN"], "webview2")
            self.assertEqual(os.environ["WEBVIEW2_USER_DATA_FOLDER"], r"C:\Local\SCENE-App\WebView2")


class PlatformTests(unittest.TestCase):
    def test_a_system_without_its_own_engine_points_to_the_browser(self):
        with patch.object(scene_web, "EMBEDDED", False):
            scene_web.prepare_engine()  # Loads nothing.
            with self.assertRaisesRegex(AppError, "브라우저에서 열기"):
                scene_web.create_browser(Mock())

    def test_no_browser_engine_is_among_the_dependencies(self):
        lock = (support.ROOT / "uv.lock").read_text(encoding="utf-8").lower()
        self.assertIn("pyside6-addons", lock)
        self.assertNotIn("webengine", lock)


if __name__ == "__main__":
    unittest.main()
