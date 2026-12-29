"""SCENE App: preparation, sound editing and stage control in one window."""

from __future__ import annotations

from collections.abc import Callable
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import threading
import time
import traceback

from PySide6.QtCore import QTimer, QUrl, Qt
from PySide6.QtGui import QDesktopServices, QGuiApplication, QKeySequence, QShortcut
from PySide6.QtWidgets import QApplication, QFrame, QGridLayout, QPlainTextEdit, QProgressBar, QSizePolicy, QStackedWidget, QVBoxLayout, QWidget

from backend import AppError, COMPILED, Cancelled, ProcessRunner, _validate_url, app_dir, downloads_dir, ffmpeg_path
from scene_backend import convert_scene_file, download_scene_audio, is_midi_source, render_midi_preview, scene_output_name
from scene_cover import create_blackscreen
from scene_library import BGM, CATEGORIES
from scene_platform import WINDOWS
from scene_player import PcmPlayer
from scene_settings import DEFAULTS, load_settings, save_settings, validate_settings
from scene_tasks import Mailbox, Scheduler, every
from scene_updates import check_for_update, download_update, launch_installer
from scene_video import convert_scene_video, download_scene_video
from ui_theme import (BACKGROUND, CATEGORY_COLORS, CATEGORY_LABELS, VERSION, Button, Card, CheckBox, Entry, LineLabel, Rows,
                      Segments, arrange, ask, column, fit_window, font, font_report, label, pick_file, prepare_ui, row,
                      set_text_color, show_error)
from ui_translations import get_language, set_language, tr


PREPARE, EDIT, STAGE = "준비 모드", "편집 모드", "무대 모드"
MODES = (PREPARE, EDIT, STAGE)
LINK, FILE = "링크에서 다운로드", "파일을 MP3로 변환"


