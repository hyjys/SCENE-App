"""Web pages inside the app, drawn by the web view that the system already has.

Qt WebView uses Edge WebView2 on Windows and WKWebView on macOS, so SCENE never
ships a browser engine. Linux offers Qt nothing but Chromium: links open in the
operator's own browser there.
"""

from __future__ import annotations

import os
import re

from PySide6.QtWidgets import QWidget

from backend import AppError
from i18n import tr
from scene_platform import MACOS, WINDOWS, user_folder


WEBVIEW2_DOWNLOAD_URL = "https://developer.microsoft.com/microsoft-edge/webview2/#download-section"
EMBEDDED = WINDOWS or MACOS
_RUNTIME_KEY = r"Software\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}"


def prepare_engine() -> None:
    """Choose the system's engine. Has to run before the application object exists."""
    if not EMBEDDED:
        return
    if WINDOWS:
        os.environ["QT_WEBVIEW_PLUGIN"] = "webview2"
        # Both stage panels share a writable, persistent profile, even in an
        # installed app whose own directory may be read-only.
        os.environ.setdefault("WEBVIEW2_USER_DATA_FOLDER", str(user_folder("cache") / "SCENE-App" / "WebView2"))
    from PySide6.QtWebView import QtWebView
    QtWebView.initialize()


def webview2_runtime_version() -> str | None:
    """Check both per-user and per-machine Evergreen registrations."""
    if not WINDOWS:
        return None
    import winreg

    for root in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        for view in (winreg.KEY_WOW64_32KEY, winreg.KEY_WOW64_64KEY):
            try:
                with winreg.OpenKey(root, _RUNTIME_KEY, 0, winreg.KEY_READ | view) as key:
                    version, _kind = winreg.QueryValueEx(key, "pv")
                if isinstance(version, str) and re.fullmatch(r"\d+(?:\.\d+){3}", version) and any(int(n) for n in version.split(".")):
                    return version
            except OSError:
                continue
    return None


class Browser:
    """One web view and the widget that holds it."""

    def __init__(self, parent: QWidget) -> None:
        from PySide6.QtWebView import QWebView
        self.view = QWebView()
        self.widget = QWidget.createWindowContainer(self.view, parent)
        self.widget.setMinimumSize(80, 80)

    def navigate(self, url: str) -> None:
        self.view.setUrl(url)

    def dispose(self) -> None:
        """End the page at once, with its sound, instead of when memory is reclaimed."""
        widget, view = self.widget, self.view
        if widget is None:
            return
        self.widget = self.view = None
        widget.hide()
        widget.setParent(None)
        # The container deletes the view, whose Python object has to outlive that.
        widget.destroyed.connect(lambda _widget=None, _view=view: None)
        widget.deleteLater()


def create_browser(parent: QWidget) -> Browser:
    if not EMBEDDED:
        raise AppError(tr("앱 안의 웹 화면은 Windows와 macOS에서 지원합니다. ‘브라우저에서 열기’를 사용하세요."))
    if WINDOWS and not webview2_runtime_version():
        raise AppError(tr("Microsoft Edge WebView2 Runtime이 필요합니다.\n"
                          "WebView2 설치 버튼으로 설치한 뒤 열기를 다시 누르세요.\n") + WEBVIEW2_DOWNLOAD_URL)
    return Browser(parent)
