"""SCENE App: preparation, sound editing and stage control in one window."""

from __future__ import annotations

from collections.abc import Callable
import json
import os
from pathlib import Path
import queue
import sys
from tempfile import TemporaryDirectory
import threading
import time
import tkinter as tk
from tkinter import filedialog, messagebox
import traceback

import customtkinter as ctk
from ui_translations import tr, get_language, set_language
from ui_theme import (VERSION, BACKGROUND, CATEGORY_COLORS, CATEGORY_LABELS, CheckBox, button, configure_fonts,
                      enable_dpi_awareness, fit_window, font, font_report, label, prepare_ui)

from backend import AppError, Cancelled, ProcessRunner, _validate_url, app_dir, ffmpeg_path
from scene_audio import MciPlayer
from scene_blackscreen import BlackScreenController
from scene_library import BGM, CATEGORIES
from scene_backend import convert_scene_file, download_scene_audio, is_midi_source, render_midi_preview, scene_output_name
from scene_video import convert_scene_video, download_scene_video
from scene_settings import DEFAULTS, load_settings, save_settings, validate_settings
from scene_updates import check_for_update, download_update, launch_installer


PREPARE, EDIT, STAGE = "준비 모드", "편집 모드", "무대 모드"
MODES = (PREPARE, EDIT, STAGE)


