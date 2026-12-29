"""Engine choice and runtime discovery without loading a page or changing the registry."""

import os
from pathlib import Path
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
    def linux(self, files, uid=1000, **environment):
        """create_browser() on a Linux whose kernel reports these values."""
        with patch.multiple(scene_web, WINDOWS=False, MACOS=False), patch.dict(os.environ, environment), \
                patch.object(os, "geteuid", return_value=uid, create=True), patch.object(scene_web, "ChromiumBrowser") as chromium, \
                patch.object(Path, "read_text", autospec=True, side_effect=lambda path, **_options: self.read(files, path)):
            os.environ.pop("QTWEBENGINE_DISABLE_SANDBOX", None) if not environment else None
            return scene_web.create_browser(Mock()) is chromium.return_value

    @staticmethod
    def read(files, path):
        for name, text in files.items():
            if path.name == name:
                return text
        raise FileNotFoundError(path)

    def test_linux_opens_pages_in_the_bundled_engine(self):
        self.assertTrue(self.linux({}))
        self.assertTrue(self.linux({"apparmor_restrict_unprivileged_userns": "0\n", "current": "unconfined\n"}))
        self.assertTrue(self.linux({"apparmor_restrict_unprivileged_userns": "1\n", "current": "scene-app (unconfined)\n"}))

    def test_a_blocked_sandbox_is_explained_instead_of_ending_the_app(self):
        for files in ({"apparmor_restrict_unprivileged_userns": "1\n", "current": "unconfined\n"},
                      {"unprivileged_userns_clone": "0\n"}, {"max_user_namespaces": "0\n"}):
            with self.subTest(files), self.assertRaisesRegex(AppError, "브라우저에서 열기"):
                self.linux(files)
        with self.assertRaisesRegex(AppError, "root"):
            self.linux({}, uid=0)
        self.assertTrue(self.linux({}, uid=0, QTWEBENGINE_DISABLE_SANDBOX="1"))

    def test_chromium_is_only_a_dependency_on_linux(self):
        project = (support.ROOT / "pyproject.toml").read_text(encoding="utf-8")
        self.assertRegex(project, r"\"pyside6-webengine==[0-9.]+ ; sys_platform == 'linux'\"")
        self.assertNotRegex(project, r'"pyside6==')  # Would install Chromium everywhere.


if __name__ == "__main__":
    unittest.main()