class SceneApp(QWidget):
    """The window stays on the main thread; downloads and encoding use a worker."""

    def __init__(self, *, show_dialogs: bool = True) -> None:
        prepare_ui()
        super().__init__(objectName="page")
        self.setWindowTitle(f"SCENE App v{VERSION}")
        self._show_dialogs = show_dialogs
        self._mail = Mailbox(self._receive)
        self._scheduler = Scheduler(self)
        self._blackscreen = create_blackscreen(lambda state, detail: self._mail.post("blackscreen", (state, detail)))
        self._blackscreen_state = "off"
        self._blackscreen_error = ""
        self._runner: ProcessRunner | None = None
        self._worker: threading.Thread | None = None
        self._busy = False
        self._cancel_requested = False
        self._closing = self._closed = False
        self._midi_player = PcmPlayer()
        self._midi_preview_dir: TemporaryDirectory | None = None
        self._midi_watch = every(self, 100, self._watch_midi_preview)
        self.last_output: Path | None = None
        self.last_error: str | None = None
        self.settings = load_settings() if show_dialogs else dict(DEFAULTS)
        self.stage = None
        self.editor = None
        self._settings_dialog = None
        self._update_release = None
        self._update_path: Path | None = None
        self._update_busy = False
        self._update_cancel = threading.Event()
        self.app_mode = PREPARE
        self.category = BGM
        self._build()
        self._select_category(BGM)
        self._mode_changed()
        for keys, action in (("Ctrl+L", self._focus_url), ("Ctrl+Tab", self._switch_source), ("Meta+Tab", self._switch_source)):
            QShortcut(QKeySequence(keys), self, action)
        fit_window(self, width=800, height=880, min_width=600, min_height=540)
        self._handle_blackscreen_state("off", "")
        self._check_dependencies()
        if show_dialogs and self.settings["check_updates"]:
            self._scheduler.after(1800, self._check_updates)
        self.number_entry.setFocus()

    # Building -------------------------------------------------------------------

    def _build(self) -> None:
        self.mode_selector = Segments(((mode, tr(mode)) for mode in MODES), size=14, height=34)
        self.mode_selector.set(PREPARE)
        self.mode_selector.chosen.connect(self.select_mode)
        self.update_button = Button(tr("업데이트 확인"), self._update_action)
        self.update_status = LineLabel(size=12, muted=True)
        self.update_status.hide()  # Without a message the row takes no height from the show below.
        header = Card("white", 0, column(row(self.mode_selector, 1, self.update_button, Button(tr("앱 설정"), self._open_settings)),
                                         self.update_status, margins=(14, 8, 14, 8), spacing=4))
        self.preparation = QWidget()
        arrange(QVBoxLayout(self.preparation), self._build_banner(), (self._build_form(), 1), margins=(16, 12, 8, 8), spacing=8)
        self._stack = QStackedWidget()
        self._stack.addWidget(self.preparation)
        arrange(QVBoxLayout(self), header, (self._stack, 1), spacing=0)

    def _build_banner(self) -> Card:
        return Card("#dbeafe", 12, column(row(label("SCENE App", size=30, bold=True), 1, label(f"v{VERSION}", muted=True)),
                                          label(tr("음원·영상 다운로드와 공연 큐 파일 준비"), muted=True), margins=(18, 10, 18, 12), spacing=2))

    def _build_form(self) -> Rows:
        self.category_selector = Segments(((c, CATEGORY_LABELS[c]) for c in CATEGORIES), height=38, tagged=True)
        self.category_selector.chosen.connect(self._select_category)
        self.number_entry = Entry(height=38, size=15, width=110)
        self.title_entry = Entry(height=38, size=13)
        for field in (self.number_entry, self.title_entry):
            field.textChanged.connect(self._update_preview)
        naming = QGridLayout()
        arrange(naming, spacing=6)
        naming.setHorizontalSpacing(12)
        naming.setColumnStretch(2, 1)
        for index, (text, field) in enumerate(((tr("딱지"), self.category_selector), (tr("음향 번호"), self.number_entry), (tr("제목"), self.title_entry))):
            naming.addWidget(label(text, muted=True), 0, index)
            naming.addWidget(field, 1, index)
        self.filename_label = label(size=16, bold=True, wrap=True)
        self.video_toggle = CheckBox(tr("영상으로 저장 (H.264 + MP3 · 기본 OFF)"), command=self._mode_changed)

        self.source_selector = Segments(((LINK, tr(LINK)), (FILE, tr(FILE))))
        self.source_selector.set(LINK)
        self.source_selector.chosen.connect(self._select_source)
        self.url_entry = Entry(height=38, size=13)
        self.paste_button = Button(tr("붙여넣기"), self._paste_url)
        self.link_hint = label(muted=True, wrap=True)
        self.file_entry = Entry(height=38, size=13)
        self.file_entry.textChanged.connect(self._file_changed)
        self.browse_button = Button(tr("파일 선택"), self._browse_file)
        self.midi_preview_button = Button(tr("FluidR3 미리듣기"), self._toggle_midi_preview)
        self.file_hint = label(muted=True, wrap=True)
        self._sources = QStackedWidget()
        self._sources.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Maximum)
        for page in (column(label(tr("동영상 / 음원 링크"), muted=True), row((self.url_entry, 1), self.paste_button, spacing=8), self.link_hint),
                     column(label(tr("가지고 있는 음원 파일"), muted=True),
                            row((self.file_entry, 1), self.browse_button, self.midi_preview_button, spacing=8), self.file_hint)):
            holder = QWidget()
            holder.setLayout(page)
            self._sources.addWidget(holder)
        for field in (self.number_entry, self.title_entry, self.url_entry, self.file_entry):
            field.returnPressed.connect(self._begin)

        self.action_button = Button("", self._begin, accent=True)
        self.action_button.setFixedHeight(42)
        self.cancel_button = Button(tr("취소"), self._request_cancel)
        self.progress = QProgressBar()
        self.progress.setTextVisible(False)
        self.progress.setFixedHeight(8)
        self.status = label(tr("번호와 제목을 입력한 뒤 음원을 가져오세요."), wrap=True)
        self.log_toggle = CheckBox(tr("작업 로그"), command=lambda: self.log.setVisible(self.log_toggle.isChecked()))
        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMaximumBlockCount(1400)
        self.log.setFont(font(12))
        self.log.setFixedHeight(145)
        self.log.hide()
        place = (tr("저장 위치: 실행 파일 옆 Downloads 폴더") if downloads_dir().parent == app_dir()
                 else tr("저장 위치: {folder}", folder=downloads_dir()))
        self.form = Rows(margins=(2, 4, 10, 8), spacing=8)
        self.form.setFrameShape(QFrame.Shape.NoFrame)
        arrange(self.form.rows, label(tr("1. 저장할 이름"), size=15, bold=True), naming, self.filename_label,
                label(tr("예: 번호 13.5 + 제목 오프닝 → bgm13.5_오프닝.mp3"), muted=True, wrap=True), self.video_toggle,
                label(tr("2. 음원 가져오기"), size=15, bold=True),
                Card("white", 10, column(row(self.source_selector, 1), self._sources, margins=(14, 10, 14, 10), spacing=10)),
                row((self.action_button, 1), self.cancel_button, spacing=8), self.progress, self.status,
                row((label(place, muted=True, wrap=True), 1), Button(tr("저장 폴더 열기"), self._open_downloads)),
                row(self.log_toggle, 1, Button(tr("로그 복사"), self._copy_log)), self.log, margins=(2, 4, 10, 8), spacing=9)
        return self.form

    # Messages ---------------------------------------------------------------------

    def _show_error(self, text: object) -> None:
        self._append_log(str(text))
        if self._show_dialogs:
            show_error(self, "SCENE App", str(text))

    def _stage_error(self, text: object) -> None:
        if self.stage is not None:
            self.stage.projector_status.setText(str(text))
        self._show_error(text)

    def _notify(self, text: str) -> None:
        """Show a short message in the workspace the operator is looking at."""
        if self.app_mode == EDIT and self.editor is not None:
            self.editor.status.setText(text)
        elif self.app_mode == PREPARE:
            self.status.setText(text)

    def _append_log(self, value: str) -> None:
        self.log.appendPlainText(value.rstrip())

    def _copy_log(self) -> None:
        QGuiApplication.clipboard().setText(self.log.toPlainText())
        if not self._busy:
            self.status.setText(tr("작업 로그를 복사했습니다."))

    def _receive(self, event: str, payload: object) -> None:
        """Messages from the workers and the black cover, on the interface thread."""
        if event == "blackscreen":
            self._handle_blackscreen_state(*payload)
        elif event.startswith("update_"):
            self._handle_update_event(event, payload)
        elif event == "log":
            self._append_log(str(payload))
        elif event == "status":
            if not self._cancel_requested:
                self.status.setText(str(payload))
        elif event == "progress":
            self._set_progress(payload)
        elif event == "midi_preview_ready":
            self._play_midi_preview(Path(payload))
        elif event == "completed":
            self.last_output = Path(payload)
            self._finish_job()
            self.status.setText(tr("저장 완료 · {name}", name=self.last_output.name))
            self._append_log(tr("저장 완료: {path}", path=self.last_output))
            self._set_progress(100)
        elif event in {"cancelled", "failed"}:
            self._job_failed(event, str(payload))

    # Modes --------------------------------------------------------------------------

    @property
    def _downloading_update(self) -> bool:
        # The short version check must never keep a show from starting.
        return self._update_busy and self._update_release is not None

    def _open_workspace(self, mode: str) -> QWidget:
        """Create a mode's workspace on first use; preparation always exists."""
        if mode == STAGE and self.stage is None:
            from scene_stage import StageWorkspace
            self.stage = StageWorkspace(self.settings, on_error=self._stage_error, blackscreen_on=self._turn_blackscreen_on,
                                        blackscreen_off=self._turn_blackscreen_off)
            self._stack.addWidget(self.stage)
            self._handle_blackscreen_state(self._blackscreen_state, "")
        elif mode == EDIT and self.editor is None:
            from scene_editor import EditWorkspace
            self.editor = EditWorkspace(on_error=self._show_error, show_dialogs=self._show_dialogs)
            self._stack.addWidget(self.editor)
        return {PREPARE: self.preparation, EDIT: self.editor, STAGE: self.stage}[mode]

    def select_mode(self, mode: str) -> None:
        if mode == self.app_mode:
            return
        if self._busy or self._downloading_update or (self.editor is not None and self.editor.busy):
            self.mode_selector.set(self.app_mode)
            self._notify(tr("진행 중인 작업을 완료하거나 취소한 뒤 전환하세요."))
            return
        try:
            workspace = self._open_workspace(mode)
        except Exception as exc:
            self.mode_selector.set(self.app_mode)
            self._show_error(exc)
            return
        if self.app_mode == PREPARE:
            self._stop_midi_preview(tr("MIDI 미리듣기를 중지했습니다."))
        elif self.app_mode == EDIT:
            self.editor.suspend()
        else:
            # Mode changes deliberately stop sound and projector output.
            self.stage.leave()
            self._turn_blackscreen_off()
        self.app_mode = mode
        self.mode_selector.set(mode)
        self._stack.setCurrentWidget(workspace)
        self._size_for_mode()
        if mode == STAGE:
            self.stage.enter()
        elif mode == EDIT:
            folder = self.stage.audio.deck.folder if self.stage is not None else None
            self.editor.activate(folder or self.settings["audio_folder"])

    def _size_for_mode(self) -> None:
        shown = self.isVisible()
        if self.app_mode == PREPARE:
            if shown:
                self.showNormal()
            fit_window(self, width=800, height=880, min_width=600, min_height=540)
        else:
            self.setMinimumSize(1000, 620)
            if shown:
                self.showMaximized()

    def keyPressEvent(self, event) -> None:
        if event.key() == Qt.Key.Key_Escape:
            if self.app_mode == EDIT:
                self.editor.on_escape()
            elif self.app_mode == PREPARE:
                self._request_cancel()
        elif self.app_mode != EDIT or not self.editor.handle_key(event):
            super().keyPressEvent(event)

    def _open_settings(self) -> None:
        if self._settings_dialog is not None:
            self._settings_dialog.raise_()
            self._settings_dialog.activateWindow()
            return
        from scene_stage import SettingsDialog

        def save(values: dict) -> None:
            self.settings = save_settings(values) if self._show_dialogs else validate_settings(values)
            if self.stage is not None:
                self.stage.update_settings(self.settings)

        dialog = self._settings_dialog = SettingsDialog(self, self.settings, save)
        dialog.destroyed.connect(lambda _dialog=None: setattr(self, "_settings_dialog", None))
        dialog.show()

    # Updates ----------------------------------------------------------------------------

    def _say_update(self, text: str) -> None:
        self.update_status.setText(text)
        self.update_status.setVisible(bool(text))

    def _check_updates(self) -> None:
        if self._update_busy or self._closing or self.app_mode != PREPARE:
            return
        self._update_busy = True
        self._say_update(tr("새 버전 확인 중…"))

        def work() -> None:
            try:
                self._mail.post("update_checked", check_for_update(VERSION))
            except Exception as exc:
                self._mail.post("update_failed", str(exc))

        threading.Thread(target=work, daemon=True, name="scene-update-check").start()

    def _update_action(self) -> None:
        if self._update_busy:
            if self._update_release:
                self._update_cancel.set()
            return
        if self.app_mode != PREPARE or self._busy:
            self._say_update(tr("업데이트 설치는 준비 모드에서 작업을 마친 뒤 진행하세요."))
        elif self._update_path is not None:
            self._install_update()
        elif self._update_release is None:
            self._check_updates()
        elif WINDOWS:
            self._download_update()
        else:
            QDesktopServices.openUrl(QUrl(self._update_release.release_url))

    def _install_update(self) -> None:
        if not self._confirm_discarding_edits():
            return
        try:
            # Stop transports before invoking Inno's CloseApplications.
            self._destroy_workspaces()
            self._blackscreen.close()
            launch_installer(self._update_path)
        except Exception as exc:
            self._say_update(str(exc))
            return
        self._quit()

    def _download_update(self) -> None:
        release = self._update_release
        self._update_busy = True
        self._update_cancel.clear()
        self.update_button.setText(tr("다운로드 취소"))

        def work() -> None:
            try:
                self._mail.post("update_downloaded", download_update(
                    release, cancel=self._update_cancel, progress=lambda done, total: self._mail.post("update_progress", (done, total))))
            except Exception as exc:
                self._mail.post("update_failed", str(exc))

        threading.Thread(target=work, daemon=True, name="scene-update-download").start()

    def _handle_update_event(self, event: str, payload: object) -> None:
        offer = tr("업데이트 다운로드") if WINDOWS else tr("릴리스 페이지 열기")
        if event == "update_progress":
            done, total = payload
            self._say_update(tr("업데이트 다운로드 · {progress}", progress=f"{done / total:.0%}" if total else f"{done // 1024} KB"))
            return
        self._update_busy = False
        if event == "update_checked":
            self._update_release = payload
            self._say_update(tr("v{version} 업데이트를 사용할 수 있습니다.", version=payload.version) if payload
                             else tr("v{version} · 최신 버전입니다.", version=VERSION))
            self.update_button.setText(offer if payload else tr("업데이트 확인"))
        elif event == "update_downloaded":
            self._update_path = Path(payload)
            self._say_update(tr("설치 파일 다운로드 완료 · 버튼을 누르면 앱을 종료하고 설치합니다."))
            self.update_button.setText(tr("앱 종료 후 설치"))
        else:
            self._say_update(tr("업데이트 확인 / 다운로드 실패 · {error}", error=payload))
            self.update_button.setText(offer if self._update_release else tr("업데이트 확인"))

    # Black cover ---------------------------------------------------------------------------

    def _turn_blackscreen_on(self) -> None:
        if self._closing or self._blackscreen.running or self._blackscreen_state not in {"off", "error"}:
            return
        self._blackscreen_error = ""
        self._handle_blackscreen_state("starting", "")
        self._blackscreen.start()

    def _turn_blackscreen_off(self) -> None:
        if self._blackscreen.running:
            self._handle_blackscreen_state("stopping", "")
            self._blackscreen.stop()

    def _handle_blackscreen_state(self, state: str, detail: str) -> None:
        if self._blackscreen_state == "stopping" and state in {"starting", "on", "waiting"}:
            return
        self._blackscreen_state = state
        if state == "error":
            errors = {
                "no_secondary_monitor": tr("보조 모니터가 없습니다. 연결한 뒤 화면 모드를 ‘확장’으로 설정하세요."),
                "already_running": tr("다른 블랙스크린이 실행 중입니다. 해당 프로그램에서 OFF한 뒤 다시 켜세요."),
            }
            self._blackscreen_error = errors.get(detail, tr("블랙스크린 오류: {error}", error=detail))
            self._append_log(self._blackscreen_error)
        if self.stage is None:
            return
        self.stage.blackscreen_status.setText({
            "starting": tr("블랙스크린을 켜고 있습니다…"),
            "on": tr("ON · {display} 화면을 검정으로 표시합니다.", display=detail),
            "waiting": tr("ON · 보조 화면 연결을 기다리고 있습니다."),
            "stopping": tr("블랙스크린을 끄고 있습니다…"),
            "off": self._blackscreen_error or tr("OFF · 보조 화면을 그대로 표시합니다."),
            "error": self._blackscreen_error}[state])
        self.stage.blackscreen_on_button.setEnabled(state in {"off", "error"} and not self._closing)
        self.stage.blackscreen_off_button.setEnabled(state in {"starting", "on", "waiting"} and not self._closing)

    # Preparing a file -------------------------------------------------------------------------

    def _select_category(self, category: str) -> None:
        self.category = category
        self.category_selector.set(category)
        set_text_color(self.filename_label, CATEGORY_COLORS[category])
        self._update_preview()

    def _update_preview(self) -> None:
        try:
            name = scene_output_name(self.number_entry.text(), self.title_entry.text(), self.category)
            self.filename_label.setText(str(Path(name).with_suffix(".mp4")) if self.video_toggle.isChecked() else name)
        except AppError:
            self.filename_label.setText(tr("{category}번호_제목.mp3 · 번호와 제목을 입력하세요", category=self.category))

    def _select_source(self, source: str) -> None:
        self.source_selector.set(source)
        self._sources.setCurrentIndex((LINK, FILE).index(source))
        if source == LINK:
            self._stop_midi_preview(tr("MIDI 미리듣기를 중지했습니다."))
        self._mode_changed()

    def _midi_selected(self) -> bool:
        return self.source_selector.value() == FILE and is_midi_source(self.file_entry.text().strip())

    def _file_changed(self) -> None:
        self._stop_midi_preview(tr("MIDI 미리듣기를 중지했습니다."))
        self._mode_changed()

    def _mode_changed(self) -> None:
        """Match the texts and controls to the chosen source, file and output."""
        midi = self._midi_selected()
        if midi and self.video_toggle.isChecked():
            self.video_toggle.setChecked(False)  # Comes back here through its own signal.
            return
        self._update_preview()
        video = self.video_toggle.isChecked()
        if self.source_selector.value() == LINK:
            action = "다운로드 + MP4 저장" if video else "다운로드 + MP3 저장"
        else:
            action = "MP4로 변환 + 저장" if video else "MP3로 변환 + 저장"
        self.action_button.setText(tr(action))
        self.link_hint.setText(tr("최고 해상도 영상을 H.264 + MP3 오디오의 MP4로 저장합니다." if video
                                  else "오디오 전용 형식 중 가장 높은 비트레이트를 골라 MP3로 저장합니다."))
        self.file_hint.setText(tr("내장 FluidR3 음색으로 미리듣고 MP3로 저장할 수 있습니다." if midi
                                  else "영상 원본을 보존하고 프로젝터용 MP4로 변환합니다." if video
                                  else "MIDI, WAV, FLAC 등 음원과 영상의 오디오를 MP3로 변환합니다."))
        self.midi_preview_button.setVisible(midi)
        self._update_controls()

    def _switch_source(self) -> None:
        if not self._busy and self.app_mode == PREPARE:
            self._select_source(FILE if self.source_selector.value() == LINK else LINK)

    def _check_dependencies(self) -> None:
        if not ffmpeg_path().is_file():
            text = tr("앱 폴더에 필요한 파일이 없습니다: ") + ffmpeg_path().relative_to(app_dir()).as_posix()
            self.status.setText(text)
            self._append_log(text)

    def _focus_url(self) -> None:
        if not self._busy and self.app_mode == PREPARE:
            self._select_source(LINK)
            self.url_entry.setFocus()
            self.url_entry.selectAll()

    def _paste_url(self) -> None:
        text = QGuiApplication.clipboard().text().strip()
        if text:
            self.url_entry.setText(text)
        else:
            self.status.setText(tr("클립보드에 복사된 링크가 없습니다."))

    def _browse_file(self) -> None:
        selected = pick_file(self, tr("변환할 파일 선택"), [
            (tr("음원 / 영상 / MIDI 파일"), "*.wav *.m4a *.aac *.flac *.ogg *.opus *.wma *.aiff *.aif *.mp3 *.mp4 *.mkv *.webm *.mov *.mid *.midi"),
            (tr("MIDI 파일"), "*.mid *.midi"), (tr("모든 파일"), "*")])
        if selected is not None:
            self.file_entry.setText(str(selected))
            if not self.title_entry.text().strip():
                self.title_entry.setText(selected.stem)

    def _begin(self) -> None:
        if self._busy or self._closing or self.app_mode != PREPARE:
            return
        number, title, category = self.number_entry.text().strip(), self.title_entry.text().strip(), self.category
        video, settings = self.video_toggle.isChecked(), dict(self.settings)
        from_link = self.source_selector.value() == LINK
        try:
            output_name = scene_output_name(number, title, category)
            if from_link:
                url = _validate_url(self.url_entry.text())
                if video:
                    operation = lambda runner: download_scene_video(url, number, title, runner, settings, category=category)
                else:
                    operation = lambda runner: download_scene_audio(url, number, title, runner, category=category)
            else:
                source = Path(self.file_entry.text().strip()).expanduser()
                if not self.file_entry.text().strip() or not source.is_file():
                    raise AppError(tr("MP3로 변환할 음원 파일을 선택해 주세요."))
                if not is_midi_source(source):  # A MIDI file keeps its name, which decides how it is read.
                    source = source.resolve()
                if video:
                    operation = lambda runner: convert_scene_video(source, number, title, runner, settings, category=category)
                else:
                    operation = lambda runner: convert_scene_file(source, number, title, runner, category=category)
            if not ffmpeg_path().is_file():
                raise AppError(tr("{name} 파일을 찾을 수 없습니다.\n배포본의 폴더 구성을 그대로 유지해 주세요:\n{directory}",
                                  name=ffmpeg_path().name, directory=ffmpeg_path().parent))
        except (AppError, OSError) as error:
            self.last_error = str(error)
            self.status.setText(str(error))
            return
        self._stop_midi_preview()
        self.status.setText(tr("최고 비트레이트 오디오를 찾고 있습니다…") if from_link else tr("MP3 변환을 준비하고 있습니다…"))
        self._append_log(tr("\n── 링크 다운로드 + MP3 ──") if from_link else tr("\n── 파일 MP3 변환 ──"))
        if video:
            output_name = Path(output_name).with_suffix(".mp4").name
            self.status.setText(tr("프로젝터용 영상 다운로드 / 변환을 준비하고 있습니다…"))
            self._append_log(tr("영상 모드 · H.264 + libmp3lame VBR 2"))
        self._append_log(tr("저장할 이름: ") + output_name)
        self._start_job(operation)

    # MIDI preview --------------------------------------------------------------------------------

    def _toggle_midi_preview(self) -> None:
        if self._closing or self.app_mode != PREPARE or not self._midi_selected():
            return
        if self._midi_player.path is not None:
            self._stop_midi_preview(tr("MIDI 미리듣기를 중지했습니다."))
            return
        if self._busy:
            if self._midi_preview_dir is not None:
                self._request_cancel()
            return
        try:
            source = Path(self.file_entry.text().strip()).expanduser()
            if not source.is_file():
                raise AppError(tr("미리 들을 MIDI 파일을 선택해 주세요."))
            self._midi_preview_dir = TemporaryDirectory(prefix="scene-midi-", ignore_cleanup_errors=True)
        except (AppError, OSError) as error:
            self.last_error = str(error)
            self.status.setText(str(error))
            return
        destination = Path(self._midi_preview_dir.name) / "preview.wav"
        self.status.setText(tr("FluidR3 미리듣기를 준비하고 있습니다…"))
        self._append_log(tr("\n── FluidR3 MIDI 미리듣기 ──"))
        self._start_job(lambda runner: render_midi_preview(source, destination, runner), finished_event="midi_preview_ready")

    def _stop_midi_preview(self, status: str | None = None) -> None:
        playing = self._midi_player.path is not None
        self._midi_watch.stop()
        self._midi_player.close()
        if self._midi_preview_dir is not None:
            self._midi_preview_dir.cleanup()
            self._midi_preview_dir = None
        if playing and status is not None:
            self.status.setText(status)
            self._update_controls()

    def _play_midi_preview(self, path: Path) -> None:
        if self._cancel_requested or self._closing:
            self._stop_midi_preview()
            self._finish_job()
            self.status.setText(tr("작업을 취소했습니다."))
            return
        try:
            self._midi_player.open(path)
            self._midi_player.play()
        except (AppError, OSError) as error:
            self._job_failed("failed", str(error))
            return
        self._midi_watch.start()
        self._finish_job()
        self.status.setText(tr("FluidR3 음색으로 MIDI를 재생 중입니다."))

    def _watch_midi_preview(self) -> None:
        try:
            if self._midi_player.mode() == "stopped":
                self._stop_midi_preview(tr("MIDI 미리듣기를 마쳤습니다."))
        except (AppError, OSError) as error:
            self._job_failed("failed", str(error))

    # The running job --------------------------------------------------------------------------------

    def _start_job(self, operation: Callable[[ProcessRunner], Path], *, finished_event: str = "completed") -> None:
        self._busy = True
        self._cancel_requested = False
        self.last_error = None
        self.last_output = None
        runner = self._runner = ProcessRunner(self._mail.post)
        self._set_progress(None)
        self._update_controls()

        def work() -> None:
            try:
                self._mail.post(finished_event, operation(runner))
            except Cancelled as error:
                self._mail.post("cancelled", str(error))
            except AppError as error:
                self._mail.post("failed", str(error))
            except Exception as error:
                self._mail.post("log", traceback.format_exc())
                self._mail.post("failed", tr("예기치 않은 오류가 발생했습니다.\n{error}", error=error))

        self._worker = threading.Thread(target=work, name="scene-audio", daemon=True)
        self._worker.start()

    def _update_controls(self) -> None:
        for widget in (self.number_entry, self.title_entry, self.url_entry, self.file_entry, self.paste_button, self.browse_button,
                       self.action_button, self.category_selector, self.source_selector):
            widget.setEnabled(not self._busy)
        self.cancel_button.setEnabled(self._busy and not self._cancel_requested)
        self.video_toggle.setEnabled(not self._busy and not self._midi_selected())
        text, available = "FluidR3 미리듣기", not self._busy
        if self._midi_player.path is not None:
            text = "미리듣기 정지"
        elif self._midi_preview_dir is not None:
            text, available = "미리듣기 취소", not self._cancel_requested
        self.midi_preview_button.setText(tr(text))
        self.midi_preview_button.setEnabled(available)

    def _request_cancel(self) -> None:
        if self._midi_player.path is not None:
            self._stop_midi_preview(tr("MIDI 미리듣기를 중지했습니다."))
            return
        if not self._busy or self._runner is None or self._cancel_requested:
            return
        self._cancel_requested = True
        self.status.setText(tr("작업을 취소하고 있습니다…"))
        self._update_controls()
        self._runner.cancel()

    def _job_failed(self, event: str, message: str) -> None:
        self.last_error = message
        self._stop_midi_preview()
        self._finish_job()
        self.status.setText(tr("작업을 취소했습니다.") if event == "cancelled" else tr("작업에 실패했습니다. 로그를 확인해 주세요."))
        self._append_log(message)
        self.log_toggle.setChecked(True)
        if event == "failed" and self._show_dialogs and not self._closing:
            show_error(self, tr("SCENE · 작업 오류"), message)

    def _finish_job(self) -> None:
        self._busy = False
        self._cancel_requested = False
        self._runner = None
        self._set_progress(0)
        self._update_controls()

    def _set_progress(self, value: object) -> None:
        if value is None:
            self.progress.setRange(0, 0)  # Moves without a known end.
        else:
            self.progress.setRange(0, 1000)
            self.progress.setValue(round(max(0, min(100, float(value))) * 10))

    def _open_downloads(self) -> None:
        folder = downloads_dir()
        try:
            folder.mkdir(parents=True, exist_ok=True)
        except OSError as error:
            self._show_error(error)
            return
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder)))

    # Closing -------------------------------------------------------------------------------------------

    def _confirm_discarding_edits(self) -> bool:
        if self.editor is None or not self.editor.has_unsaved or not self._show_dialogs:
            return True
        return ask(self, tr("저장하지 않은 편집"), tr("저장하지 않은 편집이 있습니다. 버리고 계속할까요?"))

    def _idle(self) -> bool:
        return (not self._busy and (self._worker is None or not self._worker.is_alive())
                and (self.editor is None or not self.editor.busy))

    def closeEvent(self, event) -> None:
        if self._closed:
            event.accept()
            return
        event.ignore()
        if self._closing:
            return
        editing = self.editor is not None and self.editor.busy
        if self._busy or editing:
            if self._show_dialogs and not ask(self, tr("작업 종료"), tr("진행 중인 작업을 취소하고 창을 닫을까요?")):
                return
            if not self._confirm_discarding_edits():
                return
            self._closing = True
            self._blackscreen.stop()
            self._request_cancel()
            if editing:
                # Closing waits for a batch to clean up or finish swapping files.
                self.editor.cancel()
            self._close_when_idle()
        elif self._confirm_discarding_edits():
            self._quit()

    def _close_when_idle(self) -> None:
        if self._idle():
            self._quit()
        else:
            self._scheduler.after(60, self._close_when_idle)

    def _quit(self) -> None:
        self.shut_down()
        self.close()

    def shut_down(self) -> None:
        """Release every thread, process, device and temporary file of this window."""
        if self._closed:
            return
        self._closed = self._closing = True
        self._update_cancel.set()
        if self._runner is not None:
            self._runner.cancel()
        self._stop_midi_preview()
        self._destroy_workspaces()
        self._blackscreen.close()
        self._mail.close()

    def _destroy_workspaces(self) -> None:
        for name in ("stage", "editor"):
            workspace = getattr(self, name)
            if workspace is not None:
                setattr(self, name, None)
                workspace.close_workspace()
                self._stack.removeWidget(workspace)
                workspace.deleteLater()


