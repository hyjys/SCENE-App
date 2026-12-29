"""Edit mode: Audacity-style cutting and effects, mixing tracks, and matching loudness."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
import threading
import traceback
import uuid

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QApplication, QLineEdit, QProgressBar, QStackedWidget, QVBoxLayout, QWidget

import backend
from backend import AppError, Cancelled, ProcessRunner
from i18n import tr
import scene_cache
from scene_effect_bar import Choice, EffectBar, Form, Range
import scene_effects as effects
from scene_leveler import LoudnessPanel
from scene_library import (AUDIO_EXTENSIONS, BACKUP_FOLDER, TrackSettings, category_of, file_signature, list_media,
                           read_directory_settings, replace_media, set_category, work_folder)
from scene_loudness import BatchRunner
from scene_mixer import MixPanel
from scene_player import PcmPlayer
from scene_tasks import Mailbox, every
from scene_wave_view import CueRow, CueTable, WaveView, format_position, parse_position
import scene_waveform as wave
from ui_theme import (CATEGORY_LABELS, Button, Card, Entry, LineLabel, Segments, arrange, ask, column, label, pick_folder, pick_mp3,
                      row, short_path)


CUT, MIX, LEVEL = "컷 편집", "트랙 합치기", "음파 크기 맞추기"
ARRANGING = "구간 반복", "무음 넣기", "이음매 부드럽게"
SOUND = "음량", "이퀄라이저", "피치·속도", "노이즈 줄이기", "에코·울림"
EFFECT_NAMES = ARRANGING + SOUND


@dataclass(eq=False)
class Job:
    runner: ProcessRunner | BatchRunner
    done: Callable[[object], None]
    # Critical work changes files: leaving the mode or closing waits for it.
    critical: bool
    discard: Callable[[object], None] | None = None


class EditWorkspace(QWidget):
    """One show folder, one background job at a time, and the three editing tools."""

    def __init__(self, *, on_error: Callable[[str], None], show_dialogs: bool = True,
                 player_factory: Callable[[], object] = PcmPlayer) -> None:
        super().__init__(objectName="page")
        self.on_error, self.show_dialogs = on_error, show_dialogs
        self.folder: Path | None = None
        self.tracks: list[Path] = []
        self.categories: dict[Path, str | None] = {}
        self.amplifications: dict[Path, float] = {}
        self._suggested: Path | None = None
        self._mail = Mailbox(self._receive)
        self._job: Job | None = None
        self._active = self._closed = False
        self.status = LineLabel(muted=True)
        self.cut = CutEditor(self, player_factory())
        self.mixer = MixPanel(self, player_factory())
        self.level = LoudnessPanel(self)
        self._panels = {CUT: self.cut, MIX: self.mixer, LEVEL: self.level}
        self.tool = CUT
        self._follow = every(self, 40, self._follow_playback)
        self._build()
        self.show_tool(CUT)
        self.update_controls()

    def _build(self) -> None:
        self.tool_selector = Segments(((name, tr(name)) for name in self._panels), height=30)
        self.tool_selector.chosen.connect(self.show_tool)
        self.folder_label = LineLabel(tr("공연 음향 폴더를 선택하세요."), muted=True)
        self.folder_buttons = [Button(tr("폴더 선택"), self._choose_folder, compact=True), Button(tr("새로고침"), self.reload, compact=True),
                               Button(tr("원본 보관 폴더"), self._open_backups, compact=True)]
        self._stack = QStackedWidget()
        for panel in self._panels.values():
            self._stack.addWidget(panel)
        self.progress = QProgressBar()
        self.progress.setTextVisible(False)
        self.progress.setFixedSize(180, 8)
        self.cancel_button = Button(tr("취소"), self.cancel, compact=True)
        # A row that keeps its height, so that starting a job moves nothing.
        bar = QWidget()
        bar.setFixedHeight(28)
        bar.setLayout(row((self.status, 1), self.progress, self.cancel_button, spacing=10))
        arrange(QVBoxLayout(self), row(self.tool_selector, (self.folder_label, 1), *self.folder_buttons, spacing=8), (self._stack, 1), bar,
                margins=(12, 8, 12, 8), spacing=6)
        self._finish_progress()

    # Mode lifetime ------------------------------------------------------------

    @property
    def busy(self) -> bool:
        return self._job is not None and self._job.critical

    @property
    def working(self) -> bool:
        return self._job is not None

    @property
    def has_unsaved(self) -> bool:
        return self.cut.has_unsaved or self.mixer.has_unsaved

    def activate(self, folder: Path | str | None) -> None:
        """Enter the mode, following the stage's folder until another one is chosen."""
        self._active = True
        suggested = Path(folder).resolve() if folder else None
        if suggested is not None and suggested != self._suggested and not self.cut.has_unsaved:
            self._suggested = suggested
            self.load_folder(suggested)
        elif self.folder is not None:
            self.reload()

    def suspend(self) -> None:
        """Leave the mode. Unsaved cuts stay, but playback and measuring stop."""
        self._active = False
        self.cut.stop()
        self.mixer.stop()
        if self._job is not None:
            self._abandon(self._job)

    def close_workspace(self) -> None:
        """Stop everything and release the files of this session."""
        if self._closed:
            return
        self._closed, self._active = True, False
        self._follow.stop()
        if self._job is not None:
            self._abandon(self._job)
        self.cut.release()
        self.mixer.release()

    # Background work ----------------------------------------------------------

    def start(self, work: Callable, done: Callable[[object], None], text: str, *, critical: bool = False,
              batch: bool = False, discard: Callable[[object], None] | None = None) -> bool:
        """Run ``work(runner)`` off the interface thread, then ``done(result)`` on it.

        New work replaces measuring or decoding, but never work that changes files.
        """
        if self.busy:
            self.status.setText(tr("진행 중인 작업을 완료하거나 취소한 뒤 다시 시도하세요."))
            return False
        if self._job is not None:
            self._abandon(self._job)
        job = None

        def emit(kind: str, payload: object) -> None:
            self._mail.post(job, kind, payload)

        runner = BatchRunner(emit) if batch else ProcessRunner(emit)
        job = Job(runner, done, critical, discard)

        def run() -> None:
            try:
                emit("done", work(runner))
            except Cancelled:
                emit("cancelled", None)
            except (AppError, OSError) as exc:
                emit("failed", str(exc))
            except Exception as exc:
                if runner.cancelled:  # Its audio was closed while it was stopping.
                    emit("cancelled", None)
                    return
                traceback.print_exc()
                emit("failed", tr("예기치 않은 오류가 발생했습니다.\n{error}", error=exc))

        self._job = job
        self.status.setText(text)
        self._show_progress(None)
        self.update_controls()
        threading.Thread(target=run, name="scene-editor", daemon=True).start()
        return True

    def cancel(self) -> None:
        if self._job is not None:
            self._job.runner.cancel()
            self.cancel_button.setEnabled(False)

    def _abandon(self, job: Job) -> None:
        job.runner.cancel()
        self._job = None
        self._finish_progress()

    def follow_sound(self) -> None:
        """Keep the playhead moving for as long as something plays."""
        self._follow.start()

    def _follow_playback(self) -> None:
        self.cut.follow_playback()
        self.mixer.follow_playback()
        if not self.cut.playing and not self.mixer.playing:
            self._follow.stop()

    def _receive(self, job: Job, kind: str, payload: object) -> None:
        if job is not self._job or self._closed:
            if kind == "done" and job.discard is not None:
                job.discard(payload)
        elif kind == "progress":
            self._show_progress(payload)
        elif kind == "status":
            self.status.setText(str(payload))
        elif kind in {"done", "cancelled", "failed"}:
            self._job = None
            self._finish_progress()
            if kind == "done":
                self.status.setText("")
                job.done(payload)
            else:
                self.status.setText(tr("작업을 취소했습니다.") if kind == "cancelled" else str(payload).splitlines()[0])
                if kind == "failed":
                    self.on_error(payload)
            self.update_controls()

    def _show_progress(self, value: float | None) -> None:
        self.progress.show()
        self.cancel_button.show()
        if value is None:
            self.cancel_button.setEnabled(True)
            self.progress.setRange(0, 0)  # Moves without a known end.
        else:
            self.progress.setRange(0, 100)
            self.progress.setValue(round(max(0, min(100, value))))

    def _finish_progress(self) -> None:
        self.progress.hide()
        self.cancel_button.hide()

    def update_controls(self) -> None:
        for control in self.folder_buttons:
            control.setEnabled(not self.busy)
        for panel in self._panels.values():
            panel.update_controls()

    # Show folder --------------------------------------------------------------

    def confirm(self, title: str, text: str) -> bool:
        return not self.show_dialogs or ask(self, title, text)

    def confirm_discard(self) -> bool:
        """Ask before another cue or folder replaces an unsaved cut; mixed tracks stay either way."""
        return not self.cut.has_unsaved or self.confirm(tr("저장하지 않은 편집"), tr("저장하지 않은 편집이 있습니다. 버리고 계속할까요?"))

    def _choose_folder(self) -> None:
        folder = pick_folder(self, tr("공연 음향 폴더"), self.folder)
        if folder is not None and self.confirm_discard():
            self.load_folder(folder)

    def load_folder(self, folder: Path) -> None:
        folder = Path(folder).resolve()
        if self.folder != folder:
            self.cut.unload()
            self.level.reset()
        self._read(folder)

    def reload(self) -> None:
        if self.folder is not None:
            self._read(self.folder)

    def _read(self, folder: Path) -> None:
        try:
            tracks = [path for path in list_media(folder) if path.suffix.lower() in AUDIO_EXTENSIONS]
            categories, amplifications = {}, {}
            for directory in {path.parent for path in tracks}:
                entries = read_directory_settings(directory)
                for path in (path for path in tracks if path.parent == directory):
                    entry = entries.get(path.name)
                    categories[path] = category_of(path, entry)
                    amplifications[path] = TrackSettings.from_dict(entry).amplification
        except (AppError, OSError) as exc:
            self.on_error(str(exc))
            return
        self.folder, self.tracks = folder, tracks
        self.categories, self.amplifications = categories, amplifications
        self.folder_label.setText(tr("{folder} · {count}개", folder=short_path(folder), count=len(tracks)))
        self._refresh_tables()
        if self.tool == LEVEL:
            self.level.measure()

    def _refresh_tables(self) -> None:
        for panel in self._panels.values():
            panel.show_tracks()
        self.update_controls()

    def rows(self) -> list[CueRow]:
        return [CueRow(path, self.categories[path],
                       "" if path.parent == self.folder else path.parent.relative_to(self.folder).as_posix())
                for path in self.tracks]

    def tag(self, paths: list[Path], category: str | None) -> None:
        if self.busy:
            return
        try:
            for path in paths:
                self.categories[path] = category_of(path, set_category(path, category))
        except (AppError, OSError) as exc:
            self.on_error(str(exc))
        self._refresh_tables()

    def _open_backups(self) -> None:
        """Open the originals kept for the open cue's folder, or for the show."""
        places = [self.cut.recording.path.parent] if self.cut.recording is not None else []
        places += [self.folder] if self.folder else []
        places += sorted({path.parent for path in self.tracks})
        found = next((place / BACKUP_FOLDER for place in places if (place / BACKUP_FOLDER).is_dir()), None)
        if found is None:
            self.status.setText(tr("아직 보관한 원본이 없습니다. 원본을 바꾸면 이곳에 자동으로 보관합니다."))
            return
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(found)))

    def show_tool(self, tool: str) -> None:
        self.tool = tool
        self.tool_selector.set(tool)
        self.cut.stop()
        self.mixer.stop()
        self._stack.setCurrentWidget(self._panels[tool])
        if tool == LEVEL:
            self.level.measure()
        elif tool == MIX:
            self.mixer.update_controls()

    # Keyboard -----------------------------------------------------------------

    def on_escape(self) -> None:
        if self.cut.playing or self.mixer.playing:
            self.cut.stop()
            self.mixer.stop()
        else:
            self.cancel()

    def handle_key(self, event) -> bool:
        """Run a shortcut, whatever has the focus, except a field being typed in."""
        modifiers = event.modifiers() & ~Qt.KeyboardModifier.KeypadModifier
        control = modifiers == Qt.KeyboardModifier.ControlModifier
        if self.tool == LEVEL or not (control or not modifiers) or isinstance(QApplication.focusWidget(), QLineEdit):
            return False
        command = self._panels[self.tool].shortcut(Qt.Key(event.key()), control)
        if command is not None:
            command()
        return command is not None

    def keyPressEvent(self, event) -> None:
        if not self.handle_key(event):
            super().keyPressEvent(event)