class SceneApp(ctk.CTk):
    """Tk stays on the main thread; downloads and encoding use a worker."""

    def __init__(self, *, show_dialogs: bool = True) -> None:
        prepare_ui()
        super().__init__()
        self.title(f"SCENE App v{VERSION}")
        self.configure(fg_color=BACKGROUND)
        self._show_dialogs = show_dialogs
        self._events: queue.Queue[tuple[str, object]] = queue.Queue()
        self._blackscreen = BlackScreenController(
            lambda state, detail: self._events.put(("blackscreen", (state, detail))))
        self._blackscreen_state = "off"
        self._blackscreen_error = ""
        self._runner: ProcessRunner | None = None
        self._worker: threading.Thread | None = None
        self._busy = False
        self._cancel_requested = False
        self._closing = False
        self._progress_running = False
        self._midi_player = MciPlayer()
        self._midi_preview_dir: TemporaryDirectory | None = None
        self.last_output: Path | None = None
        self.last_error: str | None = None
        self.settings = load_settings() if show_dialogs else dict(DEFAULTS)
        self.stage = None
        self.editor = None
        self._settings_dialog = None
        self._update_release = None
        self._update_path = None
        self._update_busy = False
        self._update_cancel = threading.Event()
        self.app_mode = PREPARE

        self.number_var = tk.StringVar(self)
        self.title_var = tk.StringVar(self)
        self.category = BGM
        self.url_var = tk.StringVar(self)
        self.file_var = tk.StringVar(self)
        self.filename_var = tk.StringVar(self)
        self.status_var = tk.StringVar(self, tr("번호와 제목을 입력한 뒤 음원을 가져오세요."))
        self.show_log_var = tk.BooleanVar(self, False)
        self.video_var = tk.BooleanVar(self, False)
        self.update_status_var = tk.StringVar(self, "")
        self.blackscreen_status_var = tk.StringVar(self, tr("OFF · 보조 화면을 그대로 표시합니다."))

        self._configure_styles()
        self._build_interface()
        self._update_preview()
        self.number_var.trace_add("write", self._update_preview)
        self.title_var.trace_add("write", self._update_preview)
        self.file_var.trace_add("write", self._on_file_changed)
        self.bind("<Return>", lambda _event: self._begin())
        self.bind("<Escape>", self._on_escape)
        self.bind("<Control-l>", self._focus_url)
        self.bind("<Control-Tab>", self._switch_mode)
        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self.update_idletasks()
        self._fit_window()
        self._update_controls()
        self._handle_blackscreen_state("off", "")
        self.after(60, self._poll_events)
        self.after(120, self._check_dependencies)
        if show_dialogs and self.settings["check_updates"]:
            self.after(1800, self._check_updates)
        self.number_entry.focus_set()

    def _configure_styles(self) -> None:
        configure_fonts(self)

    def _build_interface(self) -> None:
        self.columnconfigure(0, weight=1)
        self.rowconfigure(1, weight=1)
        header = ctk.CTkFrame(self, fg_color="white", corner_radius=0)
        header.grid(row=0, column=0, sticky="ew")
        header.columnconfigure(0, weight=1)
        self.mode_selector = ctk.CTkSegmentedButton(header, values=[tr(mode) for mode in MODES], font=font(14), command=self._select_app_mode)
        self.mode_selector.set(tr(self.app_mode))
        self.mode_selector.grid(row=0, column=0, sticky="w", padx=14, pady=10)
        status = label(header, textvariable=self.update_status_var, size=12, muted=True)
        # Without a message the row takes no height from the show below.
        self.update_status_var.trace_add("write", lambda *_args: status.grid(
            row=1, column=0, columnspan=3, sticky="w", padx=14, pady=(0, 4)) if self.update_status_var.get() else status.grid_remove())
        self.update_button = button(header, text=tr("업데이트 확인"), command=self._update_action)
        self.update_button.grid(row=0,column=1,padx=4,pady=10)
        button(header, text=tr("앱 설정"), command=self._open_settings).grid(row=0,column=2,padx=(4,14),pady=10)
        self.preparation_frame = ctk.CTkFrame(self, fg_color=BACKGROUND, corner_radius=0)
        self.preparation_frame.grid(row=1, column=0, sticky="nsew")
        self.preparation_frame.columnconfigure(0,weight=1)
        self.preparation_frame.rowconfigure(2,weight=1)
        banner = ctk.CTkFrame(self.preparation_frame, fg_color="#dbeafe", corner_radius=12)
        banner.grid(row=0, column=0, sticky="ew", padx=20, pady=(16, 10))
        banner.columnconfigure(0, weight=1)
        label(banner, text="SCENE App", size=30, bold=True).grid(row=0, column=0, sticky="w", padx=18, pady=(12, 0))
        label(banner, text=f"v{VERSION}", muted=True).grid(row=0, column=1, padx=18, pady=(12, 0))
        label(banner, text=tr("음원·영상 다운로드와 공연 큐 파일 준비"), muted=True).grid(row=1, column=0, columnspan=2, sticky="w", padx=18, pady=(0, 12))

        # CustomTkinter handles form scrolling and high-DPI mouse wheel input.
        outer = ctk.CTkScrollableFrame(self.preparation_frame, width=712, height=660, fg_color=BACKGROUND, corner_radius=0)
        outer.grid(row=2, column=0, sticky="nsew", padx=14, pady=(10, 12))
        outer.columnconfigure(0, weight=1)
        self.canvas = outer._parent_canvas
        outer.bind("<Configure>", self._on_canvas_resize, add="+")

        naming = ctk.CTkFrame(outer, fg_color="transparent")
        naming.grid(row=1, column=0, sticky="ew", pady=(0, 16))
        naming.columnconfigure(2, weight=1)
        label(naming, text=tr("1. 저장할 이름"), size=15, bold=True).grid(row=0, column=0, columnspan=3, sticky="w", pady=(0, 8))
        label(naming, text=tr("딱지"), muted=True).grid(row=1, column=0, sticky="w", pady=(0, 4))
        label(naming, text=tr("음향 번호"), muted=True).grid(row=1, column=1, sticky="w", padx=(12, 0), pady=(0, 4))
        label(naming, text=tr("제목"), muted=True).grid(row=1, column=2, sticky="w", padx=(12, 0), pady=(0, 4))
        self.category_selector = ctk.CTkSegmentedButton(naming, values=[CATEGORY_LABELS[c] for c in CATEGORIES], width=116, height=38,
                                                        font=font(13, "bold"), unselected_color="#66758c", unselected_hover_color="#56657d", fg_color="#66758c",
                                                        text_color="white", text_color_disabled="#dbe4f1",
                                                        command=lambda text: self._select_category(text.lower()))
        self.category_selector.grid(row=2, column=0, sticky="w")
        self.number_entry = ctk.CTkEntry(naming, textvariable=self.number_var, width=110, height=38, font=font(15))
        self.number_entry.grid(row=2, column=1, sticky="ew", padx=(12, 0))
        self.title_entry = ctk.CTkEntry(naming, textvariable=self.title_var, height=38, font=font())
        self.title_entry.grid(row=2, column=2, sticky="ew", padx=(12, 0))
        self.preview_label = label(naming, textvariable=self.filename_var, size=16, bold=True, wraplength=650)
        self.preview_label.grid(row=3, column=0, columnspan=3, sticky="w", pady=(9, 0))
        label(naming, text=tr("예: 번호 13.5 + 제목 오프닝 → bgm13.5_오프닝.mp3"), muted=True).grid(row=4, column=0, columnspan=3, sticky="w", pady=(3, 0))
        self._select_category(self.category)

        label(outer, text=tr("2. 음원 가져오기"), size=15, bold=True).grid(row=2, column=0, sticky="w")
        self.modes = (tr("링크에서 다운로드"), tr("파일을 MP3로 변환"))
        self.notebook = ctk.CTkTabview(outer, height=164, fg_color="white", segmented_button_font=font(),
                                      command=self._on_mode_changed, anchor="w")
        self.notebook.grid(row=3, column=0, sticky="ew")
        link_tab = self.notebook.add(self.modes[0])
        file_tab = self.notebook.add(self.modes[1])
        link_tab.columnconfigure(0, weight=1)
        file_tab.columnconfigure(0, weight=1)
        label(link_tab, text=tr("동영상 / 음원 링크"), muted=True).grid(row=0, column=0, sticky="w", pady=(0, 5))
        self.url_entry = ctk.CTkEntry(link_tab, textvariable=self.url_var, height=38, font=font())
        self.url_entry.grid(row=1, column=0, sticky="ew")
        self.paste_button = button(link_tab, text=tr("붙여넣기"), command=self._paste_url)
        self.paste_button.grid(row=1, column=1, padx=(8, 0))
        self.link_hint = label(link_tab, text=tr("오디오 전용 형식 중 가장 높은 비트레이트를 골라 MP3로 저장합니다."), muted=True, wraplength=620)
        self.link_hint.grid(row=2, column=0, columnspan=2, sticky="w", pady=(8, 4))
        label(file_tab, text=tr("가지고 있는 음원 파일"), muted=True).grid(row=0, column=0, sticky="w", pady=(0, 5))
        self.file_entry = ctk.CTkEntry(file_tab, textvariable=self.file_var, height=38, font=font())
        self.file_entry.grid(row=1, column=0, sticky="ew")
        self.browse_button = button(file_tab, text=tr("파일 선택"), command=self._browse_file)
        self.browse_button.grid(row=1, column=1, padx=(8, 0))
        self.midi_preview_button = button(file_tab, text=tr("FluidR3 미리듣기"), width=152, command=self._toggle_midi_preview)
        self.midi_preview_button.grid(row=1, column=2, padx=(8, 0))
        self.midi_preview_button.grid_remove()
        self.file_hint = label(file_tab, text=tr("MIDI, WAV, FLAC 등 음원과 영상의 오디오를 MP3로 변환합니다."), muted=True, wraplength=620)
        self.file_hint.grid(row=2, column=0, columnspan=3, sticky="w", pady=(8, 4))
        self.video_toggle = CheckBox(naming, text=tr("영상으로 저장 (H.264 + MP3 · 기본 OFF)"), variable=self.video_var, font=font(), command=self._on_video_changed)
        self.video_toggle.grid(row=5,column=0,columnspan=3,sticky="w",pady=(10,0))

        actions = ctk.CTkFrame(outer, fg_color="transparent")
        actions.grid(row=4, column=0, sticky="ew", pady=(16, 0))
        actions.columnconfigure(0, weight=1)
        self.action_button = button(actions, text=tr("다운로드 + MP3 저장"), accent=True, command=self._begin)
        self.action_button.configure(height=42)
        self.action_button.grid(row=0, column=0, sticky="ew")
        self.cancel_button = button(actions, text=tr("취소"), command=self._request_cancel)
        self.cancel_button.grid(row=0, column=1, padx=(8, 0))
        self.progress = ctk.CTkProgressBar(outer, mode="determinate", height=8)
        self.progress.set(0)
        self.progress.grid(row=5, column=0, sticky="ew", pady=(15, 7))
        self.status_label = label(outer, textvariable=self.status_var, wraplength=650)
        self.status_label.grid(row=6, column=0, sticky="w")

        footer = ctk.CTkFrame(outer, fg_color="transparent")
        footer.grid(row=7, column=0, sticky="ew", pady=(14, 0))
        footer.columnconfigure(0, weight=1)
        label(footer, text=tr("저장 위치: 실행 파일 옆 Downloads 폴더"), muted=True).grid(row=0, column=0, sticky="w")
        self.open_button = button(footer, text=tr("저장 폴더 열기"), command=self._open_downloads)
        self.open_button.grid(row=0, column=1)
        CheckBox(footer, text=tr("작업 로그"), variable=self.show_log_var, font=font(), command=self._toggle_log).grid(row=1, column=0, sticky="w", pady=(10, 0))
        button(footer, text=tr("로그 복사"), command=self._copy_log).grid(row=1, column=1, pady=(10, 0))
        self.log_frame = ctk.CTkFrame(outer, fg_color="transparent")
        self.log_frame.grid(row=8, column=0, sticky="ew", pady=(8, 0))
        self.log_frame.columnconfigure(0, weight=1)
        self.log_text = ctk.CTkTextbox(self.log_frame, height=145, wrap="word", state="disabled", fg_color="#eaf0f7", text_color="#33445c", font=font(12))
        self.log_text.grid(row=0, column=0, sticky="ew")
        self.log_frame.grid_remove()

    def _fit_window(self) -> None:
        fit_window(self, width=800, height=880, min_width=600, min_height=540)

    def _show_error(self, text):
        self._append_log(str(text))
        if self._show_dialogs:
            messagebox.showerror("SCENE App", str(text), parent=self)

    def _stage_error(self, text):
        if self.stage is not None:
            self.stage.projector_status.set(str(text))
        self._show_error(text)

    def _notify(self, text: str) -> None:
        """Show a short message in the workspace the operator is looking at."""
        if self.app_mode == EDIT and self.editor is not None:
            self.editor.status_var.set(text)
        elif self.app_mode == PREPARE:
            self.status_var.set(text)

    @property
    def _downloading_update(self) -> bool:
        # The short version check must never keep a show from starting.
        return self._update_busy and self._update_release is not None

    def _open_workspace(self, mode: str):
        """Create a mode's workspace on first use; preparation always exists."""
        if mode == STAGE and self.stage is None:
            from scene_stage import StageWorkspace
            self.stage = StageWorkspace(self, self.settings, on_error=self._stage_error,
                blackscreen_on=self._turn_blackscreen_on, blackscreen_off=self._turn_blackscreen_off)
            self._handle_blackscreen_state(self._blackscreen_state, "")
        elif mode == EDIT and self.editor is None:
            from scene_editor import EditWorkspace
            self.editor = EditWorkspace(self, on_error=self._show_error, show_dialogs=self._show_dialogs)
        return {PREPARE: self.preparation_frame, EDIT: self.editor, STAGE: self.stage}[mode]

    def _select_app_mode(self, value):
        value = next(mode for mode in MODES if value in {mode, tr(mode)})
        if value == self.app_mode:
            return
        if self._busy or self._downloading_update or (self.editor is not None and self.editor.busy):
            self.mode_selector.set(tr(self.app_mode))
            self._notify(tr("진행 중인 작업을 완료하거나 취소한 뒤 전환하세요."))
            return
        try:
            current, workspace = self._open_workspace(self.app_mode), self._open_workspace(value)
        except Exception as exc:
            self.mode_selector.set(tr(self.app_mode))
            self._show_error(str(exc))
            return
        if self.app_mode == PREPARE:
            self._stop_midi_preview(tr("MIDI 미리듣기를 중지했습니다."))
        elif self.app_mode == EDIT:
            self.editor.suspend()
        else:
            # Mode changes deliberately stop sound and projector output.
            self.stage.leave()
            self._turn_blackscreen_off()
        current.grid_remove()
        self.app_mode = value
        self.mode_selector.set(tr(value))
        workspace.grid(row=1, column=0, sticky="nsew")
        if value == PREPARE:
            self.state("normal")
            self._fit_window()
        else:
            self.minsize(1000, 620)
            self.state("zoomed")
        if value == STAGE:
            self.stage.enter()
        elif value == EDIT:
            folder = self.stage.audio.folder if self.stage is not None else None
            self.editor.activate(folder or self.settings["audio_folder"])

    def _on_escape(self, _event: tk.Event | None = None) -> None:
        if self.app_mode == EDIT:
            self.editor.on_escape()
        elif self.app_mode == PREPARE:
            self._request_cancel()

    def _open_settings(self):
        if self._settings_dialog is not None and self._settings_dialog.winfo_exists():
            self._settings_dialog.lift()
            return
        from scene_stage import SettingsDialog
        def save(values):
            self.settings = save_settings(values) if self._show_dialogs else validate_settings(values)
            if self.stage is not None:
                self.stage.update_settings(self.settings)
        self._settings_dialog = SettingsDialog(self, self.settings, save)

    def _check_updates(self):
        if self._update_busy or self._closing or self.app_mode != PREPARE:
            return
        self._update_busy = True
        self.update_status_var.set(tr("새 버전 확인 중…"))
        def worker():
            try:
                self._events.put(("update_checked", check_for_update(VERSION)))
            except Exception as exc:
                self._events.put(("update_failed", str(exc)))
        threading.Thread(target=worker,daemon=True,name="scene-update-check").start()

    def _update_action(self):
        if self._update_busy:
            if self._update_release:
                self._update_cancel.set()
            return
        if self.app_mode != PREPARE or self._busy:
            self.update_status_var.set(tr("업데이트 설치는 준비 모드에서 작업을 마친 뒤 진행하세요."))
            return
        if self._update_path is not None:
            if not self._confirm_discarding_edits():
                return
            try:
                # Stop transports before invoking Inno's CloseApplications.
                self._destroy_workspaces()
                self._blackscreen.close()
                launch_installer(self._update_path)
                self.destroy()
            except Exception as exc:
                self.update_status_var.set(str(exc))
            return
        if self._update_release is None:
            self._check_updates()
            return
        release = self._update_release
        self._update_busy = True
        self._update_cancel.clear()
        self.update_button.configure(text=tr("다운로드 취소"))
        def worker():
            try:
                result = download_update(release,cancel=self._update_cancel,
                    progress=lambda done,total:self._events.put(("update_progress",(done,total))))
                self._events.put(("update_downloaded",result))
            except Exception as exc:
                self._events.put(("update_failed",str(exc)))
        threading.Thread(target=worker,daemon=True,name="scene-update-download").start()

    def _handle_update_event(self,event,payload):
        if event=="update_progress":
            done,total=payload
            self.update_status_var.set(tr("업데이트 다운로드 · {progress}", progress=f"{done / total:.0%}" if total else f"{done // 1024} KB"))
            return
        self._update_busy=False
        if event=="update_checked":
            self._update_release=payload
            self.update_status_var.set(tr("v{version} 업데이트를 사용할 수 있습니다.", version=payload.version) if payload
                                       else tr("v{version} · 최신 버전입니다.", version=VERSION))
            self.update_button.configure(text=tr("업데이트 다운로드") if payload else tr("업데이트 확인"))
        elif event=="update_downloaded":
            self._update_path=Path(payload)
            self.update_status_var.set(tr("설치 파일 다운로드 완료 · 버튼을 누르면 앱을 종료하고 설치합니다."))
            self.update_button.configure(text=tr("앱 종료 후 설치"))
        else:
            self.update_status_var.set(tr("업데이트 확인 / 다운로드 실패 · {error}", error=payload))
            self.update_button.configure(text=tr("업데이트 다운로드") if self._update_release else tr("업데이트 확인"))

    def _on_canvas_resize(self, event: tk.Event) -> None:
        available = max(220, event.width - 65)
        for text in (self.preview_label, self.status_label, self.link_hint, self.file_hint):
            text.configure(wraplength=available)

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
        messages = {
            "starting": tr("블랙스크린을 켜고 있습니다…"),
            "on": tr("ON · {display} 화면을 검정으로 표시합니다.", display=detail),
            "waiting": tr("ON · 보조 화면 연결을 기다리고 있습니다."),
            "stopping": tr("블랙스크린을 끄고 있습니다…"),
            "off": self._blackscreen_error or tr("OFF · 보조 화면을 그대로 표시합니다."),
        }
        if state == "error":
            errors = {
                "no_secondary_monitor": tr("보조 모니터가 없습니다. 연결 후 Windows 화면을 '확장'으로 설정하세요."),
                "already_running": tr("다른 블랙스크린이 실행 중입니다. 해당 프로그램에서 OFF한 뒤 다시 켜세요."),
            }
            self._blackscreen_error = errors.get(detail, tr("블랙스크린 오류: {error}", error=detail))
            messages[state] = self._blackscreen_error
            self._append_log(self._blackscreen_error)
        self.blackscreen_status_var.set(messages[state])
        if self.stage is not None:
            self.stage.blackscreen_on_button.configure(state="normal" if state in {"off", "error"} and not self._closing else "disabled")
            self.stage.blackscreen_off_button.configure(state="normal" if state in {"starting", "on", "waiting"} and not self._closing else "disabled")
            self.stage.blackscreen_status_var.set(self.blackscreen_status_var.get())

    def destroy(self) -> None:
        self._update_cancel.set()
        if self._midi_preview_dir is not None and self._runner is not None:
            self._runner.cancel()
        self._stop_midi_preview()
        self._destroy_workspaces()
        self._blackscreen.close()
        super().destroy()

    def _destroy_workspaces(self) -> None:
        for name in ("stage", "editor"):
            workspace = getattr(self, name)
            if workspace is not None:
                setattr(self, name, None)
                workspace.destroy()

    def _select_category(self, category: str) -> None:
        self.category = category
        self.category_selector.set(CATEGORY_LABELS[category])
        color = CATEGORY_COLORS[category]
        self.category_selector.configure(selected_color=color, selected_hover_color=color)
        self.preview_label.configure(text_color=color)
        self._update_preview()

    def _update_preview(self, *_args: object) -> None:
        try:
            name = scene_output_name(self.number_var.get(), self.title_var.get(), self.category)
            self.filename_var.set(str(Path(name).with_suffix(".mp4")) if self.video_var.get() else name)
        except AppError:
            self.filename_var.set(tr("{category}번호_제목.mp3 · 번호와 제목을 입력하세요", category=self.category))

    def _on_mode_changed(self, _event: tk.Event | None = None) -> None:
        if self.notebook.get() == self.modes[0]:
            self._stop_midi_preview(tr("MIDI 미리듣기를 중지했습니다."))
        self._on_video_changed()

    def _midi_selected(self) -> bool:
        return self.notebook.get() == self.modes[1] and is_midi_source(self.file_var.get().strip())

    def _on_file_changed(self, *_args: object) -> None:
        self._stop_midi_preview(tr("MIDI 미리듣기를 중지했습니다."))
        self._on_video_changed()

    def _on_video_changed(self):
        midi = self._midi_selected()
        if midi and self.video_var.get():
            self.video_toggle.deselect()
        self._update_preview()
        video = self.video_var.get()
        if self.notebook.get() == self.modes[0]:
            action = "다운로드 + MP4 저장" if video else "다운로드 + MP3 저장"
        else:
            action = "MP4로 변환 + 저장" if video else "MP3로 변환 + 저장"
        self.action_button.configure(text=tr(action))
        self.link_hint.configure(text=tr("최고 해상도 영상을 H.264 + MP3 오디오의 MP4로 저장합니다." if video else "오디오 전용 형식 중 가장 높은 비트레이트를 골라 MP3로 저장합니다."))
        if midi:
            hint = "내장 FluidR3 음색으로 미리듣고 MP3로 저장할 수 있습니다."
            self.midi_preview_button.grid()
        else:
            hint = "영상 원본을 보존하고 프로젝터용 MP4로 변환합니다." if video else "MIDI, WAV, FLAC 등 음원과 영상의 오디오를 MP3로 변환합니다."
            self.midi_preview_button.grid_remove()
        self.file_hint.configure(text=tr(hint))
        self._update_controls()

    def _switch_mode(self, _event: tk.Event | None = None) -> str:
        if not self._busy and self.app_mode == PREPARE:
            self.notebook.set(self.modes[1] if self.notebook.get() == self.modes[0] else self.modes[0])
            self._on_mode_changed()
        return "break"

    def _check_dependencies(self) -> None:
        if not ffmpeg_path().is_file() and not self._busy:
            text = tr("앱 폴더에 필요한 파일이 없습니다: ") + "vendor/ffmpeg/ffmpeg.exe"
            self.status_var.set(text)
            self._append_log(text)

    def _focus_url(self, _event: tk.Event | None = None) -> str:
        if not self._busy and self.app_mode == PREPARE:
            self.notebook.set(self.modes[0])
            self._on_mode_changed()
            self.url_entry.focus_set()
            self.url_entry.selection_range(0, "end")
        return "break"

    def _paste_url(self) -> None:
        if self._busy:
            return
        try:
            self.url_var.set(self.clipboard_get().strip())
            self.url_entry.icursor("end")
        except tk.TclError:
            self.status_var.set(tr("클립보드에 복사된 링크가 없습니다."))

    def _browse_file(self) -> None:
        if self._busy:
            return
        selected = filedialog.askopenfilename(parent=self, title=tr("변환할 파일 선택"), filetypes=[
            (tr("음원 / 영상 / MIDI 파일"), "*.wav *.m4a *.aac *.flac *.ogg *.opus *.wma *.aiff *.aif *.mp3 *.mp4 *.mkv *.webm *.mov *.mid *.midi"),
            (tr("MIDI 파일"), "*.mid *.midi"),
            (tr("모든 파일"), "*.*"),
        ])
        if selected:
            self.file_var.set(selected)
            if not self.title_var.get().strip():
                self.title_var.set(Path(selected).stem)

    def _begin(self) -> None:
        if self._busy or self._closing or self.app_mode != PREPARE:
            return
        number, title, category = self.number_var.get().strip(), self.title_var.get().strip(), self.category
        try:
            output_name = scene_output_name(number, title, category)
            mode = self.modes.index(self.notebook.get())
            if mode == 0:
                url = _validate_url(self.url_var.get())
                if self.video_var.get():
                    settings = dict(self.settings)
                    operation = lambda runner: download_scene_video(url, number, title, runner, settings, category=category)
                else:
                    operation = lambda runner: download_scene_audio(url, number, title, runner, category=category)
            else:
                source = Path(self.file_var.get().strip()).expanduser()
                if not self.file_var.get().strip() or not source.is_file():
                    raise AppError(tr("MP3로 변환할 음원 파일을 선택해 주세요."))
                if is_midi_source(source):
                    if self.video_var.get():
                        self._on_video_changed()
                else:
                    source = source.resolve()
                if self.video_var.get():
                    settings = dict(self.settings)
                    operation = lambda runner: convert_scene_video(source, number, title, runner, settings, category=category)
                else:
                    operation = lambda runner: convert_scene_file(source, number, title, runner, category=category)
            if not ffmpeg_path().is_file():
                raise AppError(tr("{name} 파일을 찾을 수 없습니다.\n배포본의 폴더 구성을 그대로 유지해 주세요:\n{directory}",
                                  name="ffmpeg.exe", directory=ffmpeg_path().parent))
        except (AppError, OSError) as error:
            self.last_error = str(error)
            self.status_var.set(str(error))
            return
        self._stop_midi_preview()
        self.status_var.set(tr("최고 비트레이트 오디오를 찾고 있습니다…") if mode == 0 else tr("MP3 변환을 준비하고 있습니다…"))
        self._append_log(tr("\n── 링크 다운로드 + MP3 ──") if mode == 0 else tr("\n── 파일 MP3 변환 ──"))
        if self.video_var.get():
            output_name = Path(output_name).with_suffix(".mp4").name
            self.status_var.set(tr("프로젝터용 영상 다운로드 / 변환을 준비하고 있습니다…"))
            self._append_log(tr("영상 모드 · H.264 + libmp3lame VBR 2"))
        self._append_log(tr("저장할 이름: ") + output_name)
        self._start_job(operation)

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
            source = Path(self.file_var.get().strip()).expanduser()
            if not source.is_file():
                raise AppError(tr("미리 들을 MIDI 파일을 선택해 주세요."))
            self._midi_preview_dir = TemporaryDirectory(prefix="scene-midi-", ignore_cleanup_errors=True)
        except (AppError, OSError) as error:
            self.last_error = str(error)
            self.status_var.set(str(error))
            return
        destination = Path(self._midi_preview_dir.name) / "preview.wav"
        self.status_var.set(tr("FluidR3 미리듣기를 준비하고 있습니다…"))
        self._append_log(tr("\n── FluidR3 MIDI 미리듣기 ──"))
        self._start_job(lambda runner: render_midi_preview(source, destination, runner), finished_event="midi_preview_ready")

    def _stop_midi_preview(self, status: str | None = None) -> None:
        playing = self._midi_player.path is not None
        self._midi_player.close()
        if self._midi_preview_dir is not None:
            self._midi_preview_dir.cleanup()
            self._midi_preview_dir = None
        if playing and status is not None:
            self.status_var.set(status)
            self._update_controls()

    def _play_midi_preview(self, path: Path) -> None:
        if self._cancel_requested or self._closing:
            self._stop_midi_preview()
            self._finish_job()
            self.status_var.set(tr("작업을 취소했습니다."))
            return
        try:
            self._midi_player.open(path)
            self._midi_player.play()
        except (AppError, OSError) as error:
            self._job_failed("failed", str(error))
            return
        self._finish_job()
        self.status_var.set(tr("FluidR3 음색으로 MIDI를 재생 중입니다."))

    def _start_job(self, operation: Callable[[ProcessRunner], Path], *, finished_event: str = "completed") -> None:
        self._busy = True
        self._cancel_requested = False
        self.last_error = None
        self.last_output = None
        self._runner = ProcessRunner(lambda event, payload: self._events.put((event, payload)))
        runner = self._runner
        self._set_progress(None)
        self._update_controls()

        def work() -> None:
            try:
                self._events.put((finished_event, operation(runner)))
            except Cancelled as error:
                self._events.put(("cancelled", str(error)))
            except AppError as error:
                self._events.put(("failed", str(error)))
            except Exception as error:
                self._events.put(("log", traceback.format_exc()))
                self._events.put(("failed", tr("예기치 않은 오류가 발생했습니다.\n{error}", error=error)))

        self._worker = threading.Thread(target=work, name="scene-audio", daemon=True)
        self._worker.start()

    def _update_controls(self) -> None:
        for widget in (self.number_entry, self.title_entry, self.url_entry, self.file_entry, self.paste_button, self.browse_button, self.action_button, self.category_selector):
            widget.configure(state="disabled" if self._busy else "normal")
        # CTkTabview retains the active page while its mode selector is disabled.
        self.notebook.configure(state="disabled" if self._busy else "normal")
        self.cancel_button.configure(state="normal" if self._busy and not self._cancel_requested else "disabled")
        self.video_toggle.configure(state="disabled" if self._busy or self._midi_selected() else "normal")
        text = "FluidR3 미리듣기"
        available = not self._busy
        if self._midi_player.path is not None:
            text = "미리듣기 정지"
        elif self._midi_preview_dir is not None:
            text = "미리듣기 취소"
            available = not self._cancel_requested
        self.midi_preview_button.configure(text=tr(text), state="normal" if available else "disabled")

    def _request_cancel(self) -> None:
        if self._midi_player.path is not None:
            self._stop_midi_preview(tr("MIDI 미리듣기를 중지했습니다."))
            return
        if not self._busy or self._runner is None or self._cancel_requested:
            return
        self._cancel_requested = True
        self.status_var.set(tr("작업을 취소하고 있습니다…"))
        self._update_controls()
        self._runner.cancel()

    def _poll_events(self) -> None:
        try:
            self._handle_events()
            self._watch_midi_preview()
        finally:
            # One failing handler is reported by Tk; it must not freeze the app's queue.
            if self._closing and self._idle():
                self.destroy()
            else:
                self.after(60, self._poll_events)

    def _idle(self) -> bool:
        return (not self._busy and (self._worker is None or not self._worker.is_alive())
                and (self.editor is None or not self.editor.busy))

    def _handle_events(self) -> None:
        for _ in range(400):
            try:
                event, payload = self._events.get_nowait()
            except queue.Empty:
                return
            if event == "blackscreen":
                self._handle_blackscreen_state(*payload)
            elif event.startswith("update_"):
                self._handle_update_event(event, payload)
            elif event == "log":
                self._append_log(str(payload))
            elif event == "status" and not self._cancel_requested:
                self.status_var.set(str(payload))
            elif event == "progress":
                self._set_progress(payload)
            elif event == "midi_preview_ready":
                self._play_midi_preview(Path(payload))
            elif event == "completed":
                self.last_output = Path(payload)
                self._finish_job()
                self.status_var.set(tr("저장 완료 · {name}", name=self.last_output.name))
                self._append_log(tr("저장 완료: {path}", path=self.last_output))
                self._set_progress(100)
            elif event in {"cancelled", "failed"}:
                self._job_failed(event, str(payload))

    def _watch_midi_preview(self) -> None:
        if self._midi_player.path is not None:
            try:
                if self._midi_player.mode() == "stopped":
                    self._stop_midi_preview(tr("MIDI 미리듣기를 마쳤습니다."))
            except (AppError, OSError) as error:
                self._job_failed("failed", str(error))

    def _job_failed(self, event: str, message: str) -> None:
        self.last_error = message
        self._stop_midi_preview()
        self._finish_job()
        self.status_var.set(tr("작업을 취소했습니다.") if event == "cancelled" else tr("작업에 실패했습니다. 로그를 확인해 주세요."))
        self._append_log(message)
        self.show_log_var.set(True)
        self._toggle_log()
        if event == "failed" and self._show_dialogs and not self._closing:
            messagebox.showerror(tr("SCENE · 작업 오류"), message, parent=self)

    def _finish_job(self) -> None:
        self._busy = False
        self._cancel_requested = False
        self._runner = None
        self._set_progress(0)
        self._update_controls()

    def _set_progress(self, value: object) -> None:
        if value is None:
            if not self._progress_running:
                self.progress.configure(mode="indeterminate")
                self.progress.start()
                self._progress_running = True
        else:
            if self._progress_running:
                self.progress.stop()
                self._progress_running = False
            self.progress.configure(mode="determinate")
            self.progress.set(max(0, min(100, float(value))) / 100)

    def _append_log(self, value: str) -> None:
        self.log_text.configure(state="normal")
        self.log_text.insert("end", value.rstrip() + "\n")
        lines = int(self.log_text.index("end-1c").split(".")[0])
        if lines > 1400:
            self.log_text.delete("1.0", f"{lines-1100}.0")
        self.log_text.see("end")
        self.log_text.configure(state="disabled")

    def _toggle_log(self) -> None:
        if self.show_log_var.get():
            self.log_frame.grid()
        else:
            self.log_frame.grid_remove()

    def _copy_log(self) -> None:
        self.clipboard_clear()
        self.clipboard_append(self.log_text.get("1.0", "end-1c"))
        if not self._busy:
            self.status_var.set(tr("작업 로그를 복사했습니다."))

    def _open_downloads(self) -> None:
        try:
            downloads = app_dir() / "Downloads"
            downloads.mkdir(exist_ok=True)
            os.startfile(downloads)
        except OSError as error:
            if self._show_dialogs:
                messagebox.showerror(tr("폴더 열기 오류"), str(error), parent=self)

    def _confirm_discarding_edits(self) -> bool:
        if self.editor is None or not self.editor.has_unsaved or not self._show_dialogs:
            return True
        return messagebox.askyesno(tr("저장하지 않은 편집"), tr("저장하지 않은 컷 편집이 있습니다. 버리고 계속할까요?"),
                                   icon="warning", parent=self)

    def _on_close(self) -> None:
        if self._closing:
            return
        editing = self.editor is not None and self.editor.busy
        if self._busy or editing:
            if self._show_dialogs and not messagebox.askyesno(tr("작업 종료"), tr("진행 중인 작업을 취소하고 창을 닫을까요?"), parent=self):
                return
            if not self._confirm_discarding_edits():
                return
            self._closing = True
            self._blackscreen.stop()
            self._request_cancel()
            if editing:
                # Closing waits for a batch to clean up or finish swapping files.
                self.editor.cancel()
        elif self._confirm_discarding_edits():
            self.destroy()


