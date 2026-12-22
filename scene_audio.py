"""Stage cue list, Windows audio transport, and cancellable Tk volume fades.

The transport changes this application's stream volume, never the system mixer.
All transport and Tk callbacks stay on the Tk thread. No playback subprocess is
required on Windows; a failed codec reports a useful error instead of skipping a cue.
"""

from __future__ import annotations

from dataclasses import asdict
from decimal import Decimal
import ctypes
import hashlib
from pathlib import Path
import queue
import re
import subprocess
import sys
import tempfile
import threading
import time
import tkinter as tk
from tkinter import filedialog, messagebox
from typing import Callable
import uuid

import customtkinter as ctk

from backend import AppError, ffmpeg_path
import scene_cache
from i18n import tr
from scene_library import (AUDIO_EXTENSIONS, BGM, SFX, VIDEO_EXTENSIONS, TrackSettings, bounded_number, category_of,
                           cue_number, cue_sort_key, list_media, read_directory_settings, set_category,
                           write_track_entry)
from scene_order import CueOrderList, OrderEntry
from scene_settings import LABELS
from ui_theme import (ACCENT, BACKGROUND, CATEGORY_TINTS, CategoryBadge, ask_category, button, font, label,
                      short_path)


__all__ = ["AudioPreparation", "AudioTransport", "MciPlayer", "StageAudioFrame", "TrackSettings",
           "cue_number", "cue_sort_key", "format_time", "list_media"]


class MciPlayer:
    """Small Unicode MCI digital-video transport (including MP3 and WAV audio)."""

    def __init__(self) -> None:
        self.alias = "scene_" + uuid.uuid4().hex
        self.path: Path | None = None
        # The file MCI really holds open: a source, or its prepared PCM copy.
        self.opened_path: Path | None = None
        self.duration = 0.0
        self._winmm = None
        self.prepared_paths: dict[Path, Path] = {}

    def _send(self, command: str) -> str:
        if sys.platform != "win32":
            raise AppError(tr("무대 음원 재생은 Windows에서 지원됩니다."))
        if self._winmm is None:
            self._winmm = ctypes.WinDLL("winmm")
            self._winmm.mciSendStringW.argtypes = [ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.c_uint, ctypes.c_void_p]
            self._winmm.mciSendStringW.restype = ctypes.c_uint
            self._winmm.mciGetErrorStringW.argtypes = [ctypes.c_uint, ctypes.c_wchar_p, ctypes.c_uint]
            self._winmm.mciGetErrorStringW.restype = ctypes.c_int
        buffer = ctypes.create_unicode_buffer(1024)
        code = self._winmm.mciSendStringW(command, buffer, len(buffer), None)
        if code:
            error = ctypes.create_unicode_buffer(1024)
            self._winmm.mciGetErrorStringW(code, error, len(error))
            raise AppError(tr("음원 재생 오류: {error}\nMP3/WAV로 변환 후 다시 시도하세요.", error=error.value or code))
        return buffer.value

    def open(self, path: Path) -> None:
        path = Path(path).resolve()
        if not path.is_file():
            raise AppError(tr("음원 파일을 찾을 수 없습니다.\n{path}", path=path))
        self.close()
        playback_path = self.prepared_paths.get(path, path)
        self._send(f'open "{playback_path}" type mpegvideo alias {self.alias}')
        self.path, self.opened_path = path, playback_path
        try:
            self._send(f"set {self.alias} time format milliseconds")
            self.duration = int(self._send(f"status {self.alias} length")) / 1000
        except Exception:
            self.close()
            raise

    def outdated(self) -> bool:
        """Whether a newer prepared copy exists: the file or its amplification changed."""
        return self.path is not None and self.prepared_paths.get(self.path, self.path) != self.opened_path

    def play(self, until: float | None = None) -> None:
        if self.path:
            self._send(f"play {self.alias}" + ("" if until is None else f" to {int(until * 1000)}"))

    def pause(self) -> None:
        if self.path:
            self._send(f"pause {self.alias}")

    def stop(self) -> None:
        if self.path:
            self._send(f"stop {self.alias}")
            self._send(f"seek {self.alias} to start")

    def seek(self, seconds: float, playing: bool = False) -> None:
        if self.path:
            point = int(max(0, min(self.duration, seconds)) * 1000)
            self._send(f"seek {self.alias} to {point}")
            if playing:
                self.play()

    def set_volume(self, percent: float) -> None:
        if self.path:
            self._send(f"setaudio {self.alias} volume to {round(max(0, min(100, percent)) * 10)}")

    def position(self) -> float:
        return int(self._send(f"status {self.alias} position")) / 1000 if self.path else 0

    def mode(self) -> str:
        return self._send(f"status {self.alias} mode") if self.path else "stopped"

    def close(self) -> None:
        if self.path:
            try:
                self._send(f"close {self.alias}")
            except AppError:
                # Device removal must not prevent application shutdown.
                pass
            finally:
                self.path = self.opened_path = None
                self.duration = 0


