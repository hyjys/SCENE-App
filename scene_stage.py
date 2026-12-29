"""Two independent local/web panels, show controls, and application settings."""

from __future__ import annotations

from collections.abc import Callable
import hashlib
from pathlib import Path
import re
import threading
from urllib.parse import urlsplit
from urllib.request import Request, urlopen
import webbrowser

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QComboBox, QDialog, QGridLayout, QStackedWidget, QVBoxLayout, QWidget

from backend import AppError
from i18n import tr
from scene_cue_panel import StageAudioFrame
from scene_gpu import best_encoder
from scene_platform import WINDOWS
from scene_projector import ProjectorController
from scene_script import ScriptViewerFrame
from scene_settings import DEFAULTS, LABELS, OFFERED_ENCODERS, PRESETS, settings_path
from scene_tasks import Mailbox, Scheduler
from scene_web import WEBVIEW2_DOWNLOAD_URL, create_browser
from ui_theme import VERSION, Button, Card, CheckBox, Entry, Rows, Segments, arrange, column, font, label, pick_file, pick_folder, row


LOCAL, WEB = "로컬", "웹 / Google"


def web_url(value: str) -> str:
    value = value.strip()
    try:
        parsed = urlsplit(value)
        valid = parsed.scheme in {"http", "https"} and parsed.hostname and not parsed.username and not parsed.password
    except ValueError:  # For example an unfinished IPv6 address.
        valid = False
    if not valid:
        raise AppError(tr("http:// 또는 https:// 주소를 입력하세요."))
    return value


class WebPanel(QWidget):
    """An address and its web page."""

    def __init__(self, url: str, on_error: Callable[[str], None], on_import: Callable[[str], None] | None = None) -> None:
        super().__init__()
        self.on_error = on_error
        self.browser = None
        self._closed = False
        self.url = Entry(url, height=32, size=13)
        self.url.returnPressed.connect(self.load)
        self.open_button = Button(tr("열기"), self.load, compact=True, width=60)
        self.runtime_button = Button(tr("WebView2 설치"), lambda: webbrowser.open(WEBVIEW2_DOWNLOAD_URL), compact=True)
        self.runtime_button.hide()
        tools = [Button(tr("브라우저에서 열기"), self.external, compact=True), self.runtime_button]
        if on_import is not None:
            tools.append(Button(tr("Google 대본 가져오기"), lambda: on_import(self.url.text()), compact=True))
        self.placeholder = label(tr("주소를 입력하고 열기를 누르세요."), muted=True, wrap=True)
        self.host = QWidget()
        arrange(QVBoxLayout(self.host), self.placeholder)
        self.placeholder.setAlignment(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop)
        arrange(QVBoxLayout(self), row((self.url, 1), self.open_button), row(*tools, 1), (self.host, 1), margins=(12, 4, 12, 12), spacing=8)

    def load(self) -> None:
        if self._closed:
            return
        try:
            url = web_url(self.url.text())
            if self.browser is None:
                self.browser = create_browser(self.host)
                self.host.layout().addWidget(self.browser.widget, 1)
            self.browser.navigate(url)
            self.placeholder.hide()
            self.runtime_button.hide()
        except Exception as exc:  # Whatever the system's web engine reports.
            self.runtime_button.setVisible(WINDOWS and self.browser is None)
            self.on_error(str(exc))

    def external(self) -> None:
        try:
            webbrowser.open(web_url(self.url.text()))
        except AppError as exc:
            self.on_error(str(exc))

    def suspend(self) -> None:
        """Dispose hidden web media; retain the entered URL and shared profile."""
        if self.browser is not None:
            self.browser.dispose()
            self.browser = None
        self.placeholder.show()

    def close_page(self) -> None:
        self._closed = True
        self.suspend()