def _wait(condition: Callable[[], bool], seconds: float) -> bool:
    deadline = time.monotonic() + seconds
    while not condition() and time.monotonic() < deadline:
        QApplication.processEvents()
        time.sleep(.01)
    return condition()


def _packaging_self_test(report_path: Path, *, operation: tuple[str, str, str, str] | None = None) -> bool:
    """Opt-in release verification exercises this full UI and its message queue."""
    report: dict[str, object] = {"ok": False, "variant": "SCENE App", "compiled": COMPILED, "python": sys.version.split()[0],
                                 "app_dir": str(app_dir()), "platform": sys.platform}
    app: SceneApp | None = None
    try:
        app = SceneApp(show_dialogs=False)
        report.update(ui=type(app).__name__, version=VERSION, language=get_language(), fonts=font_report(),
                      ui_text={"status": app.status.text(), "action": app.action_button.text(), "modes": [tr(LINK), tr(FILE)]})
        if operation is None:
            _test_components(app, report)
        else:
            _test_operation(app, report, *operation)
        report["ok"] = True
    except Exception:
        report["error"] = traceback.format_exc()
    finally:
        if app is not None:
            app.shut_down()
            app.deleteLater()
            QApplication.processEvents()
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return bool(report["ok"])


def _test_components(app: SceneApp, report: dict[str, object]) -> None:
    from PySide6.QtCore import qVersion
    from PySide6.QtMultimedia import QMediaDevices
    import PySide6
    import pymupdf
    import yt_dlp
    import yt_dlp_ejs
    from backend import _js_runtime_args, tool_path
    from scene_web import EMBEDDED, create_browser, webview2_runtime_version

    report.update(qt=qVersion(), pyside=PySide6.__version__, qt_platform=QApplication.platformName())
    for mode in (EDIT, STAGE):  # Every module of the interface is really loaded.
        app.select_mode(mode)
        if app.app_mode != mode:
            raise RuntimeError(app.log.toPlainText())
    report["modes_available"] = True
    report["audio_outputs"] = len(QMediaDevices.audioOutputs())
    report["pdf_available"] = bool(pymupdf.VersionBind)
    report["web_embedded"], report["webview2_runtime"] = EMBEDDED, webview2_runtime_version()
    chromium = [path.name for path in app_dir().rglob("*") if "webenginecore" in path.name.lower()]
    if chromium and COMPILED:
        raise RuntimeError(f"Chromium must not be distributed: {chromium}")
    if EMBEDDED:
        holder = QWidget()
        browser = create_browser(holder)
        arrange(QVBoxLayout(holder), browser.widget)
        holder.resize(320, 240)
        holder.show()
        try:
            answers: list[object] = []
            browser.view.loadHtml('<p id="check">before</p><script>document.getElementById("check").textContent = "JS works";</script>')

            def answered() -> bool:
                if not answers and not browser.view.isLoading():
                    browser.view.runJavaScript('document.getElementById("check").textContent + " " + 6 * 7', answers.append)
                    _wait(lambda: bool(answers), .3)
                    if answers and answers[0] != "JS works 42":
                        answers.clear()
                return bool(answers)

            report["web_javascript"] = _wait(answered, 20)
            if not report["web_javascript"]:
                raise RuntimeError("JavaScript in the system's web view failed.")
        finally:
            browser.dispose()
            holder.close()
    runner = ProcessRunner(lambda _event, _payload: None)
    runtime_name, runtime_path = _js_runtime_args()[-1].split(":", 1)
    if runtime_name != "deno":
        raise RuntimeError("The bundle must use its own Deno runtime.")
    report["runtime"] = runtime_path
    report["javascript"] = runner.run([runtime_path, "eval", "console.log(6 * 7)"])
    if report["javascript"] != ["42"]:
        raise RuntimeError("Bundled JavaScript evaluation failed.")
    report["yt_dlp"] = yt_dlp.version.__version__
    report["ejs_scripts"] = len(list(Path(yt_dlp_ejs.__file__).parent.rglob("*.js")))
    if report["ejs_scripts"] < 2:
        raise RuntimeError("The embedded EJS challenge scripts are missing.")
    with yt_dlp.YoutubeDL({"quiet": True, "skip_download": True}) as ydl:
        report["python_api"] = type(ydl).__name__
    report["ffmpeg"] = runner.run([str(ffmpeg_path()), "-hide_banner", "-version"])[0]
    report["fluidsynth"] = runner.run([str(tool_path("fluidsynth")), "--version"])[0]


