"""Edit mode: Audacity-style cutting, and matching the loudness of a show's cues."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
import os
from pathlib import Path
import queue
import re
import threading
import tkinter as tk
from tkinter import filedialog, messagebox
import traceback
import uuid

import customtkinter as ctk

import backend
from backend import AppError, Cancelled, ProcessRunner
from i18n import tr
import scene_cache
from scene_audio import MciPlayer
from scene_leveler import LoudnessPanel
from scene_library import (AUDIO_EXTENSIONS, BACKUP_FOLDER, TrackSettings, category_of, file_signature, list_media,
                           read_directory_settings, replace_media, set_category, work_folder)
from scene_loudness import BatchRunner
from scene_wave_view import CueRow, CueTable, WaveView, format_position
import scene_waveform as wave
from ui_theme import BACKGROUND, CATEGORY_LABELS, button, font, label, short_path


CUT, LEVEL = "컷 편집", "음파 크기 맞추기"


def parse_position(text: str) -> float:
    """Read ``83.5``, ``1:23.5`` or ``1:02:03`` as seconds."""
    match = re.fullmatch(r"\s*(?:(?:(\d+):)?(\d+):)?(\d+(?:\.\d*)?|\.\d+)\s*", text)
    if not match:
        raise AppError(tr("시간은 분:초 또는 초로 입력하세요. (예: 1:23.5)"))
    hours, minutes, seconds = (float(part or 0) for part in match.groups())
    return hours * 3600 + minutes * 60 + seconds


@dataclass(eq=False)
class Job:
    runner: ProcessRunner | BatchRunner
    done: Callable[[object], None]
    # Critical work changes files: leaving the mode or closing waits for it.
    critical: bool
    discard: Callable[[object], None] | None = None


class EditWorkspace(ctk.CTkFrame):
    """One show folder, one background job at a time, and the two editing tools."""

    def __init__(self, parent, *, on_error: Callable[[str], None], show_dialogs: bool = True) -> None:
        super().__init__(parent, fg_color=BACKGROUND, corner_radius=0)
        self.on_error, self.show_dialogs = on_error, show_dialogs
        self.folder: Path | None = None
        self.tracks: list[Path] = []
        self.categories: dict[Path, str | None] = {}
        self.amplifications: dict[Path, float] = {}
        self._suggested: Path | None = None
        self._events: queue.Queue = queue.Queue()
        self._job: Job | None = None
        self._poll_id = None
        self._active = self._closed = False
        self._pulsing = False
        self.columnconfigure(0, weight=1)
        self.rowconfigure(1, weight=1)
        self._build_header()
        host = ctk.CTkFrame(self, fg_color="transparent")
        host.grid(row=1, column=0, sticky="nsew", padx=12, pady=(0, 4))
        host.columnconfigure(0, weight=1)
        host.rowconfigure(0, weight=1)
        self.cut = CutEditor(host, self)
        self.level = LoudnessPanel(host, self)
        for panel in (self.cut, self.level):
            panel.grid(row=0, column=0, sticky="nsew")
        self.tool = CUT
        self._show_tool(CUT)
        self._build_status()
        self.winfo_toplevel().bind("<KeyPress>", self._key, add="+")
        self.update_controls()

    def _build_header(self) -> None:
        header = ctk.CTkFrame(self, fg_color="transparent")
        header.grid(row=0, column=0, sticky="ew", padx=14, pady=(8, 6))
        header.columnconfigure(1, weight=1)
        self.tool_selector = ctk.CTkSegmentedButton(header, values=[tr(CUT), tr(LEVEL)], font=font(13), command=self._show_tool)
        self.tool_selector.grid(row=0, column=0, sticky="w")
        self.folder_var = tk.StringVar(self, tr("공연 음향 폴더를 선택하세요."))
        label(header, textvariable=self.folder_var, muted=True).grid(row=0, column=1, sticky="ew", padx=14)
        self.folder_buttons = [
            button(header, text=tr("폴더 선택"), compact=True, command=self._choose_folder),
            button(header, text=tr("새로고침"), compact=True, command=self.reload),
            button(header, text=tr("원본 보관 폴더"), compact=True, width=110, command=self._open_backups)]
        for column, control in enumerate(self.folder_buttons, start=2):
            control.grid(row=0, column=column, padx=(6, 0))

    def _build_status(self) -> None:
        bar = ctk.CTkFrame(self, fg_color="transparent")
        bar.grid(row=2, column=0, sticky="ew", padx=14, pady=(0, 8))
        bar.columnconfigure(0, weight=1)
        self.status_var = tk.StringVar(self, "")
        self.status_label = label(bar, textvariable=self.status_var, muted=True)
        self.status_label.grid(row=0, column=0, sticky="ew")
        self.progress = ctk.CTkProgressBar(bar, width=180, height=8)
        self.progress.set(0)
        self.progress.grid(row=0, column=1, padx=10)
        self.cancel_button = button(bar, text=tr("취소"), compact=True, command=self.cancel)
        self.cancel_button.grid(row=0, column=2)
        self.progress.grid_remove()
        self.cancel_button.grid_remove()

    # Mode lifetime ------------------------------------------------------------

    @property
    def busy(self) -> bool:
        return self._job is not None and self._job.critical

    @property
    def working(self) -> bool:
        return self._job is not None

    @property
    def has_unsaved(self) -> bool:
        return self.cut.has_unsaved

    def activate(self, folder: Path | str | None) -> None:
        """Enter the mode, following the stage's folder until another one is chosen."""
        self._active = True
        if self._poll_id is None:
            self._poll_id = self.after(40, self._poll)
        suggested = Path(folder).resolve() if folder else None
        if suggested is not None and suggested != self._suggested and not self.has_unsaved:
            self._suggested = suggested
            self.load_folder(suggested)
        elif self.folder is not None:
            self.reload()

    def suspend(self) -> None:
        """Leave the mode. Unsaved cuts stay, but playback and measuring stop."""
        self._active = False
        self.cut.stop()
        if self._job is not None:
            self._abandon(self._job)
        self._stop_polling()

    def _stop_polling(self) -> None:
        if self._poll_id is not None:
            self.after_cancel(self._poll_id)
            self._poll_id = None

    def close(self) -> None:
        if self._closed:
            return
        self._closed, self._active = True, False
        self._stop_polling()
        if self._job is not None:
            self._abandon(self._job)
        self.cut.close()

    def destroy(self) -> None:
        self.close()
        super().destroy()

    # Background work ----------------------------------------------------------

    def start(self, work: Callable, done: Callable[[object], None], text: str, *, critical: bool = False,
              batch: bool = False, discard: Callable[[object], None] | None = None) -> bool:
        """Run ``work(runner)`` off the Tk thread, then ``done(result)`` on it.

        New work replaces measuring or decoding, but never work that changes files.
        """
        if self.busy:
            self.status_var.set(tr("진행 중인 작업을 완료하거나 취소한 뒤 다시 시도하세요."))
            return False
        if self._job is not None:
            self._abandon(self._job)
        job = None

        def emit(kind: str, payload: object) -> None:
            self._events.put((job, kind, payload))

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
        self.status_var.set(text)
        self._show_progress(None)
        self.update_controls()
        threading.Thread(target=run, name="scene-editor", daemon=True).start()
        return True

    def cancel(self) -> None:
        if self._job is not None:
            self._job.runner.cancel()
            self.cancel_button.configure(state="disabled")

    def _abandon(self, job: Job) -> None:
        job.runner.cancel()
        self._job = None
        self._finish_progress()

    def _poll(self) -> None:
        self._poll_id = None
        try:
            self._drain()
            self.cut.follow_playback()
        finally:
            if self._active and not self._closed:
                self._poll_id = self.after(40, self._poll)

    def _drain(self) -> None:
        while True:
            try:
                job, kind, payload = self._events.get_nowait()
            except queue.Empty:
                return
            if job is not self._job:
                if kind == "done" and job.discard is not None:
                    job.discard(payload)
            elif kind == "progress":
                self._show_progress(payload)
            elif kind == "status":
                self.status_var.set(str(payload))
            elif kind in {"done", "cancelled", "failed"}:
                self._job = None
                self._finish_progress()
                if kind == "done":
                    self.status_var.set("")
                    job.done(payload)
                else:
                    self.status_var.set(tr("작업을 취소했습니다.") if kind == "cancelled" else str(payload).splitlines()[0])
                    if kind == "failed":
                        self.on_error(payload)
                self.update_controls()

    def _show_progress(self, value: float | None) -> None:
        self.progress.grid()
        self.cancel_button.grid()
        if value is None:
            self.cancel_button.configure(state="normal")
            self.progress.configure(mode="indeterminate")
            if not self._pulsing:
                self.progress.start()
            self._pulsing = True
        else:
            self._stop_pulse()
            self.progress.set(max(0.0, min(1.0, float(value) / 100)))

    def _stop_pulse(self) -> None:
        if self._pulsing:
            self.progress.stop()
            self._pulsing = False
        self.progress.configure(mode="determinate")

    def _finish_progress(self) -> None:
        self._stop_pulse()
        self.progress.grid_remove()
        self.cancel_button.grid_remove()

    def update_controls(self) -> None:
        for control in self.folder_buttons:
            control.configure(state="disabled" if self.busy else "normal")
        self.cut.update_controls()
        self.level.update_controls()

    # Show folder --------------------------------------------------------------

    def confirm(self, title: str, text: str) -> bool:
        return not self.show_dialogs or messagebox.askokcancel(title, text, parent=self.winfo_toplevel())

    def confirm_discard(self) -> bool:
        return not self.has_unsaved or self.confirm(tr("저장하지 않은 편집"), tr("저장하지 않은 컷 편집이 있습니다. 버리고 계속할까요?"))

    def _choose_folder(self) -> None:
        folder = filedialog.askdirectory(parent=self.winfo_toplevel(), title=tr("공연 음향 폴더"),
                                         initialdir=str(self.folder) if self.folder else None)
        if folder and self.confirm_discard():
            self.load_folder(Path(folder))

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
        self.folder_var.set(tr("{folder} · {count}개", folder=short_path(folder), count=len(tracks)))
        self._refresh_tables()
        if self.tool == LEVEL:
            self.level.measure()

    def _refresh_tables(self) -> None:
        self.cut.show_tracks()
        self.level.show_tracks()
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
            self.status_var.set(tr("아직 보관한 원본이 없습니다. 원본을 바꾸면 이곳에 자동으로 보관합니다."))
            return
        try:
            os.startfile(found)
        except OSError as exc:
            self.on_error(str(exc))

    def _show_tool(self, value: str) -> None:
        self.tool = CUT if value in {CUT, tr(CUT)} else LEVEL
        self.tool_selector.set(tr(self.tool))
        if self.tool == CUT:
            self.level.grid_remove()
            self.cut.grid()
        else:
            self.cut.stop()
            self.cut.grid_remove()
            self.level.grid()
            self.level.measure()

    # Keyboard -----------------------------------------------------------------

    def on_escape(self) -> None:
        if self.cut.playing:
            self.cut.stop()
        else:
            self.cancel()

    def _key(self, event) -> str | None:
        # Native menus and popup windows have their own top level.
        if not self._active or self.tool != CUT or isinstance(event.widget, (tk.Entry, tk.Text)):
            return None
        return self.cut.key(event)


