"""Web pages inside the app.

Qt WebView uses the engine that the system already has: Edge WebView2 on Windows
and WKWebView on macOS, where SCENE never ships a browser. Linux has none that Qt
could use, so SCENE brings Qt WebEngine (Chromium) along there, and only there.
"""

from __future__ import annotations

from collections.abc import Callable
import os
from pathlib import Path
import re

from PySide6.QtCore import QCoreApplication, Qt
from PySide6.QtWidgets import QWidget

from backend import AppError
from i18n import tr
from scene_platform import MACOS, WINDOWS, user_folder


WEBVIEW2_DOWNLOAD_URL = "https://developer.microsoft.com/microsoft-edge/webview2/#download-section"
_RUNTIME_KEY = r"Software\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}"


def prepare_engine() -> None:
    """Choose the system's engine. Has to run before the application object exists."""
    if not (WINDOWS or MACOS):
        # Lets Qt WebEngine, a large library, wait until a page is opened.
        QCoreApplication.setAttribute(Qt.ApplicationAttribute.AA_ShareOpenGLContexts)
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

    def show_html(self, html: str) -> None:
        self.view.loadHtml(html)

    def loading(self) -> bool:
        return self.view.isLoading()

    def evaluate(self, script: str, receive: Callable[[object], None]) -> None:
        self.view.runJavaScript(script, receive)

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


class ChromiumBrowser:
    """The same for Linux, with Qt WebEngine. Both stage panels share one persistent profile."""

    _profile = None

    def __init__(self, parent: QWidget) -> None:
        from PySide6.QtWebEngineCore import QWebEnginePage, QWebEngineProfile
        from PySide6.QtWebEngineWidgets import QWebEngineView
        if ChromiumBrowser._profile is None:
            folder = user_folder("cache") / "SCENE-App" / "QtWebEngine"
            profile = QWebEngineProfile("SCENE", QCoreApplication.instance())  # Has to outlive every page.
            profile.setPersistentStoragePath(str(folder / "profile"))
            profile.setCachePath(str(folder / "cache"))
            ChromiumBrowser._profile = profile
        self.widget = QWebEngineView(parent)
        self.page = QWebEnginePage(ChromiumBrowser._profile, self.widget)
        self.page.newWindowRequested.connect(self._open_here)  # Google Drive opens its files in new windows.
        self.widget.setPage(self.page)
        self.widget.setMinimumSize(80, 80)

    def _open_here(self, request) -> None:
        if self.page is not None:
            self.page.setUrl(request.requestedUrl())

    def navigate(self, url: str) -> None:
        self.page.setUrl(url)

    def show_html(self, html: str) -> None:
        self.page.setHtml(html)

    def loading(self) -> bool:
        return self.page.isLoading()

    def evaluate(self, script: str, receive: Callable[[object], None]) -> None:
        self.page.runJavaScript(script, receive)

    def dispose(self) -> None:
        widget, self.widget, self.page = self.widget, None, None
        if widget is not None:
            widget.hide()
            widget.setParent(None)
            widget.deleteLater()  # The page belongs to it, and ends with its sound.


def _number(path: str, default: int) -> int:
    try:
        return int(Path(path).read_text(encoding="ascii"))
    except (OSError, ValueError):
        return default


def sandbox_problem() -> str | None:
    """Why Chromium could not isolate web pages here. It would end the whole app then, in the middle of a show."""
    if os.environ.get("QTWEBENGINE_DISABLE_SANDBOX") == "1":
        return None  # The operator's own decision; SCENE never sets this.
    if os.geteuid() == 0:
        return tr("관리자(root) 계정에서는 웹 화면을 열 수 없습니다. 일반 계정으로 앱을 실행하세요.")
    try:
        profile = Path("/proc/self/attr/current").read_text(encoding="ascii").strip("\0\n ")
    except (OSError, ValueError):
        profile = "unconfined"
    restricted = _number("/proc/sys/kernel/apparmor_restrict_unprivileged_userns", 0) and profile == "unconfined"
    if restricted or not _number("/proc/sys/kernel/unprivileged_userns_clone", 1) or not _number("/proc/sys/user/max_user_namespaces", 1):
        return tr("이 Linux의 보안 설정이 웹 화면의 격리 기능을 막고 있습니다.\n"
                  "‘브라우저에서 열기’를 사용하거나, 사용법의 ‘Linux 웹 화면’ 안내에 따라 한 번만 허용해 주세요.")
    return None


def create_browser(parent: QWidget) -> Browser | ChromiumBrowser:
    if not (WINDOWS or MACOS):
        if problem := sandbox_problem():
            raise AppError(problem)
        return ChromiumBrowser(parent)
    if WINDOWS and not webview2_runtime_version():
        raise AppError(tr("Microsoft Edge WebView2 Runtime이 필요합니다.\n"
                          "WebView2 설치 버튼으로 설치한 뒤 열기를 다시 누르세요.\n") + WEBVIEW2_DOWNLOAD_URL)
    return Browser(parent)