def _test_operation(app: SceneApp, report: dict[str, object], kind: str, source: str, number: str, title: str) -> None:
    app.number_entry.setText(number)
    app.title_entry.setText(title)
    app._select_source(FILE if kind == "convert" else LINK)
    (app.file_entry if kind == "convert" else app.url_entry).setText(source)
    app._begin()
    if not _wait(lambda: not app._busy, 90):
        app._request_cancel()
        raise RuntimeError("Packaged workflow timed out.")
    if app.last_error or app.last_output is None:
        raise RuntimeError(app.last_error or "The GUI did not produce output.")
    report["output"] = str(app.last_output)
    report["bytes"] = app.last_output.stat().st_size
    report["log"] = app.log.toPlainText()
    if not report["bytes"] or app.last_output.suffix.lower() != ".mp3":
        raise RuntimeError("The GUI did not produce a nonempty MP3.")


def main() -> int:
    arguments = sys.argv[1:]
    if len(arguments) > 2 and arguments[0] == "--self-test-language" and arguments[1] in {"ko", "en"}:
        set_language(arguments[1])
        arguments = arguments[2:]
        if len(arguments) == 1 and not arguments[0].startswith("--"):
            arguments.insert(0, "--self-test")
    operation = None
    if len(arguments) == 5 and arguments[0] in {"--self-test-convert", "--self-test-download"}:
        operation = (arguments[0].removeprefix("--self-test-"), *arguments[1:4])
    application = prepare_ui()
    if operation is not None or (len(arguments) == 2 and arguments[0] == "--self-test"):
        report = Path(arguments[-1])
        # Inside the event loop, as in ordinary use.
        QTimer.singleShot(0, application, lambda: application.exit(0 if _packaging_self_test(report, operation=operation) else 1))
        return application.exec()
    window = SceneApp()
    window.show()
    return application.exec()


if __name__ == "__main__":
    sys.exit(main())