class AudioPreparation:
    """Prepare PCM in a worker, since Windows MCI misreports VBR MP3 timelines.

    A per-session cache avoids modifying sources or accumulating a permanent copy
    of an entire show. Messages are consumed by Tk; the worker never calls Tk.
    """

    def __init__(self) -> None:
        self.events: queue.Queue[tuple[Path, float, Path | None, str]] = queue.Queue()
        self._jobs: queue.PriorityQueue = queue.PriorityQueue()
        self._counter = 0
        self._closed = threading.Event()
        self._lock = threading.Lock()
        self._paths: dict[tuple[Path, float], Path] = {}
        self._signatures: dict[tuple[Path, float], tuple[int, int]] = {}
        self._queued: set[tuple[Path, float]] = set()
        self._running: tuple[Path, float] | None = None
        self._process: subprocess.Popen | None = None
        self._directory = scene_cache.new_directory()
        self._worker = threading.Thread(target=self._run, name="scene-audio-cache", daemon=True)
        self._worker.start()

    def cached(self, path: Path, amplification: float = 100) -> Path | None:
        path = path.resolve()
        # Unmodified PCM WAV already has an accurate native timeline and needs no copy.
        if path.suffix.lower() == ".wav" and amplification == 100:
            return path
        key = (path, amplification)
        with self._lock:
            cached = self._paths.get(key)
            signature = self._signatures.get(key)
        try:
            source = path.stat()
            unchanged = signature == (source.st_mtime_ns, source.st_size)
        except OSError:
            unchanged = False
        return cached if cached and cached.is_file() and unchanged else None

    def request(self, path: Path, *, urgent: bool = False, amplification: float = 100) -> None:
        path = path.resolve()
        cached = self.cached(path, amplification)
        if cached:
            self.events.put((path, amplification, cached, ""))
            return
        key = (path, amplification)
        with self._lock:
            if self._closed.is_set() or key == self._running:
                return
            if key in self._queued and not urgent:
                return
            self._queued.add(key)
            self._counter += 1
            self._jobs.put((0 if urgent else 10, self._counter, key))

    def discard_pending(self) -> None:
        """Forget queued work and release the source being decoded.

        Used when another folder replaces this show, or when the editor needs to
        rewrite the files. A later request simply prepares them again.
        """
        with self._lock:
            self._queued.clear()
            self._terminate()

    def _terminate(self) -> None:
        if self._process is not None and self._process.poll() is None:
            try:
                self._process.terminate()
            except OSError:
                pass

    def _run(self) -> None:
        try:
            scene_cache.clear_abandoned(self._directory.parent)
            while not self._closed.is_set():
                try:
                    _priority, _counter, key = self._jobs.get(timeout=.2)
                except queue.Empty:
                    continue
                with self._lock:
                    if key not in self._queued:
                        continue  # Discarded, or already handled by an urgent request.
                    self._queued.discard(key)
                    self._running = key
                path, amplification = key
                if self.cached(path, amplification):
                    with self._lock:
                        self._running = None
                    continue
                result = None
                error = ""
                output = None
                try:
                    source = path.stat()
                    signature = (source.st_mtime_ns, source.st_size)
                    identity = str(path) + repr(signature) + str(amplification)
                    output = self._directory / (hashlib.sha256(identity.encode("utf-8")).hexdigest() + ".wav")
                    executable = ffmpeg_path()
                    if not executable.is_file():
                        raise AppError(tr("음원 준비에 필요한 ffmpeg.exe를 찾을 수 없습니다.\n{path}", path=executable))
                    command = [str(executable), "-hide_banner", "-loglevel", "error", "-nostdin", "-y", "-i", str(path),
                               "-map", "0:a:0", "-vn"]
                    if amplification != 100:
                        command.extend(["-af", f"volume={amplification / 100:g}"])
                    command.extend(["-c:a", "pcm_s16le", "-ar", "44100", "-ac", "2", str(output)])
                    # A temporary diagnostic file avoids a full PIPE or unbounded
                    # stderr memory if a damaged input repeats decoder messages.
                    with tempfile.TemporaryFile() as diagnostics:
                        with self._lock:
                            if self._closed.is_set():
                                break
                            process = subprocess.Popen(command, stdout=subprocess.DEVNULL, stderr=diagnostics,
                                                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                            self._process = process
                        code = process.wait()
                        diagnostics.seek(0)
                        detail = diagnostics.read(4096).decode("utf-8", errors="replace").strip()
                    if code or not output.is_file() or output.stat().st_size <= 44:
                        raise AppError(tr("음원을 준비하지 못했습니다: {name}\n{detail}", name=path.name,
                                          detail=detail or tr("오디오 트랙을 확인하세요.")))
                    result = output
                    with self._lock:
                        superseded = self._paths.get(key)
                        self._paths[key] = output
                        self._signatures[key] = signature
                    if superseded is not None and superseded != output:
                        try:
                            superseded.unlink(missing_ok=True)
                        except OSError:
                            pass  # Still open in the player; removed with the session.
                except (OSError, AppError) as exc:
                    error = str(exc)
                    if output:
                        try:
                            output.unlink(missing_ok=True)
                        except OSError:
                            pass
                finally:
                    with self._lock:
                        self._process = None
                        self._running = None
                if not self._closed.is_set():
                    self.events.put((path, amplification, result, error))
        finally:
            scene_cache.clear(self._directory)

    def close(self) -> None:
        self._closed.set()
        with self._lock:
            self._terminate()


class AudioTransport:
    """Single-track transport whose fades are invalidated by later operator input."""

    def __init__(self, scheduler, player=None, *, clock: Callable[[], float] = time.monotonic,
                 on_change: Callable[[], None] | None = None,
                 on_error: Callable[[Exception], None] | None = None) -> None:
        self.scheduler = scheduler
        self.player = player or MciPlayer()
        self.clock = clock
        self.on_change = on_change or (lambda: None)
        self.on_error = on_error
        self.path: Path | None = None
        self.state = "stopped"
        self.volume = 100.0
        self._fade_id = None
        self._generation = 0

    def cancel_fade(self) -> None:
        self._generation += 1
        if self._fade_id is not None:
            try:
                self.scheduler.after_cancel(self._fade_id)
            except tk.TclError:
                pass
            self._fade_id = None

    def _apply_volume(self, value: float) -> None:
        self.player.set_volume(value)
        self.volume = value
        self.on_change()

    def set_volume(self, value: float) -> None:
        value = bounded_number(value, tr("볼륨"), 0, 100)
        self.cancel_fade()
        self._apply_volume(value)

    def play(self, path: Path | None = None, volume: float | None = None) -> None:
        self.cancel_fade()
        if path is not None and (Path(path).resolve() != self.path
                                 or (self.state == "stopped" and self.player.outdated())):
            self.path = None
            self.state = "stopped"
            self.player.open(Path(path))
            self.path = Path(path).resolve()
        if self.path is None:
            raise AppError(tr("재생할 음원을 선택하세요."))
        if volume is not None:
            self._apply_volume(bounded_number(volume, tr("볼륨"), 0, 100))
        if self.state == "stopped":
            self.player.seek(0)
        self.player.play()
        self.state = "playing"
        self.on_change()

    def pause(self) -> None:
        self.cancel_fade()
        if self.path and self.state == "playing":
            self.player.pause()
            self.state = "paused"
            self.on_change()

    def stop(self) -> None:
        self.cancel_fade()
        self.player.stop()
        self.state = "stopped"
        self.on_change()

    def seek(self, seconds: float) -> None:
        if self.path:
            self.player.seek(bounded_number(seconds, tr("재생 위치"), 0, self.player.duration), self.state == "playing")

    def fade(self, start: float, end: float, seconds: float, *, stop_at_zero: bool = False) -> None:
        start = bounded_number(start, tr("시작 볼륨"), 0, 100)
        end = bounded_number(end, tr("종료 볼륨"), 0, 100)
        seconds = bounded_number(seconds, tr("페이드 시간"), 0, 600)
        if self.path is None:
            raise AppError(tr("페이드할 음원을 먼저 재생하세요."))
        self.cancel_fade()
        self._apply_volume(start)
        generation, started = self._generation, self.clock()

        def tick() -> None:
            if generation != self._generation:
                return
            self._fade_id = None
            try:
                fraction = min(1.0, max(0.0, (self.clock() - started) / seconds)) if seconds else 1.0
                self._apply_volume(start + (end - start) * fraction)
                if fraction < 1:
                    self._fade_id = self.scheduler.after(30, tick)
                elif stop_at_zero and end == 0:
                    self.stop()
            except Exception as exc:
                self.cancel_fade()
                if self.on_error:
                    self.on_error(exc)
                else:
                    raise

        tick()

    def close(self) -> None:
        self.cancel_fade()
        self.player.close()
        self.path = None
        self.state = "stopped"


def format_time(seconds: float) -> str:
    seconds = max(0, int(seconds))
    return f"{seconds // 60}:{seconds % 60:02d}"


class StageAudioFrame(ctk.CTkFrame):
    """Local stage media list; constructor does not open a device or folder dialog."""

    NUMBERED, SCRIPT = "번호순", "대본순"
    VIDEO_SEEK_DELAY = 150  # ms; every video seek starts a new decoder process.

    def __init__(self, parent, settings: dict, on_video=None, on_error=None, **kwargs) -> None:
        super().__init__(parent, fg_color="white", corner_radius=12, **kwargs)
        self.on_video = on_video
        self.on_video_action = None
        self.video_status = None
        self.on_error = on_error
        self.script_path = lambda: None  # The Word script open beside this panel, if any.
        self.folder: Path | None = None
        self.tracks: list[Path] = []
        self.selected: Path | None = None
        self.overrides: dict[str, dict] = {}
        self._rows: dict[Path, ctk.CTkFrame] = {}
        self._badges: dict[Path, CategoryBadge] = {}
        self._folder_groups: dict[Path, tuple[ctk.CTkButton, ctk.CTkFrame]] = {}
        self._expanded_folders: set[Path] = set()
        self._rows_stale = False
        self._closed = False
        self._poll_id = None
        self._seek_id = None
        self._video_active = False
        self._video_path: Path | None = None
        self._pending: tuple[str, Path, float | None, float] | None = None
        # SFX sound over the main cue: each has its own device until it ends.
        self._effects: dict[Path, AudioTransport] = {}
        self._pending_effects: dict[Path, tuple[str, float | None, float]] = {}
        self._preparation = AudioPreparation()
        self._default_folder = str(settings.get("audio_folder", ""))
        self.defaults = TrackSettings()
        self.transport = AudioTransport(self, on_change=self._refresh_transport, on_error=self._error)
        self.columnconfigure(0, weight=1)
        self.rowconfigure(1, weight=1)
        top = ctk.CTkFrame(self, fg_color="transparent")
        top.grid(row=0, column=0, sticky="ew", padx=14, pady=(12, 4))
        top.columnconfigure(0, weight=1)
        button(top, text=tr("폴더 선택"), compact=True, command=self._choose_folder).grid(row=0, column=1)
        button(top, text=tr("새로고침"), compact=True, command=self._reload).grid(row=0, column=2, padx=(6, 0))
        self.folder_var = tk.StringVar(self, tr("음원은 BGM 번호순, 하위 폴더는 이름순으로 표시합니다."))
        folder_label = label(top, textvariable=self.folder_var, muted=True, wraplength=300, justify="left")
        folder_label.grid(row=0, column=0, sticky="ew", padx=(0, 8))
        folder_label.bind("<Configure>", lambda _event: folder_label.configure(
            # The label also reports its inner text, whose width follows the wrapping itself.
            wraplength=max(120, folder_label.winfo_width() / self._get_widget_scaling())), add="+")
        self._make_view_bar(top)
        self.list_frame = ctk.CTkScrollableFrame(self, fg_color=BACKGROUND, corner_radius=8)
        self.list_frame.grid(row=1, column=0, sticky="nsew", padx=12, pady=(0, 8))
        self.list_frame.columnconfigure(0, weight=1)
        self._empty = label(self.list_frame, text=tr("음원 / 영상 폴더를 선택하세요. 하위 폴더도 함께 불러옵니다."), muted=True, wraplength=400)
        self._empty.grid(row=0, column=0, padx=12, pady=20)
        self.order = CueOrderList(self, self)
        self.order.grid(row=1, column=0, sticky="nsew", padx=12, pady=(0, 8))
        self.order.grid_remove()
        current = ctk.CTkFrame(self, fg_color="#eaf1fc", corner_radius=8)
        current.grid(row=2, column=0, sticky="ew", padx=12, pady=(0, 6))
        current.columnconfigure(0, weight=1)
        self.current_var = tk.StringVar(self, tr("현재 재생 · 선택한 음원 없음"))
        label(current, textvariable=self.current_var, bold=True, wraplength=430).grid(row=0, column=0, sticky="ew", padx=12, pady=(10, 2))
        button(current, text=tr("음원 설정"), compact=True, command=self._settings_selected).grid(row=0, column=1, padx=(4, 10), pady=(8, 0))
        self.seek_slider = ctk.CTkSlider(current, from_=0, to=1, command=self._seek, height=16)
        self.seek_slider.set(0)
        self.seek_slider.grid(row=1, column=0, columnspan=2, sticky="ew", padx=14, pady=(4, 0))
        self.time_var = tk.StringVar(self, "0:00 / 0:00")
        label(current, textvariable=self.time_var, muted=True, size=12).grid(row=2, column=0, columnspan=2, sticky="e", padx=14)
        controls = ctk.CTkFrame(current, fg_color="transparent")
        controls.grid(row=3, column=0, columnspan=2, sticky="ew", padx=10, pady=(2, 6))
        self._transport_buttons(controls, lambda action: self._run(action), width=46)
        volume = ctk.CTkFrame(current, fg_color="transparent")
        volume.grid(row=4, column=0, columnspan=2, sticky="ew", padx=12, pady=(0, 10))
        volume.columnconfigure(1, weight=1)
        self.volume_var = tk.StringVar(self, "100%")
        label(volume, textvariable=self.volume_var, size=12).grid(row=0, column=0, padx=(0, 8))
        self.volume_slider = ctk.CTkSlider(volume, from_=0, to=100, command=self._volume)
        self.volume_slider.set(100)
        self.volume_slider.grid(row=0, column=1, sticky="ew")
        self._make_effects_strip()
        self._poll_id = self.after(200, self._poll)
        self.update_settings(settings)
        self._load_default_folder()

    def _make_view_bar(self, parent) -> None:
        bar = ctk.CTkFrame(parent, fg_color="transparent")
        bar.grid(row=1, column=0, columnspan=3, sticky="ew", pady=(6, 0))
        bar.columnconfigure(1, weight=1)
        self.view_switch = ctk.CTkSegmentedButton(bar, values=[tr(self.NUMBERED), tr(self.SCRIPT)], font=font(12),
                                                  command=lambda value: self.show_order(value == tr(self.SCRIPT)))
        self.view_switch.set(tr(self.NUMBERED))
        self.view_switch.grid(row=0, column=0, sticky="w")
        # Only these change the running order, so they are shown only with it.
        self.order_tools = ctk.CTkFrame(bar, fg_color="transparent")
        self.order_tools.grid(row=0, column=2, sticky="e")
        self._entry_tools = []
        for column, (text, width, command) in enumerate((
                (tr("댓글로 채우기"), 86, lambda: self.order.open_comments()),
                (tr("＋ 추가"), 54, lambda: self.order.open_dialog()), ("▲", 28, lambda: self.order.step(-1)),
                ("▼", 28, lambda: self.order.step(1)), (tr("한 번 더"), 58, lambda: self.order.duplicate()),
                (tr("빼기"), 42, lambda: self.order.remove()))):
            tool = button(self.order_tools, text=text, compact=True, width=width, command=command)
            tool.grid(row=0, column=column, padx=(4, 0))
            if column > 1:
                self._entry_tools.append(tool)
        self.order_tools.grid_remove()

        def arrange(_event) -> None:  # At the smallest window half its width is too narrow for one line.
            narrow = bar.winfo_width() < self.view_switch.winfo_reqwidth() + self.order_tools.winfo_reqwidth() + 8
            if self.order_tools.winfo_manager() and int(self.order_tools.grid_info()["row"]) != narrow:
                self.order_tools.grid(row=int(narrow), column=0 if narrow else 2, columnspan=3 if narrow else 1,
                                      pady=(4, 0) if narrow else 0)

        bar.bind("<Configure>", arrange, add="+")
        self.order_tools.bind("<Map>", arrange, add="+")

    def show_order(self, script: bool) -> None:
        """Switch between the folder's numbered list and the operator's running order."""
        self.view_switch.set(tr(self.SCRIPT if script else self.NUMBERED))
        if script:
            self.list_frame.grid_remove()
            self.order.grid()
            self.order_tools.grid()
            self.order.show()
        else:
            self.order.active = False
            self.order.grid_remove()
            self.order_tools.grid_remove()
            self.list_frame.grid()
            if self._rows_stale:
                self._build_rows()
                self._highlight_selected()
        self._refresh_order_tools()

    def _refresh_order_tools(self) -> None:
        state = "normal" if self.order.selected else "disabled"
        for tool in self._entry_tools:
            if tool.cget("state") != state:
                tool.configure(state=state)

    def _make_effects_strip(self) -> None:
        """SFX that sound over the main cue; always present, so controls never move mid-show."""
        strip = ctk.CTkFrame(self, fg_color=CATEGORY_TINTS[SFX], corner_radius=8)
        strip.grid(row=3, column=0, sticky="ew", padx=12, pady=(0, 12))
        strip.columnconfigure(0, weight=1)
        self.effects_var = tk.StringVar(self)
        # One line only: a long name must not push the cue list up.
        label(strip, textvariable=self.effects_var, size=12, width=80).grid(row=0, column=0, sticky="ew", padx=12, pady=6)
        self.effects_slider = ctk.CTkSlider(strip, from_=0, to=100, width=110, command=self._effects_volume)
        self.effects_slider.set(100)
        self.effects_slider.grid(row=0, column=1, padx=4)
        self.effects_stop = button(strip, text=tr("■ SFX 정지"), compact=True, command=self._stop_effects)
        self.effects_stop.grid(row=0, column=2, padx=(4, 10), pady=6)
        self._refresh_effects()

    @staticmethod
    def _transport_buttons(parent, run, *, width: int, fade_width: int | None = None) -> None:
        """The same five controls appear on every row and for the current cue."""
        actions = ((tr("페이드↑"), "fade_in"), ("▶", "play"), ("Ⅱ", "pause"), ("■", "stop"), (tr("페이드↓"), "fade_out"))
        for column, (text, action) in enumerate(actions):
            parent.columnconfigure(column, weight=1)
            control = button(parent, text=text, compact=True, command=lambda a=action: run(a))
            control.configure(width=fade_width if fade_width and action.startswith("fade") else width)
            control.grid(row=0, column=column, sticky="ew", padx=2)

    def update_settings(self, settings: dict) -> None:
        self.defaults = TrackSettings.from_dict(settings.get("audio", settings))
        folder = str(settings.get("audio_folder", ""))
        if folder != self._default_folder:
            self._default_folder = folder
            self._load_default_folder()

    def _load_default_folder(self) -> None:
        if self._default_folder:
            try:
                self.load_folder(Path(self._default_folder))
            except AppError as exc:
                self.folder_var.set(str(exc))

    def _error(self, error: Exception) -> None:
        if self.on_error:
            self.on_error(str(error))
        elif not self._closed:
            messagebox.showerror(tr("음향 제어"), str(error), parent=self.winfo_toplevel())

    def _choose_folder(self) -> None:
        folder = filedialog.askdirectory(parent=self.winfo_toplevel(), title=tr("무대 음원 / 영상 폴더"), initialdir=str(self.folder) if self.folder else None)
        if folder:
            try:
                self.load_folder(Path(folder))
            except AppError as exc:
                self._error(exc)

    def _reload(self) -> None:
        if self.folder:
            try:
                self.load_folder(self.folder)
            except AppError as exc:
                self._error(exc)

    def _show_folder_summary(self, note: str = "") -> None:
        self.folder_var.set(tr("{folder} · {count}개", folder=short_path(self.folder), count=len(self.tracks)) + (f" · {note}" if note else ""))

    def load_folder(self, folder: Path) -> None:
        folder = Path(folder).resolve()
        tracks = list_media(folder)
        overrides: dict[str, dict] = {}
        for directory in sorted({folder, *(path.parent for path in tracks)}):
            for name, data in self._read_directory_settings(directory).items():
                overrides[(directory.relative_to(folder) / name).as_posix()] = data
        opened = self.folder != folder
        if opened:
            self._expanded_folders.clear()
            # Prepare this show now instead of finishing the previous one first.
            self._preparation.discard_pending()
        unchanged = self.folder == folder and self.tracks == tracks and bool(self._rows) and not self._rows_stale
        self.folder, self.tracks, self.overrides = folder, tracks, overrides
        if self.selected not in tracks:
            self.selected = None
        self._pending = None
        self._pending_effects.clear()
        self._show_folder_summary()
        for path in tracks:
            if path.suffix.lower() in AUDIO_EXTENSIONS:
                self._preparation.request(path, amplification=self.track_settings(path).amplification)
        if unchanged:
            for path in tracks:
                self._show_category(path)
        else:
            self._rows_stale = True  # Drawn below, or when the operator returns to this view.
        problem = self.order.load(folder, tracks)
        # A show that has its own order opens with it; reloading keeps the chosen view.
        self.show_order(self.order.customized if opened else self.order.active)
        self._highlight_selected()
        if problem:
            self._error(AppError(problem))

    def _build_rows(self) -> None:
        folder, tracks = self.folder, self.tracks
        self._rows_stale = False
        for child in self.list_frame.winfo_children():
            child.destroy()
        self._rows.clear()
        self._badges.clear()
        self._folder_groups.clear()
        if not tracks:
            label(self.list_frame, text=tr("지원하는 음원 / 영상 파일이 없습니다."), muted=True).grid(row=0, column=0, padx=12, pady=20)
        grouped: dict[Path, list[Path]] = {folder: []}
        for path in tracks:
            grouped.setdefault(path.parent, []).append(path)
            directory = path.parent
            while directory != folder:
                grouped.setdefault(directory, [])
                directory = directory.parent
        children: dict[Path, list[Path]] = {directory: [] for directory in grouped}
        for directory in grouped:
            if directory != folder:
                children[directory.parent].append(directory)
        self._expanded_folders.intersection_update(grouped)

        def render(directory: Path, parent) -> None:
            for index, path in enumerate(grouped[directory]):
                row, badge = self._make_track_row(parent, path)
                row.grid(row=index, column=0, sticky="ew", pady=3)
                self._rows[path], self._badges[path] = row, badge
            index = len(grouped[directory])
            for child in sorted(children[directory], key=lambda p: (p.name.casefold(), p.name)):
                expanded = child in self._expanded_folders
                header = button(parent, text=f"{'▼' if expanded else '▶'} {child.name}", compact=True,
                                anchor="w", command=lambda p=child: self._toggle_folder(p))
                header.grid(row=index, column=0, sticky="ew", pady=(6, 3))
                header.bind("<Button-3>", lambda event, p=child: ask_category(
                    self, event.x_root, event.y_root, lambda category: self._tag_folder(p, category)), add="+")
                body = ctk.CTkFrame(parent, fg_color="transparent", corner_radius=0)
                body.grid(row=index + 1, column=0, sticky="ew", padx=(14, 0))
                body.columnconfigure(0, weight=1)
                self._folder_groups[child] = (header, body)
                render(child, body)
                if not expanded:
                    body.grid_remove()
                index += 2

        render(folder, self.list_frame)

    def _make_track_row(self, parent, path: Path, *, title: str = "",
                        entry: OrderEntry | None = None) -> tuple[ctk.CTkFrame, CategoryBadge]:
        """One cue's controls, in either view; the caller places the row."""
        category = self.category(path)
        row = ctk.CTkFrame(parent, corner_radius=6, fg_color=CATEGORY_TINTS[category])
        row.columnconfigure(2, weight=1)
        badge = CategoryBadge(row, category)
        badge.configure(command=lambda p=path, b=badge: ask_category(
            self, b.winfo_rootx(), b.winfo_rooty() + b.winfo_height(), lambda category: self._tag([p], category)))
        badge.grid(row=0, column=1, padx=(8, 0), pady=10)
        name = title or path.stem
        if path.suffix.lower() in VIDEO_EXTENSIONS:
            name = tr("영상 · {name}", name=name)
        name_label = label(row, text=name, bold=True, wraplength=230, justify="left")
        name_label.grid(row=0, column=2, sticky="ew", padx=(8, 4), pady=10)
        tools = ctk.CTkFrame(row, fg_color="transparent")
        tools.grid(row=0, column=3, sticky="e", padx=(0, 6), pady=8)
        self._transport_buttons(tools, lambda action: self._run(action, path, entry), width=28, fade_width=40)
        # Everything beside the title keeps its size, so a long title wraps in what is left.
        handle = 50 if entry else 0
        row.bind("<Configure>", lambda event: name_label.configure(wraplength=max(65, (
            event.width - tools.winfo_reqwidth() - badge.winfo_reqwidth()) / self._get_widget_scaling() - 30 - handle)), add="+")
        for widget in (row, name_label):
            widget.bind("<Button-1>", lambda _event: self._select(path, entry), add="+")
            widget.bind("<Double-Button-1>", lambda _event: self._run("play", path, entry), add="+")
            widget.bind("<Button-3>", lambda event: self._context(event, path, entry), add="+")
        return row, badge

    def category(self, path: Path) -> str | None:
        return category_of(path, self._track_entry(path))

    def _show_category(self, path: Path) -> None:
        category = self.category(path)
        if path in self._badges and self._badges[path].category != category:
            self._badges[path].set_category(category)
            self._rows[path].configure(fg_color=CATEGORY_TINTS[category])
        self.order.show_category(path)

    def _tag_folder(self, directory: Path, category: str | None) -> None:
        self._tag([path for path in self.tracks if path.is_relative_to(directory)], category)

    def _tag(self, paths: list[Path], category: str | None) -> None:
        try:
            for path in paths:
                entry = set_category(path, category)
                self._remember(path, entry)
                self._show_category(path)
        except (AppError, OSError) as exc:
            self._error(exc)

    def _toggle_folder(self, directory: Path) -> None:
        header, body = self._folder_groups[directory]
        if directory in self._expanded_folders:
            self._expanded_folders.remove(directory)
            body.grid_remove()
            header.configure(text=f"▶ {directory.name}")
        else:
            self._expanded_folders.add(directory)
            body.grid()
            header.configure(text=f"▼ {directory.name}")

    def _select(self, path: Path, entry: OrderEntry | None = None) -> None:
        self.selected = path
        self.order.follow(path, entry)
        for directory in reversed(path.parents):
            if directory in self._folder_groups and directory not in self._expanded_folders:
                self._toggle_folder(directory)
        self._highlight_selected()
        self._refresh_transport()

    def _highlight_selected(self) -> None:
        for path, row in self._rows.items():
            row.configure(border_width=2 if path == self.selected else 0, border_color=ACCENT)

    def _context(self, event, path: Path, entry: OrderEntry | None = None) -> None:
        self._select(path, entry)
        menu = tk.Menu(self, tearoff=False)
        menu.add_command(label=tr("이 음원 설정"), command=lambda: self._settings_dialog(path))
        menu.add_separator()
        for text, category in ((tr("BGM 딱지"), BGM), (tr("SFX 딱지"), SFX), (tr("자동 (파일명·폴더 기준)"), None)):
            menu.add_command(label=text, command=lambda c=category: self._tag([path], c))
        menu.add_separator()
        if entry is not None:
            self.order.add_menu_items(menu, entry)
        else:
            menu.add_command(label=tr("대본순 끝에 추가"), command=lambda: self.order.insert([path]))
        try:
            menu.tk_popup(event.x_root, event.y_root)
        finally:
            menu.grab_release()

    def _track_entry(self, path: Path) -> dict | None:
        if self.folder and path.is_relative_to(self.folder):
            return self.overrides.get(self._track_key(path))
        # Playback can continue from a previous show after choosing a new
        # folder. Its settings still belong to its actual source directory.
        return self._read_directory_settings(path.parent).get(path.name)

    def track_settings(self, path: Path) -> TrackSettings:
        return TrackSettings.from_dict(self._track_entry(path), self.defaults)

    def _read_directory_settings(self, directory: Path) -> dict[str, dict]:
        return read_directory_settings(directory, self.defaults)

    def _track_key(self, path: Path) -> str:
        try:
            return path.relative_to(self.folder).as_posix() if self.folder else path.name
        except ValueError:
            return path.name

    def _save_track_settings(self, path: Path, values: dict | None) -> None:
        """Keep same-name cues independent and retain per-directory settings files."""
        previous = self._read_directory_settings(path.parent).get(path.name, {})
        entry = {} if values is None else asdict(TrackSettings.from_dict(values))
        # Volume defaults and the BGM/SFX tag are separate choices.
        if "category" in previous:
            entry["category"] = previous["category"]
        write_track_entry(path, entry)
        self._remember(path, entry)

    def _remember(self, path: Path, entry: dict | None) -> None:
        if self.folder and path.is_relative_to(self.folder):
            updated = dict(self.overrides)
            if entry:
                updated[self._track_key(path)] = entry
            else:
                updated.pop(self._track_key(path), None)
            self.overrides = updated

    def _settings_selected(self) -> None:
        path = self.selected or self.transport.path
        if path:
            self._settings_dialog(path)

    def _settings_dialog(self, path: Path) -> None:
        try:
            values = asdict(self.track_settings(path))
        except AppError as exc:
            self._error(exc)
            return
        dialog = ctk.CTkToplevel(self)
        dialog.title(tr("이 음원 설정"))
        dialog.geometry("440x560")
        dialog.transient(self.winfo_toplevel())
        dialog.columnconfigure(1, weight=1)
        label(dialog, text=path.name, bold=True, wraplength=400).grid(row=0, column=0, columnspan=2, sticky="w", padx=16, pady=14)
        names = {**LABELS, "amplification": "음원 증폭 (%)"}
        variables = {}
        for row_index, (key, value) in enumerate(values.items(), start=1):
            label(dialog, text=tr(names[key])).grid(row=row_index, column=0, padx=16, pady=7, sticky="w")
            variable = tk.StringVar(dialog, f"{value:g}")
            ctk.CTkEntry(dialog, textvariable=variable, width=100, font=font()).grid(row=row_index, column=1, padx=16, pady=7, sticky="ew")
            variables[key] = variable
        error_var = tk.StringVar(dialog, tr("증폭 100%는 원본 음량입니다. 설정은 이 폴더에 저장됩니다."))
        label(dialog, textvariable=error_var, size=12, wraplength=400).grid(row=9, column=0, columnspan=2, padx=16, pady=8)

        def save(reset=False):
            try:
                if reset:
                    self._save_track_settings(path, None)
                else:
                    checked = {key: bounded_number(variable.get(), tr(names[key]), 0,
                                                   600 if key.endswith("seconds") else 1000 if key == "amplification" else 100)
                               for key, variable in variables.items()}
                    self._save_track_settings(path, checked)
                dialog.destroy()
            except (OSError, AppError) as exc:
                error_var.set(str(exc))

        button(dialog, text=tr("전역 기본값 사용"), command=lambda: save(True)).grid(row=10, column=0, padx=16, pady=10, sticky="ew")
        button(dialog, text=tr("저장"), accent=True, command=save).grid(row=10, column=1, padx=16, pady=10, sticky="ew")
        dialog.after(50, lambda: dialog.winfo_exists() and dialog.grab_set())

    def _resolve_target(self, target: str) -> Path | None:
        if not target:
            return (self._video_path if self._video_active else self.transport.path) or self.selected
        target = target.strip().replace("\\", "/")
        if "/" in target and self.folder:
            relative_target = target.removeprefix("./").casefold()
            qualified = [p for p in self.tracks if self._track_key(p).casefold() == relative_target
                         or Path(self._track_key(p)).with_suffix("").as_posix().casefold() == relative_target]
            if len(qualified) == 1:
                return qualified[0]
        name = target.casefold()
        matches = [p for p in self.tracks if name in (p.name.casefold(), p.stem.casefold())]
        # Matching loudness or cutting turns a WAV cue into an MP3 of the same name.
        if not matches and Path(name).suffix in AUDIO_EXTENSIONS:
            matches = [p for p in self.tracks if p.stem.casefold() == Path(name).stem and p.suffix.lower() == ".mp3"]
        if len(matches) > 1:
            raise AppError(tr("같은 이름의 음원이 여러 개입니다: {target}\n하위 폴더를 포함한 파일명을 지정하세요. (예: 오프닝/{name})",
                              target=target, name=matches[0].name))
        if matches:
            return matches[0]
        numbered = re.fullmatch(r"(bgm|sfx)?\s*([0-9]+(?:\.[0-9]+)?)", target.strip(), re.IGNORECASE)
        if numbered:
            number = Decimal(numbered[2])
            # A bare number means BGM, as before; it reaches an SFX only if no BGM has it.
            for category in ([numbered[1].lower()] if numbered[1] else (BGM, SFX)):
                matches = [p for p in self.tracks if cue_number(p, category) == number]
                if len(matches) > 1:
                    raise AppError(tr("{category} {number}번이 여러 개입니다. 정확한 파일명을 지정하세요.",
                                      category=category.upper(), number=numbered[2]))
                if matches:
                    return matches[0]
        raise AppError(tr("연결한 음원을 찾을 수 없습니다: {target}\n음원 폴더와 BGM 번호를 확인하세요.", target=target))

    def execute_cue(self, action: str, target: str = "", value: float | None = None) -> None:
        aliases = {"fadein": "fade_in", "fadeout": "fade_out", "resume": "play"}
        action = aliases.get(action, action)
        if action not in {"play", "pause", "stop", "fade_in", "fade_out", "volume", "seek"}:
            raise AppError(tr("지원하지 않는 음원 동작입니다: {action}", action=action))
        path = self._resolve_target(target)
        if path is None:
            raise AppError(tr("음원 폴더에서 재생할 음원을 선택하세요."))
        self._perform(action, path, value)

    def _run(self, action: str, path: Path | None = None, entry: OrderEntry | None = None) -> None:
        try:
            if path is not None:
                if entry is not None:
                    self._select(path, entry)
                self._perform(action, path)
            else:
                self.execute_cue(action)
        except (AppError, OSError, ValueError) as exc:
            self._error(exc)

    def _perform(self, action: str, path: Path, value: float | None = None) -> None:
        if action in {"volume", "seek"}:
            value = bounded_number(value, tr("볼륨") if action == "volume" else tr("재생 위치"), 0,
                                   100 if action == "volume" else float("inf"))
        if self._is_effect(path):
            self._perform_effect(action, path, value)
            return
        if self._pending and action in {"stop", "pause"}:
            pending_path = self._pending[1]
            self._pending = None
            if pending_path == path and self.transport.path != path.resolve():
                self._show_folder_summary(tr("재생 대기 취소"))
                return
        if action in {"play", "fade_in"}:
            # Any later GO supersedes pending playback, even if its source is
            # already cached or is a projector video.
            self._pending = None
        if path.suffix.lower() in VIDEO_EXTENSIONS:
            self._perform_video(action, path, value)
            return
        config = self.track_settings(path)
        if action in {"play", "fade_in"}:
            prepared = self._preparation.cached(path, config.amplification)
            if prepared is None:
                self._pending = (action, path, value, config.amplification)
                self._select(path)
                self.folder_var.set(tr("음원 준비 중 · {name} (준비되면 재생합니다. ■로 취소)", name=path.name))
                self._preparation.request(path, urgent=True, amplification=config.amplification)
                return
            self.transport.player.prepared_paths[path.resolve()] = prepared
        # A row's pause/stop/out button must never operate a different live cue.
        elif self.transport.path != path.resolve():
            raise AppError(tr("현재 재생 중인 음원이 아닙니다: {name}", name=path.name))
        if action in {"play", "fade_in"} and self._video_active and self.on_video_action:
            self.on_video_action("stop", self._video_path, None)
            self._video_active = False
        self._select(path)
        if action == "play":
            # Paused streams resume at the operator's volume; new/restarted cues
            # receive their normal-play default.
            volume = None if self.transport.path == path.resolve() and self.transport.state == "paused" else config.default_volume
            self.transport.play(path, volume)
        elif action == "pause":
            self.transport.pause()
        elif action == "stop":
            self.transport.stop()
        elif action == "fade_in":
            self.transport.play(path, config.fade_in_from)
            self.transport.fade(config.fade_in_from, config.fade_in_to, config.fade_in_seconds)
        elif action == "fade_out":
            self.transport.fade(config.fade_out_from, config.fade_out_to, config.fade_out_seconds, stop_at_zero=True)
        elif action == "volume":
            self.transport.set_volume(value)
        elif action == "seek":
            self.transport.seek(value)

    def _is_effect(self, path: Path) -> bool:
        """SFX get their own device; a cue already sounding keeps the one it has."""
        if path.suffix.lower() in VIDEO_EXTENSIONS:
            return False
        if path.resolve() in self._effects:
            return True
        if self.transport.path == path.resolve() and self.transport.state != "stopped":
            return False
        return self.category(path) == SFX

    def _perform_effect(self, action: str, path: Path, value: float | None) -> None:
        """Run an SFX over the main cue and the projector, without touching either."""
        key = path.resolve()
        transport = self._effects.get(key)
        waiting = self._pending_effects.pop(key, None)
        config = self.track_settings(path)
        if action not in {"play", "fade_in"}:
            if transport is None:
                if waiting and action in {"stop", "pause"}:
                    self._show_folder_summary(tr("재생 대기 취소"))
                    return
                raise AppError(tr("현재 재생 중인 음원이 아닙니다: {name}", name=path.name))
        elif transport is None or transport.state != "paused":
            prepared = self._preparation.cached(path, config.amplification)
            if prepared is None:
                self._pending_effects[key] = (action, value, config.amplification)
                self._select(path)
                self.folder_var.set(tr("음원 준비 중 · {name} (준비되면 재생합니다. ■로 취소)", name=path.name))
                self._preparation.request(path, urgent=True, amplification=config.amplification)
                return
            if transport is None:
                transport = self._new_effect()
            transport.player.prepared_paths[key] = prepared
        self._select(path)
        try:
            if action == "play":
                resuming = transport.state == "paused"
                if transport.state == "playing":
                    transport.stop()  # Pressing an effect again strikes it again.
                transport.play(path, None if resuming else config.default_volume)
            elif action == "fade_in":
                transport.play(path, config.fade_in_from)
                transport.fade(config.fade_in_from, config.fade_in_to, config.fade_in_seconds)
            elif action == "pause":
                transport.pause()
            elif action == "stop":
                transport.stop()
            elif action == "fade_out":
                transport.fade(config.fade_out_from, config.fade_out_to, config.fade_out_seconds, stop_at_zero=True)
            elif action == "volume":
                transport.set_volume(value)
            elif action == "seek":
                transport.seek(value)
        except (AppError, OSError):
            if transport.path is None or key not in self._effects:  # It never started.
                self._effects.pop(key, None)
                transport.close()
            raise
        if transport.state == "stopped":
            self._drop_effect(key)
        else:
            self._effects[key] = transport
        self._refresh_effects()

    def _new_effect(self) -> AudioTransport:
        return AudioTransport(self, on_change=self._refresh_effects, on_error=self._error)

    def _drop_effect(self, key: Path) -> None:
        """Release an ended effect's device, and with it the file."""
        transport = self._effects.pop(key, None)
        if transport is not None:
            transport.close()

    def _stop_effects(self) -> None:
        self._pending_effects.clear()
        for key in list(self._effects):
            self._drop_effect(key)
        self._refresh_effects()

    def _effects_volume(self, value: float) -> None:
        for key, transport in list(self._effects.items()):
            try:
                transport.set_volume(value)
            except AppError as exc:
                self._drop_effect(key)
                self._error(exc)

    def _poll_effects(self) -> None:
        for key, transport in list(self._effects.items()):
            try:
                if transport.state == "stopped" or (transport.state == "playing" and transport.player.mode() == "stopped"):
                    self._drop_effect(key)
                    self._refresh_effects()
            except (AppError, OSError) as exc:
                self._drop_effect(key)  # A failed device must not repeat its error.
                self._refresh_effects()
                self._error(exc)

    def _refresh_effects(self) -> None:
        if self._closed or not hasattr(self, "effects_stop"):
            return
        live = [(key, transport) for key, transport in self._effects.items() if transport.state != "stopped"]
        names = [("Ⅱ " if transport.state == "paused" else "") + key.stem for key, transport in live]
        self.effects_var.set("SFX · " + (", ".join(names) if names else tr("BGM과 함께 재생됩니다")))
        state = "normal" if live else "disabled"
        self.effects_stop.configure(state=state)
        self.effects_slider.configure(state=state)
        if live:
            self.effects_slider.set(live[-1][1].volume)

    def _perform_video(self, action: str, path: Path, value: float | None) -> None:
        def start() -> None:
            if not self.on_video:
                raise AppError(tr("프로젝터 영상 재생기가 연결되지 않았습니다."))
            self.transport.stop()
            self.on_video(path)
            self._video_active = True
            self._video_path = path

        active = self._video_active and self._video_path == path
        if action == "play" and not (active and self.on_video_action):
            start()
        elif not self.on_video_action:
            raise AppError(tr("이 영상 제어 기능을 사용할 수 없습니다."))
        else:
            if action == "fade_in" and not active:
                start()
            elif self._video_path != path:
                raise AppError(tr("현재 재생 중인 영상이 아닙니다: {name}", name=path.name))
            if action == "play":
                self.transport.stop()
            self.on_video_action(action, path, value)
            if action == "stop":
                self._video_active = False
        self._select(path)

    def _refresh_transport(self) -> None:
        if self._closed or not hasattr(self, "volume_slider"):
            return
        path = self.transport.path
        states = {"playing": tr("재생 중"), "paused": tr("일시정지"), "stopped": tr("정지")}
        if self._video_active and self._video_path:
            self.current_var.set(tr("프로젝터 영상 · {name}", name=self._video_path.stem))
        elif path:
            self.current_var.set(f"{states[self.transport.state]} · {path.stem}")
        elif self.selected:
            self.current_var.set(tr("선택 · {name}", name=self.selected.stem))
        else:
            self.current_var.set(tr("현재 재생 · 선택한 음원 없음"))
        self.volume_var.set(f"{self.transport.volume:.0f}%")
        self.volume_slider.set(self.transport.volume)

    def _volume(self, value: float) -> None:
        try:
            if self._video_active and self.on_video_action:
                self.on_video_action("volume", self._video_path, value)
                self.volume_var.set(f"{value:.0f}%")
            else:
                self.transport.set_volume(value)
        except AppError as exc:
            self._error(exc)

    def _seek(self, value: float) -> None:
        if self._video_active and self.on_video_action:
            # Dragging sends dozens of positions; only the one it settles on
            # should restart the projector's decoder.
            if self._seek_id is not None:
                self.after_cancel(self._seek_id)
            self._seek_id = self.after(self.VIDEO_SEEK_DELAY, lambda: self._seek_video(value))
            return
        try:
            self.transport.seek(value)
        except AppError as exc:
            self._error(exc)

    def _seek_video(self, value: float) -> None:
        self._seek_id = None
        if not self._video_active:
            return
        try:
            self.on_video_action("seek", self._video_path, value)
        except AppError as exc:
            self._error(exc)

    def _drain_preparation(self) -> None:
        while True:
            try:
                path, amplification, prepared, error = self._preparation.events.get_nowait()
            except queue.Empty:
                return
            if prepared:
                self.transport.player.prepared_paths[path] = prepared
            waiting = self._pending_effects.get(path)
            if waiting and waiting[2] == amplification:
                del self._pending_effects[path]
                if self.folder:
                    self._show_folder_summary()
                try:
                    if error:
                        raise AppError(error)
                    self._perform(waiting[0], path, waiting[1])
                except (AppError, OSError) as exc:
                    self._error(exc)
            if self._pending and self._pending[1].resolve() == path and self._pending[3] == amplification:
                action, pending_path, value, _gain = self._pending
                self._pending = None
                if self.folder:
                    self._show_folder_summary()
                try:
                    if error:
                        raise AppError(error)
                    self._perform(action, pending_path, value)
                except (AppError, OSError) as exc:
                    self._error(exc)

    def _show_position(self, position: float, duration: float) -> None:
        if self._seek_id is None:  # Do not pull the slider away from a drag.
            self.seek_slider.configure(to=max(1, duration))
            self.seek_slider.set(position)
        self.time_var.set(f"{format_time(position)} / {format_time(duration)}")

    def _poll(self) -> None:
        self._poll_id = None
        if self._closed:
            return
        try:
            self._drain_preparation()
            self._poll_effects()
            self._poll_playback()
        except (AppError, OSError) as exc:
            # Close a failed device so repeated polling cannot produce a dialog loop.
            self.transport.close()
            self._error(exc)
        finally:
            if not self._closed:
                self._poll_id = self.after(200, self._poll)

    def _poll_playback(self) -> None:
        if self._video_active and self.video_status:
            snapshot = self.video_status()
            if snapshot.get("state") != "stopped":
                volume = float(snapshot.get("volume", 100))
                self.volume_slider.set(volume)
                self.volume_var.set(f"{volume:.0f}%")
                self._show_position(float(snapshot.get("position", 0)), float(snapshot.get("duration", 0)))
                return
            self._video_active = False
            self._video_path = None
            self._refresh_transport()
        player = self.transport.player
        position = player.position()
        if self.transport.state == "playing" and player.mode() == "stopped":
            self.transport.cancel_fade()
            self.transport.state = "stopped"
            self._refresh_transport()
        self._show_position(position, player.duration)

    def stop_all(self) -> None:
        """Unconditional mode-leave/installer transport stop, including pending GO."""
        self._pending = None
        self._stop_effects()
        self.transport.stop()
        if self._video_active and self.on_video_action:
            self.on_video_action("stop", self._video_path, None)
        self._video_active = False
        self._video_path = None
        self._refresh_transport()

    def release_files(self) -> None:
        """Let go of every source so that the editor can replace files."""
        self._stop_effects()
        self.transport.close()
        self._preparation.discard_pending()
        self._refresh_transport()

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        for timer in (self._poll_id, self._seek_id):
            if timer is not None:
                try:
                    self.after_cancel(timer)
                except tk.TclError:
                    pass
        self._poll_id = self._seek_id = None
        self._stop_effects()
        self.transport.close()
        self._pending = None
        self._preparation.close()

    def destroy(self) -> None:
        self.close()
        super().destroy()