class _Side(Card):
    """One half of the stage: a title, the local/web choice and the chosen panel."""

    def __init__(self, title: str, local: QWidget, web: WebPanel) -> None:
        super().__init__()
        self.local, self.web = local, web
        self.switch = Segments(((LOCAL, tr(LOCAL)), (WEB, tr(WEB))), size=12)
        self.switch.chosen.connect(self.show_source)
        self._stack = QStackedWidget()
        self._stack.addWidget(local)
        self._stack.addWidget(web)
        self.setLayout(column(row(label(title, size=17, bold=True), 1, self.switch, margins=(12, 0, 12, 0)), (self._stack, 1),
                              margins=(0, 8, 0, 0), spacing=4))

    @property
    def source(self) -> str:
        return LOCAL if self._stack.currentWidget() is self.local else WEB

    def show_source(self, source: str) -> None:
        if source == LOCAL:
            self.web.suspend()
        self._stack.setCurrentWidget(self.local if source == LOCAL else self.web)
        self.switch.set(source)


class StageWorkspace(QWidget):
    def __init__(self, settings: dict, *, on_error: Callable[[str], None], blackscreen_on: Callable[[], None],
                 blackscreen_off: Callable[[], None]) -> None:
        super().__init__(objectName="page")
        self.settings: dict = {}
        self.on_error = on_error
        self._mail = Mailbox(self._imported)
        self._closed = False
        self._blackscreen_off = blackscreen_off
        self._scheduler = Scheduler(self)
        self.projector_status = label(tr("프로젝터 · 대기"), muted=True, wrap=True)
        self.projector = ProjectorController(self._scheduler, self.projector_status.setText)
        self.audio = StageAudioFrame(settings, on_error=on_error)
        self.audio.deck.on_video, self.audio.deck.on_video_action = self.play_video, self.video_action
        self.audio.video_status = self.projector.status_snapshot
        self.audio.script_path = self._word_script
        self.script = ScriptViewerFrame(self.execute_cue, on_error)
        self.web_audio = WebPanel(settings["audio_url"], on_error)
        self.web_script = WebPanel(settings["script_url"], on_error, self.import_google_script)
        self.left = _Side(tr("음향 제어반"), self.audio, self.web_audio)
        self.right = _Side(tr("대본 뷰어"), self.script, self.web_script)
        arrange(QVBoxLayout(self), (row((self.left, 1), (column((self.right, 1), self._build_projector(blackscreen_on)), 1), spacing=8), 1),
                margins=(8, 8, 8, 8))
        self.update_settings(settings)

    def _build_projector(self, blackscreen_on: Callable[[], None]) -> Card:
        self.blackscreen_on_button = Button(tr("암전 ON"), lambda: self._blackout(blackscreen_on), width=78)
        self.blackscreen_off_button = Button(tr("암전 OFF"), self._blackscreen_off, width=78)
        controls = [self.blackscreen_on_button, self.blackscreen_off_button, Button(tr("영상 열기"), self.choose_video, width=78),
                    Button("‖", self.projector.pause, width=38, narrow=True), Button("▶", self._resume_video, width=38, narrow=True),
                    Button("■", self.projector.stop, width=38, narrow=True)]
        self.blackscreen_status = label(tr("블랙스크린 OFF"), muted=True, wrap=True)
        self.projector_panel = Card(layout=column(label(tr("프로젝터"), size=14, bold=True), row(*controls, 1, spacing=4),
                                                  self.blackscreen_status, self.projector_status, margins=(12, 8, 12, 8), spacing=4))
        return self.projector_panel

    def update_settings(self, settings: dict) -> None:
        """Apply what changed: saving a volume must not close an open web page."""
        previous, self.settings = self.settings, settings
        self.audio.update_settings(settings)
        for name, side in (("audio", self.left), ("script", self.right)):
            url, source = settings[name + "_url"], settings[name + "_source"]
            if previous.get(name + "_url") != url:
                side.web.url.setText(url)
            if previous.get(name + "_source") != source:
                side.show_source(LOCAL if source == "local" else WEB)

    def execute_cue(self, action: str, target: str = "", value: float | None = None) -> None:
        self.audio.deck.execute(action, target, value)

    def _word_script(self) -> Path | None:
        document = self.script.document
        return document.path if document is not None and document.path.suffix.lower() == ".docx" else None

    # Projector ------------------------------------------------------------------------

    def _blackout(self, turn_on: Callable[[], None]) -> None:
        self.projector.stop()
        turn_on()

    def _try(self, work: Callable, *values) -> None:
        try:
            work(*values)
        except (AppError, OSError) as exc:
            self.on_error(str(exc))

    def choose_video(self) -> None:
        path = pick_file(self, tr("프로젝터에 표시할 영상"), [(tr("영상"), "*.mp4 *.m4v *.mkv *.mov *.webm *.avi *.wmv"), (tr("모든 파일"), "*")])
        if path is not None:
            self._try(self.play_video, path)

    def play_video(self, path: Path) -> None:
        self._blackscreen_off()
        self.projector.play(path)
        self.projector.set_volume(self.audio.deck.settings(path).default_volume)

    def _resume_video(self) -> None:
        if self.projector.running and self.projector.path:
            self._try(self.video_action, "play", self.projector.path)

    def video_action(self, action: str, path: Path, value: float | None = None) -> None:
        if action == "stop":
            self.projector.stop()
        elif action == "pause":
            self.projector.pause()
        elif action == "play":
            if self.projector.held_black:
                self.projector.set_volume(self.audio.deck.settings(path).default_volume)
            self.projector.resume()
        elif action in {"fade_in", "fade_out"}:
            if not self.projector.running or self.projector.path != path:
                self.play_video(path)
            settings = self.audio.deck.settings(path)
            if action == "fade_in":
                self.projector.resume()
            self.projector.fade(*(getattr(settings, f"{action}_{part}") for part in ("seconds", "from", "to")))
        elif action == "volume":
            self.projector.set_volume(value)
        elif action == "seek":
            self.projector.seek(value)

    # Google Docs --------------------------------------------------------------------------

    def import_google_script(self, value: str) -> None:
        try:
            parsed = urlsplit(web_url(value))
            match = re.match(r"/document/d/([A-Za-z0-9_-]+)(?:/|$)", parsed.path)
            if parsed.hostname != "docs.google.com" or not match:
                raise AppError(tr("Google Docs의 /document/d/… 공유 링크를 입력하세요."))
        except AppError as exc:
            self.on_error(str(exc))
            return
        document_id = match[1]
        self.projector_status.setText(tr("Google 대본을 가져오고 있습니다…"))

        def work() -> None:
            try:
                request = Request(f"https://docs.google.com/document/d/{document_id}/export?format=txt",
                                  headers={"User-Agent": f"SCENE-App/{VERSION}"})
                limit = 10 * 1024 * 1024
                with urlopen(request, timeout=20) as response:
                    data = response.read(limit + 1)
                    if len(data) > limit or "text/html" in response.headers.get("Content-Type", ""):
                        raise AppError(tr("대본을 가져올 수 없습니다. 링크 공유 권한을 확인하세요."))
                folder = settings_path().parent / "Google 대본"
                folder.mkdir(parents=True, exist_ok=True)
                destination = folder / (hashlib.sha256(document_id.encode()).hexdigest()[:16] + ".txt")
                temporary = destination.with_suffix(".tmp")
                temporary.write_bytes(data)
                temporary.replace(destination)
                self._mail.post(destination, "")
            except Exception as exc:
                self._mail.post(None, str(exc))

        threading.Thread(target=work, name="scene-google-script", daemon=True).start()

    def _imported(self, script: Path | None, error: str) -> None:
        if script is not None:
            self.script.open_file(script)
            self.right.show_source(LOCAL)
            self.projector_status.setText(tr("Google 대본 가져오기 완료 · 로컬 큐를 설정하세요."))
        else:
            self.projector_status.setText(tr("Google 대본 가져오기 실패"))
            self.on_error(error)

    # Lifetime -------------------------------------------------------------------------------

    def enter(self) -> None:
        """Pick up tags, cuts and conversions made outside stage mode."""
        self.audio.reload()

    def leave(self) -> None:
        """Silence every output and free the show's files for the other modes."""
        self.audio.deck.stop_all()
        self.projector.stop()
        self.audio.deck.release_files()
        self.web_audio.suspend()
        self.web_script.suspend()

    def close_workspace(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._mail.close()
        self.audio.close_deck()
        self.script.close_document()
        self.web_audio.close_page()
        self.web_script.close_page()
        self.projector.close()


class SettingsDialog(QDialog):
    def __init__(self, parent: QWidget, settings: dict, on_save: Callable[[dict], None]) -> None:
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.setWindowTitle(tr("SCENE · 전역 앱 설정"))
        self.setMinimumSize(550, 450)
        self.resize(670, min(720, parent.screen().availableGeometry().height() - 60))
        self.settings, self.on_save = settings, on_save
        choices = {"audio_source": ("local", "web"), "script_source": ("local", "web"),
                   "video_encoder": OFFERED_ENCODERS, "video_preset": PRESETS}
        self.fields: dict[str, Entry | QComboBox] = {}
        form = QGridLayout()
        for index, (key, title) in enumerate(LABELS.items()):
            value = settings.get(key, DEFAULTS[key])
            if key in choices:
                field = QComboBox()
                field.setFont(font())
                field.setFixedHeight(32)
                field.addItems(choices[key])
                field.setCurrentText(value)
            else:
                field = Entry(value if isinstance(value, str) else f"{value:g}", height=32, size=13)
            self.fields[key] = field
            form.addWidget(label(tr(title)), index, 0)
            form.addWidget(field, index, 1)
            if key == "audio_folder":
                form.addWidget(Button(tr("폴더 선택"), self._browse_folder, compact=True), index, 2)
        arrange(form, margins=(6, 6, 6, 6), spacing=9)
        form.setColumnStretch(1, 1)
        self.updates = CheckBox(tr("준비 모드 시작 시 업데이트 자동 확인"), settings["check_updates"])
        self.skip_silence = CheckBox(tr("무대 재생 시 음원 앞뒤 무음 건너뛰기 (원본 유지)"), settings.get("skip_silence", DEFAULTS["skip_silence"]))
        encoders = label(tr("auto: 이 컴퓨터의 GPU 인코더를 확인하는 중입니다…"), muted=True, wrap=True)
        self._mail = Mailbox(lambda choice: encoders.setText(
            tr("auto: 이 컴퓨터에서는 {gpu}의 {encoder}를 사용합니다.", gpu=choice.gpu, encoder=choice.encoder) if choice.gpu else
            tr("auto: 사용할 수 있는 GPU 인코더가 없어 libx264를 사용합니다.")))
        self.destroyed.connect(self._mail.close)
        threading.Thread(target=lambda post=self._mail.post: post(best_encoder()), daemon=True).start()
        self.message = label(wrap=True)
        content = Rows(spacing=10)
        arrange(content.rows, form, self.updates, self.skip_silence, encoders, label(tr("libx264: 화질 우선 CRF 20 · 느린 프리셋일수록 오래 걸립니다. 소리는 항상 MP3 VBR 2입니다."), muted=True, wrap=True), self.message, margins=(8, 8, 8, 8), spacing=10)
        arrange(QVBoxLayout(self), (content, 1), row(1, Button(tr("설정 저장"), self.save, accent=True)), margins=(12, 12, 12, 12), spacing=10)

    def _browse_folder(self) -> None:
        folder = pick_folder(self, tr("기본 음향 폴더"), self.fields["audio_folder"].text())
        if folder is not None:
            self.fields["audio_folder"].setText(str(folder))

    def save(self) -> None:
        values = {key: field.currentText() if isinstance(field, QComboBox) else field.text() for key, field in self.fields.items()}
        values["check_updates"] = self.updates.isChecked()
        values["skip_silence"] = self.skip_silence.isChecked()
        try:
            folder = values["audio_folder"] = values["audio_folder"].strip()
            if folder and folder != self.settings.get("audio_folder") and not Path(folder).is_dir():
                raise ValueError(tr("기본 음향 폴더를 찾을 수 없습니다: {folder}", folder=folder))
            self.on_save(values)
        except (ValueError, OSError) as exc:
            self.message.setText(str(exc))
            return
        self.close()