def _packaging_self_test(report_path: Path, *, operation: tuple[str, str, str, str] | None = None) -> None:
    """Opt-in release verification exercises this full UI and its event queue."""
    from backend import _js_runtime_args

    report: dict[str, object] = {"ok": False, "variant": "SCENE App", "frozen": bool(getattr(sys, "frozen", False)), "python": sys.version.split()[0], "app_dir": str(app_dir())}
    app: SceneApp | None = None
    try:
        app = SceneApp(show_dialogs=False)
        app.withdraw()
        app.update_idletasks()
        report["tk"] = app.tk.call("info", "patchlevel")
        report["ui"] = type(app).__name__
        report["customtkinter"] = ctk.__version__
        report["version"] = VERSION
        from scene_stage import StageWorkspace
        from scene_script import ScriptViewerFrame
        import pymupdf
        report["stage_available"] = StageWorkspace is not None
        report["script_available"] = ScriptViewerFrame is not None
        from scene_editor import EditWorkspace
        report["editor_available"] = EditWorkspace is not None
        report["pdf_available"] = bool(pymupdf.VersionBind)
        from scene_web import create_browser, webview2_runtime_version
        report["web_engine"] = "tkwebview"
        report["webview2_runtime"] = bool(webview2_runtime_version())
        web_probe = create_browser(app)
        try:
            results = queue.Queue()
            web_probe.bindjs("sceneProbe", lambda value: results.put(value))
            web_probe.set_html('<p id="check">before</p><script>'
                               'document.getElementById("check").textContent="JS works";'
                               'window.sceneProbe(document.getElementById("check").textContent === "JS works"'
                               ' && 6 * 7 === 42 && !!window.chrome.webview);</script>')
            deadline = time.monotonic() + 15
            while results.empty() and time.monotonic() < deadline:
                app.update()
                time.sleep(.01)
            report["web_javascript"] = not results.empty() and results.get_nowait() is True
            if not report["web_javascript"]:
                raise RuntimeError("Bundled tkwebview WebView2 DOM JavaScript failed.")
        finally:
            web_probe.destroy()
        report["blackscreen_available"] = isinstance(app._blackscreen, BlackScreenController)
        report["language"] = get_language()
        report["ui_text"] = {"status": app.status_var.get(), "action": app.action_button.cget("text"), "modes": app.modes}
        report["fonts"] = font_report(app)
        runner = ProcessRunner(lambda _event, _payload: None)
        if operation is None:
            runtime_spec = _js_runtime_args()[-1]
            runtime_name, runtime_path = runtime_spec.split(":", 1)
            if runtime_name != "deno":
                raise RuntimeError("The bundle must use its own Deno runtime.")
            report["runtime"] = runtime_path
            report["javascript"] = runner.run([runtime_path, "eval", "console.log(6 * 7)"])
            if report["javascript"] != ["42"]:
                raise RuntimeError("Bundled JavaScript evaluation failed.")
            import yt_dlp
            report["yt_dlp"] = yt_dlp.version.__version__
            import yt_dlp_ejs
            report["ejs_scripts"] = len(list(Path(yt_dlp_ejs.__file__).parent.rglob("*.js")))
            if report["ejs_scripts"] < 2:
                raise RuntimeError("The embedded EJS challenge scripts are missing.")
            with yt_dlp.YoutubeDL({"quiet": True, "skip_download": True}) as ydl:
                report["python_api"] = type(ydl).__name__
            report["ffmpeg"] = runner.run([str(ffmpeg_path()), "-hide_banner", "-version"])[0]
        else:
            kind, source, number, title = operation
            app.number_var.set(number)
            app.title_var.set(title)
            if kind == "convert":
                app.notebook.set(app.modes[1])
                app.file_var.set(source)
            else:
                app.notebook.set(app.modes[0])
                app.url_var.set(source)
            app._begin()
            deadline = time.monotonic() + 90
            while app._busy and time.monotonic() < deadline:
                app.update()
                time.sleep(0.01)
            if app._busy:
                app._request_cancel()
                raise RuntimeError("Packaged workflow timed out.")
            if app.last_error or app.last_output is None:
                raise RuntimeError(app.last_error or "The GUI did not produce output.")
            report["output"] = str(app.last_output)
            report["bytes"] = app.last_output.stat().st_size
            report["log"] = app.log_text.get("1.0", "end-1c")
            if not report["bytes"] or app.last_output.suffix.lower() != ".mp3":
                raise RuntimeError("The GUI did not produce a nonempty MP3.")
        report["ok"] = True
    except Exception:
        report["error"] = traceback.format_exc()
    finally:
        if app is not None:
            if app._busy and app._runner is not None:
                app._runner.cancel()
                if app._worker is not None:
                    app._worker.join(timeout=10)
            for timer in app.tk.call("after", "info"):
                app.tk.call("after", "cancel", timer)
            app.destroy()
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    if not report["ok"]:
        raise SystemExit(1)


def main() -> None:
    if len(sys.argv) == 4 and sys.argv[1] == "--self-test-language" and sys.argv[2] in {"ko", "en"}:
        set_language(sys.argv[2])
        _packaging_self_test(Path(sys.argv[3]))
        return
    if (len(sys.argv) > 3 and sys.argv[1] == "--self-test-language"
            and sys.argv[2] in {"ko", "en"} and sys.argv[3].startswith("--self-test")):
        set_language(sys.argv[2])
        del sys.argv[1:3]
    enable_dpi_awareness()
    if len(sys.argv) == 3 and sys.argv[1] == "--self-test":
        _packaging_self_test(Path(sys.argv[2]))
        return
    if len(sys.argv) == 6 and sys.argv[1] in {"--self-test-convert", "--self-test-download"}:
        kind = "convert" if sys.argv[1] == "--self-test-convert" else "download"
        _packaging_self_test(Path(sys.argv[5]), operation=(kind, sys.argv[2], sys.argv[3], sys.argv[4]))
        return
    app = SceneApp()
    app.mainloop()


if __name__ == "__main__":
    main()