@dataclass(eq=False)
class Recording:
    path: Path
    signature: tuple[int, int]
    pcm: wave.PcmFile
    peaks: wave.Peaks

    def close(self) -> None:
        self.pcm.close()
        try:
            self.pcm.path.unlink(missing_ok=True)
        except OSError:
            pass  # Removed with the session folder.


class CutEditor(ctk.CTkFrame):
    """Cut one cue on its waveform; nothing touches the file until it is saved."""

    def __init__(self, parent, workspace: EditWorkspace) -> None:
        super().__init__(parent, fg_color="transparent")
        self.workspace = workspace
        self.recording: Recording | None = None
        self.timeline: wave.Timeline = ()
        self._saved: wave.Timeline = ()
        self._exported: wave.Timeline | None = None
        self._undo: list[tuple[wave.Timeline, tuple[int, int]]] = []
        self._redo: list[tuple[wave.Timeline, tuple[int, int]]] = []
        self._cache: Path | None = None
        self._player = MciPlayer()
        self._rendered: tuple[wave.Timeline, Path] | None = None
        self._play_end = 0
        self.columnconfigure(1, weight=1)
        self.rowconfigure(0, weight=1)
        self.table = CueTable(self, on_select=self.open, on_tag=workspace.tag)
        self.table.configure(width=270)
        self.table.grid_propagate(False)
        self.table.grid(row=0, column=0, sticky="ns", padx=(0, 8))
        self._build_editor()

    def _build_editor(self) -> None:
        panel = ctk.CTkFrame(self, fg_color="white", corner_radius=8)
        panel.grid(row=0, column=1, sticky="nsew")
        panel.columnconfigure(0, weight=1)
        panel.rowconfigure(1, weight=1)
        title = ctk.CTkFrame(panel, fg_color="transparent")
        title.grid(row=0, column=0, sticky="ew", padx=12, pady=(8, 2))
        title.columnconfigure(0, weight=1)
        self.title_var = tk.StringVar(self, tr("왼쪽에서 편집할 음원을 선택하세요."))
        label(title, textvariable=self.title_var, size=15, bold=True).grid(row=0, column=0, sticky="ew")
        self.info_var = tk.StringVar(self, "")
        label(title, textvariable=self.info_var, muted=True, size=12).grid(row=0, column=1, padx=8)
        self.view = WaveView(panel, on_select=self._selection_changed)
        self.view.grid(row=1, column=0, sticky="nsew", padx=8)
        self.view.clear(tr("음원을 선택하면 음파가 표시됩니다."))
        self._zoom_buttons = []
        for column, (text, width, command) in enumerate((
                ("－", 30, lambda: self.view.zoom(1 / 1.6)), ("＋", 30, lambda: self.view.zoom(1.6)),
                (tr("구간 확대"), 70, self.view.zoom_to_selection), (tr("전체 보기"), 70, self.view.fit)), start=2):
            control = button(title, text=text, compact=True, width=width, command=command)
            control.grid(row=0, column=column, padx=(4, 0))
            self._zoom_buttons.append(control)

        transport = ctk.CTkFrame(panel, fg_color="transparent")
        transport.grid(row=2, column=0, sticky="ew", padx=12, pady=(4, 2))
        self.play_button = button(transport, text=tr("▶ 재생"), accent=True, compact=True, command=self.toggle)
        self.play_button.pack(side="left")
        self.time_var = tk.StringVar(self, format_position(0))
        label(transport, textvariable=self.time_var, size=14, bold=True, width=84).pack(side="left", padx=10)
        self.start_var, self.end_var = tk.StringVar(self), tk.StringVar(self)
        self._entries = []
        for text, variable in ((tr("선택 시작"), self.start_var), (tr("끝"), self.end_var)):
            label(transport, text=text, muted=True, size=12).pack(side="left", padx=(6, 4))
            entry = ctk.CTkEntry(transport, textvariable=variable, width=84, height=28, font=font(12))
            entry.pack(side="left")
            entry.bind("<Return>", self._typed_selection)
            entry.bind("<FocusOut>", self._typed_selection)
            self._entries.append(entry)
        self.length_var = tk.StringVar(self, "")
        label(transport, textvariable=self.length_var, muted=True, size=12).pack(side="left", padx=8)

        tools = ctk.CTkFrame(panel, fg_color="transparent")
        tools.grid(row=3, column=0, sticky="ew", padx=12, pady=2)
        self._range_buttons = []
        for text, command in ((tr("선택 구간 삭제"), self.delete), (tr("선택 구간만 남기기"), self.trim),
                              (tr("무음으로"), self.silence), (tr("페이드 인"), lambda: self.fade(0, 1)),
                              (tr("페이드 아웃"), lambda: self.fade(1, 0))):
            control = button(tools, text=text, compact=True, command=command)
            control.pack(side="left", padx=(0, 5))
            self._range_buttons.append(control)
        self.redo_button = button(tools, text=tr("다시 실행"), compact=True, command=self.redo)
        self.redo_button.pack(side="right")
        self.undo_button = button(tools, text=tr("실행 취소"), compact=True, command=self.undo)
        self.undo_button.pack(side="right", padx=5)

        saving = ctk.CTkFrame(panel, fg_color="transparent")
        saving.grid(row=4, column=0, sticky="ew", padx=12, pady=(4, 10))
        saving.columnconfigure(0, weight=1)
        hint = label(saving, muted=True, size=12, justify="left", wraplength=420,
                     text=tr("드래그: 구간 선택 · Space: 재생/정지 · Delete: 삭제 · Ctrl+Z / Y: 취소/다시 · Ctrl+휠: 확대"))
        hint.grid(row=0, column=0, sticky="ew")
        saving.bind("<Configure>", lambda event: hint.configure(
            wraplength=max(160, event.width / self._get_widget_scaling() - 330)), add="+")
        self.export_button = button(saving, text=tr("다른 이름으로 저장"), width=140, command=self.export)
        self.export_button.grid(row=0, column=1, padx=(8, 0))
        self.save_button = button(saving, text=tr("원본 교체 저장"), accent=True, width=150, command=self.save)
        self.save_button.grid(row=0, column=2, padx=(8, 0))

    # Opening ------------------------------------------------------------------

    @property
    def has_unsaved(self) -> bool:
        return self.recording is not None and self.timeline not in (self._saved, self._exported)

    @property
    def playing(self) -> bool:
        return self._player.path is not None

    def show_tracks(self) -> None:
        message = tr("음원 파일이 없습니다.") if self.workspace.folder else tr("공연 음향 폴더를 선택하세요.")
        self.table.show(self.workspace.rows(), message)
        if self.recording is not None:
            self.view.category = self.workspace.categories.get(self.recording.path, self.view.category)
            self.view.redraw_soon()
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
        self.title_var.set(path.name)
        destination = self._temporary()

        def work(runner) -> Recording:
            signature, pcm = file_signature(path), None
            try:
                wave.decode(path, destination, runner)
                pcm = wave.PcmFile(destination)
                return Recording(path, signature, pcm, wave.build_peaks(pcm, runner))
            except BaseException:
                if pcm is not None:
                    pcm.close()
                destination.unlink(missing_ok=True)
                raise

        self.workspace.start(work, self._opened, tr("음파를 읽는 중… {name}", name=path.name), discard=Recording.close)

    def _opened(self, recording: Recording) -> None:
        self.recording = recording
        self.timeline = self._saved = (wave.Segment(0, recording.pcm.frames),)
        self.view.show(recording.pcm, recording.peaks, self.timeline, self.workspace.categories.get(recording.path))
        self._selection_changed()
        self._show_info()

    def unload(self, message: str | None = None) -> None:
        self.stop()
        self.view.clear(message or tr("음원을 선택하면 음파가 표시됩니다."))
        if self.recording is not None:
            self.recording.close()
            self.recording = None
        self._forget_render()
        self.timeline = self._saved = ()
        self._exported = None
        self._undo.clear()
        self._redo.clear()
        self.table.select(None)
        self.title_var.set(tr("왼쪽에서 편집할 음원을 선택하세요."))
        self.info_var.set("")
        self._selection_changed()
        self.update_controls()

    def close(self) -> None:
        self._player.close()
        if self.recording is not None:
            self.recording.close()
            self.recording = None
        self._forget_render()
        if self._cache is not None:
            scene_cache.clear(self._cache)

    def _show_info(self) -> None:
        recording = self.recording
        if recording is None:
            return
        self.title_var.set(recording.path.name + (" *" if self.has_unsaved else ""))
        parts = [CATEGORY_LABELS[self.view.category]] if self.view.category else []
        parts += [format_position(wave.length(self.timeline) / recording.pcm.rate),
                  tr("스테레오") if recording.pcm.channels == 2 else tr("모노"), f"{recording.pcm.rate:,} Hz"]
        amplification = self.workspace.amplifications.get(recording.path, 100)
        if amplification != 100:
            parts.append(tr("무대 증폭 {percent}%", percent=f"{amplification:g}"))
        self.info_var.set(" · ".join(parts))

    def update_controls(self) -> None:
        ready = self.recording is not None and not self.workspace.busy
        first, last = self.view.selection

        def allow(controls, condition: bool) -> None:
            for control in controls:
                control.configure(state="normal" if condition else "disabled")

        allow([self.play_button, self.export_button, *self._entries, *self._zoom_buttons], ready)
        allow(self._range_buttons, ready and last > first)
        allow([self.undo_button], ready and bool(self._undo))
        allow([self.redo_button], ready and bool(self._redo))
        allow([self.save_button], ready and self.timeline != self._saved)
        self.play_button.configure(text=tr("■ 정지") if self.playing else tr("▶ 재생"))

    # Selection ----------------------------------------------------------------

    def _selection_changed(self) -> None:
        rate = self.recording.pcm.rate if self.recording is not None else 1
        first, last = self.view.selection
        self.start_var.set(format_position(first / rate))
        self.end_var.set(format_position(last / rate))
        self.length_var.set(tr("길이 {time}", time=format_position((last - first) / rate)) if last > first else "")
        if not self.playing:
            self.time_var.set(format_position(first / rate))
        self.update_controls()

    def _typed_selection(self, _event=None) -> str | None:
        if self.recording is None:
            return None
        rate = self.recording.pcm.rate
        try:
            first, last = (round(parse_position(value.get()) * rate) for value in (self.start_var, self.end_var))
        except AppError as exc:
            self.workspace.status_var.set(str(exc))
            self._selection_changed()
            return "break"
        shown = [round(parse_position(format_position(frame / rate)) * rate) for frame in self.view.selection]
        # Leaving a field unchanged must not round the selection to milliseconds.
        if [first, last] != shown:
            self.view.set_selection(first, last)
        return "break"

    # Editing ------------------------------------------------------------------

    def _apply(self, timeline: wave.Timeline, selection: tuple[int, int]) -> None:
        if not wave.length(timeline):
            self.workspace.status_var.set(tr("음원 전체를 지울 수는 없습니다."))
            return
        self._undo.append((self.timeline, self.view.selection))
        self._redo.clear()
        self._show_timeline(timeline, selection)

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
            self.workspace.status_var.set(tr("음파 위에서 드래그해 구간을 먼저 선택하세요."))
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

    def undo(self) -> None:
        self._travel(self._undo, self._redo)

    def redo(self) -> None:
        self._travel(self._redo, self._undo)

    def _travel(self, source: list, target: list) -> None:
        if source and self.recording is not None and not self.workspace.busy:
            target.append((self.timeline, self.view.selection))
            self._show_timeline(*source.pop())

    def key(self, event) -> str | None:
        if self.recording is None:
            return None
        control = bool(event.state & 0x4)
        # Virtual key codes keep working while the Korean input method is on.
        commands = {90: self.undo, 89: self.redo, 83: self.save, 65: self.select_all} if control else {
            32: self.toggle, 46: self.delete, 36: lambda: self.view.set_selection(0, 0),
            35: lambda: self.view.set_selection(self.view.frames, self.view.frames)}
        command = commands.get(event.keycode)
        if command is None:
            return None
        command()
        return "break"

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
        if self.timeline == (wave.Segment(0, self.recording.pcm.frames),):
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
        try:
            self._player.open(path)
            self._player.seek(first / rate)
            self._player.play(None if last == total else last / rate)
        except AppError as exc:
            self._player.close()
            self.workspace.status_var.set(str(exc).splitlines()[0])
            self.workspace.on_error(str(exc))
        self._play_end = last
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
        self.time_var.set(format_position(position))
        self.view.set_playhead(min(self._play_end, round(position * self.recording.pcm.rate)))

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
            self.workspace.status_var.set(tr("저장 완료 · {name} (원본은 {folder} 폴더에 보관)",
                                             name=change.output.name, folder=BACKUP_FOLDER))

        self.workspace.start(work, done, tr("MP3로 저장하는 중…"), critical=True)

    def export(self) -> None:
        recording, timeline = self.recording, self.timeline
        if recording is None or self.workspace.busy:
            return
        self.stop()
        chosen = filedialog.asksaveasfilename(
            parent=self.winfo_toplevel(), title=tr("다른 이름으로 저장"), initialdir=str(recording.path.parent),
            initialfile=tr("{name}_편집.mp3", name=recording.path.stem), defaultextension=".mp3",
            filetypes=[(tr("MP3 음원"), "*.mp3")])
        if not chosen:
            return
        destination = Path(chosen)
        if destination.suffix.lower() != ".mp3":
            destination = destination.with_name(destination.name + ".mp3")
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
            self.workspace.status_var.set(tr("저장 완료 · {name}", name=path.name))

        self.workspace.start(work, done, tr("MP3로 저장하는 중…"), critical=True)