@dataclass(eq=False)
class Recording:
    path: Path
    signature: tuple[int, int]
    source: wave.Source

    @property
    def pcm(self) -> wave.PcmFile:
        return self.source.pcm

    @property
    def whole(self) -> wave.Timeline:
        return (wave.Segment(0, self.pcm.frames, source=self.source),)

    def close(self) -> None:
        self.source.close()


class CutEditor(QWidget):
    """Cut one cue on its waveform; nothing touches the file until it is saved."""

    def __init__(self, workspace: EditWorkspace, player) -> None:
        super().__init__()
        self.workspace = workspace
        self.recording: Recording | None = None
        self.timeline: wave.Timeline = ()
        self._saved: wave.Timeline = ()
        self._exported: wave.Timeline | None = None
        self._undo: list[tuple[wave.Timeline, tuple[int, int]]] = []
        self._redo: list[tuple[wave.Timeline, tuple[int, int]]] = []
        # Audio of the recording, of effects and of the clipboard, closed once nothing uses it.
        self._sources: set[wave.Source] = set()
        self._clipboard: tuple[wave.Source, wave.Timeline] | None = None
        self._trial: tuple[tuple, effects.Result, Path] | None = None
        self._effect = ""
        self._cache: Path | None = None
        self._player = player
        self._rendered: tuple[wave.Timeline, Path] | None = None
        self._play_end = 0
        self._play_origin, self._play_scale = 0, 1.0
        self.table = CueTable(on_select=self.open, on_tag=workspace.tag)
        self.table.setFixedWidth(270)
        arrange(QVBoxLayout(self), row(self.table, (self._build_editor(), 1), spacing=8))

    def _build_editor(self) -> Card:
        def small(text: str, command: Callable[[], object], **options) -> Button:
            return Button(text, command, compact=True, narrow=True, **options)

        self.title = LineLabel(tr("왼쪽에서 편집할 음원을 선택하세요."), size=15, bold=True)
        self.info = label(muted=True, size=12)
        self.view = WaveView()
        self.view.selected.connect(self._selection_changed)
        self.view.clear(tr("음원을 선택하면 음파가 표시됩니다."))
        self._zoom_buttons = [small("－", lambda: self.view.zoom(1 / 1.6), width=30), small("＋", lambda: self.view.zoom(1.6), width=30),
                              small(tr("구간 확대"), self.view.zoom_to_selection), small(tr("전체 보기"), self.view.fit)]
        self.play_button = Button(tr("▶ 재생"), self.toggle, accent=True, compact=True, width=76)
        self.time_label = label(format_position(0), size=14, bold=True)
        self.time_label.setMinimumWidth(84)
        self.start_entry, self.end_entry = Entry(width=86), Entry(width=86)
        self._entries = [self.start_entry, self.end_entry]
        for field in self._entries:
            field.committed.connect(self._typed_selection)
        self.length_label = label(muted=True, size=12)

        self._range_buttons = [small(text, command) for text, command in (
            (tr("선택 구간 삭제"), self.delete), (tr("선택 구간만 남기기"), self.trim), (tr("무음으로"), self.silence),
            (tr("복사"), self.copy), (tr("잘라내기"), self.cut_out),
            (tr("페이드 인"), lambda: self.fade(0, 1)), (tr("페이드 아웃"), lambda: self.fade(1, 0)))]
        self.paste_button = small(tr("붙여넣기"), self.paste)
        self.undo_button, self.redo_button = small(tr("실행 취소"), self.undo), small(tr("다시 실행"), self.redo)
        self._effect_buttons = {name: small(tr(name), lambda n=name: self.choose_effect(n), toggle=True) for name in EFFECT_NAMES}
        trim = small(tr("앞뒤 무음 제거"), self.trim_silence)
        self._whole_buttons = [trim, *self._effect_buttons.values()]
        self.effect_bar = EffectBar(on_error=self.workspace_status, on_close=lambda: self.choose_effect(""))
        self.effect_bar.hide()
        self._forms = self._effect_forms()
        self.export_button = Button(tr("다른 이름으로 저장"), self.export, width=140)
        self.save_button = Button(tr("원본 교체 저장"), self.save, accent=True, width=150)
        hint = label(tr("드래그: 구간 선택 · Space: 재생/정지 · Delete: 삭제 · Ctrl+C / X / V: 복사/잘라내기/붙여넣기 · Ctrl+Z / Y: 취소/다시 · Ctrl+휠: 확대"),
                     muted=True, size=12, wrap=True)
        return Card(layout=column(
            row((self.title, 1), self.info, *self._zoom_buttons, spacing=4), (self.view, 1), self.view.scrollbar,
            row(self.play_button, self.time_label, label(tr("선택 시작"), muted=True, size=12), self.start_entry,
                label(tr("끝"), muted=True, size=12), self.end_entry, self.length_label, 1),
            row(*self._range_buttons[:5], self.paste_button, 1, self.undo_button, self.redo_button, spacing=4),
            row(*self._range_buttons[5:], trim, *(self._effect_buttons[name] for name in ARRANGING), 1, spacing=4),
            row(*(self._effect_buttons[name] for name in SOUND), 1, spacing=4), self.effect_bar,
            row((hint, 1), self.export_button, self.save_button, spacing=8), margins=(12, 8, 12, 10), spacing=4))

    # Opening ------------------------------------------------------------------

    @property
    def has_unsaved(self) -> bool:
        return self.recording is not None and self.timeline not in (self._saved, self._exported)

    @property
    def playing(self) -> bool:
        return self._player.path is not None

    def show_tracks(self) -> None:
        message = tr("음원 파일이 없습니다.") if self.workspace.folder else tr("공연 음향 폴더를 선택하세요.")
        self.table.show_rows(self.workspace.rows(), message)
        if self.recording is not None:
            self.view.category = self.workspace.categories.get(self.recording.path, self.view.category)
            self.view.redraw()
            self._show_info()

    def _temporary(self) -> Path:
        if self._cache is None:
            self._cache = scene_cache.new_directory()
        return self._cache / f"{uuid.uuid4().hex}.wav"

    def open(self, path: Path) -> None:
        if self.workspace.busy or (self.recording is not None and self.recording.path == path):
            return
        if not self.workspace.confirm_discard():
            return
        self.unload(tr("음파를 읽는 중…"))
        self.table.select(path)
        self.title.setText(path.name)
        destination = self._temporary()

        def work(runner) -> Recording:
            signature = file_signature(path)
            try:
                wave.decode(path, destination, runner)
            except BaseException:
                destination.unlink(missing_ok=True)
                raise
            return Recording(path, signature, wave.Source.open(destination, runner))

        self.workspace.start(work, self._opened, tr("음파를 읽는 중… {name}", name=path.name), discard=Recording.close)

    def _opened(self, recording: Recording) -> None:
        self.recording = recording
        self._sources.add(recording.source)
        self.timeline = self._saved = recording.whole
        self.view.show_sound(recording.pcm, recording.source.peaks, self.timeline, self.workspace.categories.get(recording.path))
        self._selection_changed()
        self._show_info()

    def unload(self, message: str | None = None) -> None:
        self.stop()
        self.view.clear(message or tr("음원을 선택하면 음파가 표시됩니다."))
        self.recording = None
        self._forget_render()
        self._forget_trial()
        self.timeline = self._saved = ()
        self._exported = None
        self._undo.clear()
        self._redo.clear()
        self._release_sources()
        self.table.select(None)
        self.title.setText(tr("왼쪽에서 편집할 음원을 선택하세요."))
        self.info.setText("")
        self._selection_changed()
        self.update_controls()

    def release(self) -> None:
        self._player.close()
        self.view.clear()  # It may be painted once more before it is deleted.
        self.recording = None
        self._forget_render()
        for source in self._sources:
            source.close()
        self._sources.clear()
        if self._cache is not None:
            scene_cache.clear(self._cache)

    def _show_info(self) -> None:
        recording = self.recording
        if recording is None:
            return
        self.title.setText(recording.path.name + (" *" if self.has_unsaved else ""))
        parts = [CATEGORY_LABELS[self.view.category]] if self.view.category else []
        parts += [format_position(wave.length(self.timeline) / recording.pcm.rate),
                  tr("스테레오") if recording.pcm.channels == 2 else tr("모노"), f"{recording.pcm.rate:,} Hz"]
        amplification = self.workspace.amplifications.get(recording.path, 100)
        if amplification != 100:
            parts.append(tr("무대 증폭 {percent}%", percent=f"{amplification:g}"))
        self.info.setText(" · ".join(parts))

    def update_controls(self) -> None:
        ready = self.recording is not None and not self.workspace.busy
        first, last = self.view.selection

        def allow(controls, condition: bool) -> None:
            for control in controls:
                control.setEnabled(condition)

        allow([self.play_button, self.export_button, *self._entries, *self._zoom_buttons], ready)
        allow(self._range_buttons, ready and last > first)
        allow([*self._whole_buttons, *self.effect_bar.buttons], ready)
        allow([self.paste_button], ready and self._clipboard is not None)
        allow([self.undo_button], ready and bool(self._undo))
        allow([self.redo_button], ready and bool(self._redo))
        allow([self.save_button], ready and self.timeline != self._saved)
        self.play_button.setText(tr("■ 정지") if self.playing else tr("▶ 재생"))

    def workspace_status(self, text: str) -> None:
        self.workspace.status.setText(text)

    # Selection ----------------------------------------------------------------

    def _selection_changed(self) -> None:
        rate = self.recording.pcm.rate if self.recording is not None else 1
        first, last = self.view.selection
        self.start_entry.setText(format_position(first / rate))
        self.end_entry.setText(format_position(last / rate))
        self.length_label.setText(tr("길이 {time}", time=format_position((last - first) / rate)) if last > first else "")
        if not self.playing:
            self.time_label.setText(format_position(first / rate))
        self.update_controls()

    def _typed_selection(self) -> None:
        if self.recording is None:
            return
        rate = self.recording.pcm.rate
        try:
            first, last = (round(parse_position(field.text()) * rate) for field in self._entries)
        except AppError as exc:
            self.workspace.status.setText(str(exc))
            self._selection_changed()
            return
        shown = [round(parse_position(format_position(frame / rate)) * rate) for frame in self.view.selection]
        # Leaving a field unchanged must not round the selection to milliseconds.
        if [first, last] != shown:
            self.view.set_selection(first, last)

    # Editing ------------------------------------------------------------------

    def _apply(self, timeline: wave.Timeline, selection: tuple[int, int]) -> None:
        if not wave.length(timeline):
            self.workspace.status.setText(tr("음원 전체를 지울 수는 없습니다."))
            return
        self._undo.append((self.timeline, self.view.selection))
        self._redo.clear()
        self._show_timeline(timeline, selection)
        self._release_sources()

    def _show_timeline(self, timeline: wave.Timeline, selection: tuple[int, int]) -> None:
        self.stop()
        self.timeline = timeline
        self.view.set_timeline(timeline, selection)
        self._selection_changed()
        self._show_info()

    def _range(self) -> tuple[int, int] | None:
        """The selection when editing is possible right now."""
        first, last = self.view.selection
        if self.recording is None or self.workspace.busy:
            return None
        if first == last:
            self.workspace.status.setText(tr("음파 위에서 드래그해 구간을 먼저 선택하세요."))
            return None
        return first, last

    def _quiet_range(self) -> tuple[int, int] | None:
        found = self._range()
        if found is None:
            return None
        first, last = (wave.quiet_point(self.recording.pcm, self.timeline, frame) for frame in found)
        return (first, last) if first < last else found

    def delete(self) -> None:
        if found := self._quiet_range():
            self._apply(wave.delete(self.timeline, *found), (found[0], found[0]))

    def trim(self) -> None:
        if found := self._quiet_range():
            self._apply(wave.crop(self.timeline, *found), (0, 0))

    def silence(self) -> None:
        if found := self._quiet_range():
            self._apply(wave.silence(self.timeline, *found), found)

    def fade(self, begin: float, finish: float) -> None:
        if found := self._range():
            self._apply(wave.fade(self.timeline, *found, begin, finish), found)

    def trim_silence(self) -> None:
        if self.recording is None or self.workspace.busy:
            return
        total = wave.length(self.timeline)
        first, last = wave.sounding_range(self.recording.pcm, self.timeline)
        if (first, last) == (0, total):
            self.workspace_status(tr("앞뒤에 잘라 낼 무음이 없습니다."))
            return
        self._apply(wave.crop(self.timeline, first, last), (0, 0))
        rate = self.recording.pcm.rate
        self.workspace_status(tr("앞 {lead}초, 뒤 {tail}초의 무음을 잘라 냈습니다.", lead=f"{first / rate:.2f}",
                                 tail=f"{(total - last) / rate:.2f}"))

    # Clipboard ----------------------------------------------------------------

    def copy(self) -> None:
        if found := self._quiet_range():
            self._clipboard = self.recording.source, wave.crop(self.timeline, *found)
            self._release_sources()
            self.workspace_status(tr("{seconds}초를 복사했습니다. 다른 음원을 열어 붙여 넣을 수도 있습니다.",
                                     seconds=f"{(found[1] - found[0]) / self.recording.pcm.rate:.2f}"))
            self.update_controls()

    def cut_out(self) -> None:
        if found := self._quiet_range():
            self._clipboard = self.recording.source, wave.crop(self.timeline, *found)
            self._apply(wave.delete(self.timeline, *found), (found[0], found[0]))
            self.update_controls()

    def paste(self) -> None:
        """Put the copied part at the cursor, or in place of the selection."""
        if self.recording is None or self.workspace.busy or self._clipboard is None:
            return
        origin, copied = self._clipboard
        target = self.recording.pcm
        if (origin.pcm.rate, origin.pcm.channels) == (target.rate, target.channels):
            self._insert(copied)
            return
        folder, before = self._temporary().parent, self.timeline

        def done(source: wave.Source) -> None:
            self._sources.add(source)
            if self.timeline == before:
                self._insert((wave.Segment(0, source.pcm.frames, source=source),))
            else:
                self._release_sources()

        self.workspace.start(lambda runner: effects.convert(origin.pcm, copied, target, folder, runner), done,
                             tr("복사한 구간을 이 음원에 맞게 바꾸는 중…"), discard=wave.Source.close)

    def _insert(self, added: wave.Timeline) -> None:
        first, last = self.view.selection
        first = wave.quiet_point(self.recording.pcm, self.timeline, first)
        last = max(first, wave.quiet_point(self.recording.pcm, self.timeline, last))
        self._apply(wave.insert(wave.delete(self.timeline, first, last), first, added), (first, first + wave.length(added)))

    def _release_sources(self) -> None:
        """Close audio that neither the edit, its history nor the clipboard still plays."""
        timelines = [self.timeline, self._saved, self._exported or (),
                     *(timeline for timeline, _selection in (*self._undo, *self._redo))]
        used = {self.recording.source} if self.recording is not None else set()
        if self._clipboard is not None:
            used.add(self._clipboard[0])
            timelines.append(self._clipboard[1])
        if self._trial is not None:
            timelines.append(self._trial[1][0])
        used.update(segment.source for timeline in timelines for segment in timeline)
        for source in self._sources - used:
            source.close()
        self._sources &= used

    # Effects ------------------------------------------------------------------

    def _effect_forms(self) -> dict[str, Form]:
        def effect(make: Callable[[dict], effects.Effect], *controls) -> Form:
            return Form(controls, lambda values: self.apply_effect(make(values)),
                        lambda values: self.preview_effect(make(values)))

        return {
            "구간 반복": Form((Range("times", tr("모두 몇 번 재생"), 2, 50, 2),), lambda values: self.repeat(round(values["times"]))),
            "무음 넣기": Form((Range("seconds", tr("무음 길이 (초)"), .1, 60, 1, .1),), lambda values: self.insert_silence(values["seconds"])),
            "이음매 부드럽게": Form((Range("seconds", tr("겹치는 길이 (초)"), .01, 5, .1, .01),), lambda values: self.smooth(values["seconds"])),
            "음량": effect(lambda v: effects.Gain(v["gain"]), Range("gain", tr("음량 (dB)"), -30, 30, 3, .5)),
            "이퀄라이저": effect(lambda v: effects.Equalizer(v["low"], v["mid"], v["high"]), Range("low", tr("저음"), -15, 15, 0, .5),
                            Range("mid", tr("중음"), -15, 15, 0, .5), Range("high", tr("고음"), -15, 15, 0, .5)),
            "피치·속도": effect(lambda v: effects.Speed(v["pitch"], v["speed"]), Range("pitch", tr("피치 (반음)"), -12, 12, 0, .5),
                             Range("speed", tr("속도 (%)"), 25, 400, 100)),
            "노이즈 줄이기": effect(lambda v: effects.Denoise(v["reduction"]),
                               Choice("reduction", ((10, tr("약하게")), (20, tr("보통")), (35, tr("강하게"))), 20)),
            "에코·울림": effect(lambda v: effects.Echo(v["kind"], v["amount"]),
                            Choice("kind", (("room", tr("방")), ("hall", tr("공연장")), ("cave", tr("동굴")), ("echo", tr("메아리")),
                                            ("speaker", tr("안내 방송"))), "hall"), Range("amount", tr("세기 (%)"), 5, 100, 35)),
        }

    def choose_effect(self, name: str) -> None:
        """Open an effect's settings; choosing it again closes them."""
        self._effect = "" if name == self._effect else name
        for key, control in self._effect_buttons.items():
            control.setChecked(key == self._effect)
        if self._effect:
            self.effect_bar.show_form(self._effect, self._forms[self._effect])
            self.effect_bar.show()
            if self._effect in SOUND:
                self.workspace_status(tr("선택한 구간에 적용합니다. 선택이 없으면 음원 전체에 적용합니다."))
        else:
            self.effect_bar.hide()
        self.update_controls()

    def _effect_range(self) -> tuple[int, int]:
        first, last = self.view.selection
        return (first, last) if last > first else (0, wave.length(self.timeline))

    def repeat(self, times: int) -> None:
        if self.recording is None or self.workspace.busy:
            return
        first, last = self._effect_range()
        first, last = (wave.quiet_point(self.recording.pcm, self.timeline, frame) for frame in (first, last))
        if first >= last:
            return
        if (wave.length(self.timeline) + (last - first) * (times - 1)) * 2 * self.recording.pcm.channels > 0xF0000000:
            self.workspace_status(tr("음원이 너무 길어 저장할 수 없습니다."))
            return
        self._apply(wave.repeat(self.timeline, first, last, times), (first, first + (last - first) * times))
        self.workspace_status(tr("구간을 {times}번 이어 붙였습니다. 이은 자리가 들리면 ‘이음매 부드럽게’를 적용하세요.", times=times))

    def insert_silence(self, seconds: float) -> None:
        if self.recording is None or self.workspace.busy:
            return
        frames = round(seconds * self.recording.pcm.rate)
        position = wave.quiet_point(self.recording.pcm, self.timeline, self.view.selection[0])
        self._apply(wave.insert(self.timeline, position, (wave.Segment(0, frames, True),)), (position, position + frames))

    def smooth(self, seconds: float) -> None:
        """Crossfade the joins in the selection, or all of them."""
        if self.recording is None or self.workspace.busy:
            return
        first, last = self.view.selection
        everywhere = first == last
        positions = [mark for mark in wave.joins(self.timeline) if everywhere or first <= mark <= last]
        if not positions:
            self.workspace_status(tr("부드럽게 할 이음매(점선)가 없습니다."))
            return
        source, before, folder = self.recording.source, self.timeline, self._temporary().parent
        frames = max(1, round(seconds * source.pcm.rate))
        self._start_effect(lambda runner: effects.smooth(source, before, positions, frames, folder, runner), before,
                           lambda timeline: self._apply(timeline, (first, first if everywhere else min(last, wave.length(timeline)))),
                           tr("이음매를 부드럽게 잇는 중…"), lambda timeline: timeline)

    def _start_effect(self, work, before: wave.Timeline, use, text: str, timeline_of) -> None:
        """Run an effect off the interface thread and adopt its audio only while the edit is unchanged."""
        def adopt(result) -> None:
            self._sources.update(segment.source for segment in timeline_of(result) if segment.source is not None)
            if self.timeline == before and self.recording is not None:
                use(result)
            self._release_sources()

        def discard(result) -> None:
            for source in {segment.source for segment in timeline_of(result)} - self._sources - {None}:
                source.close()

        self.stop()
        self.workspace.start(work, adopt, text, discard=discard)

    def apply_effect(self, effect: effects.Effect) -> None:
        if self.recording is None or self.workspace.busy:
            return
        first, last = self._effect_range()
        chosen, whole = (effect, self.timeline, first, last), self.view.selection[0] == self.view.selection[1]
        shown = lambda result: self._apply(result[0], (0, 0) if whole else result[1])
        if self._trial is not None and self._trial[0] == chosen:
            result = self._trial[1]
            self.stop()
            shown(result)
            self._forget_trial()
            return
        self._forget_trial()
        source, folder = self.recording.source, self._temporary().parent
        self._start_effect(lambda runner: effects.apply(source, chosen[1], first, last, effect, folder, runner), chosen[1],
                           shown, tr("효과를 적용하는 중…"), lambda result: result[0])

    def preview_effect(self, effect: effects.Effect) -> None:
        """Play the part with the effect, without changing the edit."""
        if self.recording is None or self.workspace.busy:
            return
        first, last = self._effect_range()
        chosen = effect, self.timeline, first, last
        if self._trial is not None and self._trial[0] == chosen:
            self._play_trial()
            return
        self.stop()
        self._forget_trial()
        source, sound = self.recording.source, self._temporary()

        def work(runner) -> tuple[effects.Result, Path]:
            timeline, selection = effects.apply(source, chosen[1], first, last, effect, sound.parent, runner)
            try:
                # Two more seconds let an echo ring and show how the next part follows.
                end = min(wave.length(timeline), selection[1] + 2 * source.pcm.rate)
                self._render(source.pcm, wave.crop(timeline, selection[0], end), sound, runner)
            except BaseException:
                for made in {segment.source for segment in timeline} - {segment.source for segment in chosen[1]} - {None}:
                    made.close()
                raise
            return (timeline, selection), sound

        def play(result) -> None:
            self._trial = chosen, *result
            self._play_trial()

        self._start_effect(work, chosen[1], play, tr("효과를 미리 들을 준비를 하는 중…"), lambda result: result[0][0])

    def _forget_trial(self) -> None:
        if self._trial is not None:
            path, self._trial = self._trial[2], None
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass
            self._release_sources()

    def _play_trial(self) -> None:
        (_effect, _timeline, first, last), (_result, selection), path = self._trial
        self.stop()
        # The playhead moves over the unchanged waveform at the effect's own speed.
        self._play_origin, self._play_scale = first, (last - first) / max(1, selection[1] - selection[0])
        self._play_end = wave.length(self.timeline)
        self._start_player(path, 0, None)

    def undo(self) -> None:
        self._travel(self._undo, self._redo)

    def redo(self) -> None:
        self._travel(self._redo, self._undo)

    def _travel(self, source: list, target: list) -> None:
        if source and self.recording is not None and not self.workspace.busy:
            target.append((self.timeline, self.view.selection))
            self._show_timeline(*source.pop())

    def shortcut(self, key: Qt.Key, control: bool) -> Callable[[], None] | None:
        if self.recording is None:
            return None
        return ({Qt.Key.Key_Z: self.undo, Qt.Key.Key_Y: self.redo, Qt.Key.Key_S: self.save, Qt.Key.Key_A: self.select_all,
                 Qt.Key.Key_C: self.copy, Qt.Key.Key_X: self.cut_out, Qt.Key.Key_V: self.paste} if control else {
            Qt.Key.Key_Space: self.toggle, Qt.Key.Key_Delete: self.delete, Qt.Key.Key_Backspace: self.delete,
            Qt.Key.Key_Home: lambda: self.view.set_selection(0, 0),
            Qt.Key.Key_End: lambda: self.view.set_selection(self.view.frames, self.view.frames)}).get(key)

    def select_all(self) -> None:
        self.view.set_selection(0, self.view.frames)

    # Playback -----------------------------------------------------------------

    def toggle(self) -> None:
        if self.playing:
            self.stop()
        else:
            self.play()

    def play(self) -> None:
        """Play the selection, or everything from the cursor."""
        if self.recording is None or self.workspace.busy:
            return
        if self.timeline == self.recording.whole:
            self._play_file(self.recording.pcm.path)
        elif self._rendered is not None and self._rendered[0] == self.timeline:
            self._play_file(self._rendered[1])
        else:
            self._forget_render()
            pcm, timeline, destination = self.recording.pcm, self.timeline, self._temporary()

            def done(path: Path) -> None:
                self._rendered = (timeline, path)
                if self.timeline == timeline:
                    self._play_file(path)

            self.workspace.start(lambda runner: self._render(pcm, timeline, destination, runner), done,
                                 tr("편집한 음원을 재생할 준비를 하는 중…"),
                                 discard=lambda path: path.unlink(missing_ok=True))

    @staticmethod
    def _render(pcm: wave.PcmFile, timeline: wave.Timeline, destination: Path, runner: ProcessRunner) -> Path:
        try:
            wave.write_wav(pcm, timeline, destination, runner)
        except BaseException:
            destination.unlink(missing_ok=True)
            raise
        return destination

    def _forget_render(self) -> None:
        if self._rendered is not None:
            try:
                self._rendered[1].unlink(missing_ok=True)
            except OSError:
                pass
            self._rendered = None

    def _play_file(self, path: Path) -> None:
        rate, total = self.recording.pcm.rate, wave.length(self.timeline)
        first, last = self.view.selection
        if first == last:
            first, last = (0 if first >= total else first), total
        self._play_end, self._play_origin, self._play_scale = last, 0, 1.0
        self._start_player(path, first / rate, None if last == total else last / rate)

    def _start_player(self, path: Path, start: float, until: float | None) -> None:
        try:
            self._player.open(path)
            self._player.seek(start)
            self._player.play(until)
        except AppError as exc:
            self._player.close()
            self.workspace.status.setText(str(exc).splitlines()[0])
            self.workspace.on_error(str(exc))
        else:
            self.workspace.follow_sound()
        self.update_controls()

    def follow_playback(self) -> None:
        if not self.playing:
            return
        try:
            position, finished = self._player.position(), self._player.mode() == "stopped"
        except AppError as exc:
            self.stop()
            self.workspace.on_error(str(exc))
            return
        if finished:
            self.stop()
            return
        rate = self.recording.pcm.rate
        frame = min(self._play_end, self._play_origin + round(position * self._play_scale * rate))
        self.time_label.setText(format_position(frame / rate))
        self.view.set_playhead(frame)

    def stop(self) -> None:
        if self.playing:
            self._player.close()
            self.view.set_playhead(None)
            self._selection_changed()

    # Saving -------------------------------------------------------------------

    def _encode(self, pcm: wave.PcmFile, timeline: wave.Timeline, output: Path, rendered: Path,
                runner: ProcessRunner) -> None:
        """Encode once from the decoded original, with the preparation mode's MP3 settings."""
        self._render(pcm, timeline, rendered, runner)
        try:
            runner.progress_duration = wave.length(timeline) / pcm.rate
            runner.run(backend.mp3_command(rendered, output, overwrite=True))
        finally:
            rendered.unlink(missing_ok=True)
        if not output.is_file() or not output.stat().st_size:
            raise AppError(tr("FFmpeg가 MP3 결과 파일을 만들지 못했습니다."))

    def save(self) -> None:
        recording, timeline = self.recording, self.timeline
        if recording is None or self.workspace.busy or timeline == self._saved:
            return
        self.stop()
        rendered = self._temporary()

        def work(runner):
            path = recording.path
            if not path.is_file() or file_signature(path) != recording.signature:
                raise AppError(tr("편집을 시작한 뒤 원본 파일이 바뀌었습니다. 다른 이름으로 저장하세요.\n{path}", path=path))
            with work_folder(path.parent) as folder:
                encoded = folder / "cut.mp3"
                self._encode(recording.pcm, timeline, encoded, rendered, runner)
                runner.check_cancelled()
                return replace_media(path, encoded)

        def done(change) -> None:
            recording.path, recording.signature = change.output, change.signature
            self._saved, self._exported = timeline, None
            self.table.select(change.output)
            self.workspace.reload()
            self.workspace.status.setText(tr("저장 완료 · {name} (원본은 {folder} 폴더에 보관)",
                                             name=change.output.name, folder=BACKUP_FOLDER))

        self.workspace.start(work, done, tr("MP3로 저장하는 중…"), critical=True)

    def export(self) -> None:
        recording, timeline = self.recording, self.timeline
        if recording is None or self.workspace.busy:
            return
        self.stop()
        destination = pick_mp3(self, tr("다른 이름으로 저장"), recording.path.with_name(tr("{name}_편집.mp3", name=recording.path.stem)))
        if destination is None:
            return
        if destination.resolve() == recording.path:
            self.workspace.on_error(tr("지금 편집하는 파일입니다. ‘원본 교체 저장’을 사용하세요."))
            return
        rendered, partial = self._temporary(), destination.with_name(f".{uuid.uuid4().hex}.mp3")

        def work(runner) -> Path:
            try:
                self._encode(recording.pcm, timeline, partial, rendered, runner)
                runner.check_cancelled()
                partial.replace(destination)
            finally:
                partial.unlink(missing_ok=True)
            return destination

        def done(path: Path) -> None:
            self._exported = timeline
            self.workspace.reload()
            self.workspace.status.setText(tr("저장 완료 · {name}", name=path.name))

        self.workspace.start(work, done, tr("MP3로 저장하는 중…"), critical=True)
