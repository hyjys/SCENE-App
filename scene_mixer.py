"""The editor's multitrack page: arrange several recordings and save them as one cue."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
import tkinter as tk
from tkinter import filedialog
import uuid

import customtkinter as ctk

import backend
from backend import AppError
from i18n import tr
import scene_cache
from scene_library import bounded_number, guess_category
import scene_mix as mixing
from scene_mix import RATE, Clip, Mix, Track
from scene_wave_view import CueTable, TimeView, format_position, parse_position, shorten
import scene_waveform as wave
from ui_theme import (ACCENT, BACKGROUND, CATEGORY_COLORS, CATEGORY_TINTS, CATEGORY_WAVES, MUTED, TEXT, button, font,
                      label)


_LANE, _HEAD = 76, 128


class MixView(TimeView):
    """Track lanes with draggable clips. Names, mute and solo are drawn beside them."""

    def __init__(self, parent, *, on_select: Callable[[], None], on_change: Callable[[Mix, tuple[int, int | None]], None]) -> None:
        super().__init__(parent)
        self.on_select, self.on_change = on_select, on_change
        self.mix: Mix = ()
        self.selected: tuple[int, int | None] = (0, None)
        self.cursor = 0
        self.top = 0.0  # Scrolled height, in pixels.
        self._drag_from: tuple[str, float, Clip] | None = None  # What is held, where, and as it was.
        self._drag_mix: Mix | None = None
        self._moved = False
        self._outlines: dict[tuple, list] = {}
        self.columnconfigure(1, weight=1)
        self.rowconfigure(0, weight=1)
        self.heads = tk.Canvas(self, background="white", highlightthickness=0, width=self.px(_HEAD), height=self.px(180))
        self.heads.grid(row=0, column=0, sticky="ns", padx=(6, 0), pady=(6, 0))
        self.canvas.grid(row=0, column=1, sticky="nsew", pady=(6, 0))
        self.scrollbar.grid(row=1, column=1, sticky="ew", pady=(0, 4))
        self.lanes_bar = ctk.CTkScrollbar(self, command=self._scroll_lanes, width=14)
        self.lanes_bar.grid(row=0, column=2, sticky="ns", padx=(0, 2), pady=(6, 0))
        self.heads.bind("<Button-1>", self._press_head)
        self.heads.bind("<MouseWheel>", self._wheel_lanes)

    # Contents -----------------------------------------------------------------

    @property
    def shown(self) -> Mix:
        """The mix as it looks right now, also in the middle of a drag."""
        return self.mix if self._drag_mix is None else self._drag_mix

    @property
    def frames(self) -> int:
        # Free room at the end, so a clip can be dragged past the last one.
        end = mixing.length(self.mix)
        return max(10 * RATE, round(end * 1.12), end + 3 * RATE)

    @property
    def rate(self) -> int:
        return RATE

    @property
    def cursor_frame(self) -> int:
        return self.cursor

    @property
    def _dragging(self) -> bool:
        return self._drag_from is not None

    def show(self, mix: Mix, selected: tuple[int, int | None]) -> None:
        self.mix, self.selected = mix, selected
        self._drag_from = self._drag_mix = None
        if len(self._outlines) > 200:
            self._outlines.clear()
        self._reveal(selected[0])
        if self._fitted:
            self.fit()
        else:
            self._move_to(self.start)

    def set_cursor(self, frame: int) -> None:
        self.cursor = self._clamp(frame)
        self.redraw_soon()
        self.on_select()

    # Lanes --------------------------------------------------------------------

    @property
    def _room(self) -> int:
        return max(1, self.canvas.winfo_height() - self.px(24))

    def _lane(self, index: int) -> tuple[float, float]:
        top = self.px(24) + index * self.px(_LANE) - self.top
        return top, top + self.px(_LANE)

    def _lane_at(self, y: float) -> int:
        return int((y - self.px(24) + self.top) // self.px(_LANE))

    def _set_top(self, top: float) -> None:
        self.top = max(0.0, min(top, len(self.mix) * self.px(_LANE) - self._room))
        self.redraw_soon()

    def _reveal(self, index: int) -> None:
        height = self.px(_LANE)
        self._set_top(min(index * height, max(self.top, (index + 1) * height - self._room)))

    def _scroll_lanes(self, action: str, value: str, unit: str = "units") -> None:
        total = len(self.mix) * self.px(_LANE)
        self._set_top(float(value) * total if action == "moveto" else self.top + float(value) * self.px(_LANE) / 2)

    def _wheel_lanes(self, event) -> str:
        self._set_top(self.top - event.delta / 120 * self.px(_LANE) / 2)
        return "break"

    def _wheel(self, event) -> str:
        taller = len(self.mix) * self.px(_LANE) > self._room
        if taller and not event.state & 0x5:  # Neither Shift nor Control.
            return self._wheel_lanes(event)
        return super()._wheel(event)

    # Pointer ------------------------------------------------------------------

    def _hit(self, x: float, y: float) -> tuple[int, int | None, str]:
        """Track, clip and the part of the clip under the pointer."""
        index = self._lane_at(y)
        if y < self.px(24) or not 0 <= index < len(self.mix):
            return -1, None, ""
        reach = self.px(5)
        for clip_index in reversed(range(len(self.mix[index].clips))):
            clip = self.mix[index].clips[clip_index]
            left, right = self._x(clip.offset), self._x(clip.stop)
            if left - reach <= x <= right + reach:
                if right - left > 4 * reach:  # A tiny clip can only be moved.
                    if x <= left + reach:
                        return index, clip_index, "start"
                    if x >= right - reach:
                        return index, clip_index, "end"
                return index, clip_index, "body"
        return index, None, ""

    def _hover(self, event) -> None:
        part = self._hit(event.x, event.y)[2]
        self.canvas.configure(cursor={"body": "fleur", "": ""}.get(part, "sb_h_double_arrow"))

    def _press_head(self, event) -> None:
        self.canvas.focus_set()
        index = self._lane_at(event.y)
        if event.y < self.px(24) or not 0 <= index < len(self.mix):
            return
        top, _bottom = self._lane(index)
        track = self.mix[index]
        self.selected = index, None
        if self.px(40) <= event.y - top <= self.px(66) and event.x < self.px(68):
            values = {"muted": not track.muted} if event.x < self.px(36) else {"solo": not track.solo}
            self.on_change(mixing.change_track(self.mix, index, **values), self.selected)
        else:
            self.redraw_soon()
            self.on_select()

    def _press(self, event) -> None:
        self.canvas.focus_set()
        if not self.mix:
            return
        index, clip_index, part = self._hit(event.x, event.y)
        if index >= 0:
            self.selected = index, clip_index
        if clip_index is None:
            self.set_cursor(self._frame(event.x))
            return
        self._drag_from = part, self.start + event.x * self.frames_per_pixel, self.mix[index].clips[clip_index]
        self._moved = False
        self.redraw_soon()
        self.on_select()

    def _drag(self, event) -> None:
        if self._drag_from is None:
            return
        part, origin, clip = self._drag_from
        shift = round(self.start + event.x * self.frames_per_pixel - origin)
        if not self._moved and abs(shift) < self.px(3) * self.frames_per_pixel and self._lane_at(event.y) == self.selected[0]:
            return  # A click is not a move.
        self._moved = True
        reach = round(self.px(6) * self.frames_per_pixel)
        index, clip_index = self.selected
        if part == "body":
            offset = mixing.snap(self.mix, clip, clip.offset + shift, reach, (self.cursor,))
            target = max(0, min(len(self.mix) - 1, self._lane_at(event.y)))
            self._drag_mix, _place = mixing.move_clip(self.mix, index, clip_index, offset, target)
        else:
            first, last = clip.offset, clip.stop
            if part == "start":
                first += shift
            else:
                last += shift
            self._drag_mix = mixing.change_clip(self.mix, index, clip_index, clip.resized(first, last))
        self.redraw_soon()

    def _release(self, event) -> None:
        if self._drag_from is None:
            return
        part, _origin, _clip = self._drag_from
        self._drag(event)
        mix, moved = self._drag_mix, self._moved
        self._drag_from = self._drag_mix = None
        if not moved:
            self.set_cursor(self._frame(event.x))  # A plain click also marks where to play or split.
            return
        if mix is None or mix == self.mix:
            self.redraw_soon()
            return
        index, clip_index = self.selected
        if part == "body":
            target = max(0, min(len(mix) - 1, self._lane_at(event.y)))
            clip_index = clip_index if target == index else len(mix[target].clips) - 1
            index = target
        self.on_change(mix, (index, clip_index))

    # Drawing ------------------------------------------------------------------

    def redraw(self) -> None:
        canvas, heads = self.canvas, self.heads
        canvas.delete("all")
        heads.delete("all")
        if not self.mix:
            canvas.create_text(self.width / 2, canvas.winfo_height() / 2, fill=MUTED, font=self.text_font(13), justify="center",
                               width=self.width * .85,
                               text=tr("왼쪽 목록에서 음원을 두 번 눌러 트랙으로 추가하세요.\n조각을 끌어 위치를 맞추고, 양 끝을 끌어 길이를 조절합니다."))
            self.scrollbar.set(0, 1)
            self.show_bar(self.lanes_bar, False)
            return
        end = self.start + self.width * self.frames_per_pixel
        self.scrollbar.set(self.start / self.frames, min(1, end / self.frames))
        total = max(1, len(self.mix) * self.px(_LANE))
        self.lanes_bar.set(self.top / total, min(1, (self.top + self._room) / total))
        self.show_bar(self.lanes_bar, total > self._room)
        sounding = {track.key for track in mixing.audible(self.shown)}
        for index, track in enumerate(self.shown):
            top, bottom = self._lane(index)
            if bottom < self.px(24) or top > canvas.winfo_height():
                continue
            chosen = index == self.selected[0]
            canvas.create_rectangle(0, top, self.width, bottom - 1, width=0, fill="#eef3fb" if chosen else "#f8fafd")
            canvas.create_line(0, bottom - 1, self.width, bottom - 1, fill="#c5d0e0")
            for clip_index, clip in enumerate(track.clips):
                self._draw_clip(track, clip, top, bottom, track.key in sounding,
                                chosen and clip_index == self.selected[1] and self._drag_mix is None)
            self._draw_head(track, top, bottom, chosen)
        self._draw_ruler(end)
        heads.create_rectangle(0, 0, self.px(_HEAD), self.px(24), fill=BACKGROUND, width=0)
        x = self._x(self.cursor)
        canvas.create_line(x, self.px(16), x, canvas.winfo_height(), fill=TEXT, width=max(1, self.px(1)))
        canvas.create_line(0, 0, 0, 0, fill="#dc2626", width=max(1, self.px(1.5)), tags="playhead")
        self._draw_playhead()

    def _draw_head(self, track: Track, top: float, bottom: float, chosen: bool) -> None:
        heads, bold, small = self.heads, self.text_font(12, "bold"), self.text_font(11, "bold")
        width = self.px(_HEAD)
        heads.create_rectangle(0, top, width - 1, bottom - 1, fill=CATEGORY_TINTS[track.category],
                               outline=ACCENT if chosen else "#c5d0e0", width=self.px(2) if chosen else 1)
        heads.create_text(self.px(8), top + self.px(20), anchor="w", fill=TEXT, font=bold,
                          text=shorten(track.name, bold, width - self.px(16)))
        for left, text, on, color in ((8, "M", track.muted, "#b91c1c"), (40, "S", track.solo, "#15803d")):
            heads.create_rectangle(self.px(left), top + self.px(42), self.px(left + 26), top + self.px(64), width=0,
                                   fill=color if on else "#dbe4f1")
            heads.create_text(self.px(left + 13), top + self.px(53), text=text, font=small, fill="white" if on else TEXT)
        heads.create_text(width - self.px(8), top + self.px(53), anchor="e", fill=MUTED, font=small, text=f"{track.volume:g}%")

    def _draw_clip(self, track: Track, clip: Clip, top: float, bottom: float, sounding: bool, chosen: bool) -> None:
        canvas = self.canvas
        left, right = self._x(clip.offset), self._x(clip.stop)
        if right < 0 or left > self.width:
            return
        gap = self.px(5)
        color = CATEGORY_WAVES[track.category] if sounding else "#b4c1d4"
        canvas.create_rectangle(left, top + gap, right, bottom - gap, fill="white",
                                outline=ACCENT if chosen else color, width=self.px(2) if chosen else 1)
        first = max(0, int(-left))
        count = min(round(right - left), self.width + int(max(0, -left))) - first
        if count >= 2:
            middle, half = (top + bottom) / 2, (bottom - top) / 2 - gap - self.px(3)
            values = self._outline(clip, first * self.frames_per_pixel, count)
            scale = track.volume / 100 * half
            origin = left + first
            points = [v for x, (_low, high) in enumerate(values) for v in (origin + x, middle - min(half, high * scale))]
            points += [v for x in range(len(values) - 1, -1, -1)
                       for v in (origin + x, middle - max(-half, values[x][0] * scale))]
            if len(points) >= 8:
                canvas.create_polygon(points, fill=color, outline=color)
        for corner, edge, fade in ((left, 1, clip.fade_in), (right, -1, clip.fade_out)):
            if fade:
                canvas.create_line(corner, bottom - gap, corner + edge * fade / self.frames_per_pixel, top + gap,
                                   fill=CATEGORY_COLORS[track.category] if track.category else TEXT, width=max(1, self.px(1)))

    def _outline(self, clip: Clip, start: float, count: int) -> list[tuple[float, float]]:
        """Both channels in one shape; kept, since a drag draws the same clip again and again."""
        key = clip.source, clip.start, clip.end, clip.fade_in, clip.fade_out, start, count, self.frames_per_pixel
        if key not in self._outlines:
            lanes = wave.outline(clip.source.pcm, clip.source.peaks, clip.timeline, start, self.frames_per_pixel, count)
            self._outlines[key] = [(min(value[0] for value in column), max(value[1] for value in column))
                                   for column in zip(*lanes)]
        return self._outlines[key]

    def forget(self) -> None:
        """Drop shapes that would keep closed audio alive."""
        self._outlines.clear()


class MixPanel(ctk.CTkFrame):
    """Several recordings on one time axis; the originals are only read."""

    def __init__(self, parent, workspace, player_factory) -> None:
        super().__init__(parent, fg_color="transparent")
        self.workspace = workspace
        self._player = player_factory()
        self._saved: Mix = ()
        self._undo: list[tuple[Mix, tuple[int, int | None]]] = []
        self._redo: list[tuple[Mix, tuple[int, int | None]]] = []
        self._sources: set[wave.Source] = set()
        self._cache: Path | None = None
        self._rendered: tuple[Mix, Path] | None = None
        self.columnconfigure(1, weight=1)
        self.rowconfigure(0, weight=1)
        side = ctk.CTkFrame(self, fg_color="transparent", width=250)
        side.grid(row=0, column=0, sticky="ns", padx=(0, 8))
        side.grid_propagate(False)
        side.columnconfigure(0, weight=1)
        side.rowconfigure(0, weight=1)
        self.table = CueTable(side, on_select=self._choose, on_tag=workspace.tag)
        self.table.grid(row=0, column=0, sticky="nsew")
        self.table.canvas.bind("<Double-Button-1>", self._add_clicked, add="+")
        self.add_button = button(side, text=tr("＋ 선택한 음원 추가"), accent=True, compact=True, command=self.add_selected)
        self.cut_button = button(side, text=tr("＋ 컷 편집 중인 음원 추가"), compact=True, command=self.add_cut)
        self.file_button = button(side, text=tr("＋ 다른 파일 추가…"), compact=True, command=self.add_files)
        for row, control in enumerate((self.add_button, self.cut_button, self.file_button), start=1):
            control.grid(row=row, column=0, sticky="ew", pady=(5, 0))
        self._build_editor()

    def _build_editor(self) -> None:
        panel = ctk.CTkFrame(self, fg_color="white", corner_radius=8)
        panel.grid(row=0, column=1, sticky="nsew")
        panel.columnconfigure(0, weight=1)
        panel.rowconfigure(1, weight=1)
        title = ctk.CTkFrame(panel, fg_color="transparent")
        title.grid(row=0, column=0, sticky="ew", padx=12, pady=(8, 2))
        title.columnconfigure(0, weight=1)
        self.title_var = tk.StringVar(self)
        label(title, textvariable=self.title_var, size=15, bold=True).grid(row=0, column=0, sticky="ew")
        self.view = MixView(panel, on_select=self._selection_changed, on_change=self._apply)
        self.view.grid(row=1, column=0, sticky="nsew", padx=8)
        self._mix_buttons = []
        for column, (text, width, command) in enumerate((
                ("－", 30, lambda: self.view.zoom(1 / 1.6)), ("＋", 30, lambda: self.view.zoom(1.6)),
                (tr("전체 보기"), 70, self.view.fit)), start=1):
            control = button(title, text=text, compact=True, width=width, command=command)
            control.grid(row=0, column=column, padx=(4, 0))
            self._mix_buttons.append(control)

        transport = ctk.CTkFrame(panel, fg_color="transparent")
        transport.grid(row=2, column=0, sticky="ew", padx=12, pady=(4, 2))
        self.play_button = button(transport, text=tr("▶ 재생"), accent=True, compact=True, command=self.toggle)
        self.play_button.pack(side="left")
        self.time_var = tk.StringVar(self, format_position(0))
        label(transport, textvariable=self.time_var, size=14, bold=True, width=84).pack(side="left", padx=10)
        label(transport, text=tr("트랙 볼륨 (%)"), muted=True, size=12).pack(side="left", padx=(6, 4))
        self.volume_slider = ctk.CTkSlider(transport, from_=0, to=mixing.MAX_VOLUME, number_of_steps=mixing.MAX_VOLUME, width=130,
                                           height=16, command=lambda value: self.volume_var.set(f"{value:.0f}"))
        self.volume_slider.bind("<ButtonRelease-1>", self._volume_chosen, add="+")
        self.volume_slider.pack(side="left")
        self.volume_var = tk.StringVar(self, "100")
        self.volume_entry = self._entry(transport, self.volume_var, self._volume_chosen, 48)
        self.volume_entry.pack(side="left", padx=(4, 0))
        self.redo_button = button(transport, text=tr("다시 실행"), compact=True, width=60, command=self.redo)
        self.redo_button.pack(side="right")
        self.undo_button = button(transport, text=tr("실행 취소"), compact=True, width=60, command=self.undo)
        self.undo_button.pack(side="right", padx=4)

        clip = ctk.CTkFrame(panel, fg_color="transparent")
        clip.grid(row=3, column=0, sticky="ew", padx=12, pady=2)
        self._clip_vars = {}
        self._clip_controls = []
        for key, text in (("offset", tr("조각 시작")), ("fade_in", tr("페이드 인 (초)")), ("fade_out", tr("페이드 아웃 (초)"))):
            label(clip, text=text, muted=True, size=12).pack(side="left", padx=(0, 4))
            self._clip_vars[key] = tk.StringVar(self)
            entry = self._entry(clip, self._clip_vars[key], self._clip_typed, 76 if key == "offset" else 44)
            entry.pack(side="left", padx=(0, 8))
            self._clip_controls.append(entry)
        self.delete_track_button = button(clip, text=tr("트랙 삭제"), compact=True, width=56, command=self.delete_track)
        self.delete_track_button.pack(side="right")
        for text, command in ((tr("조각 삭제"), self.delete), (tr("복제"), self.duplicate), (tr("나누기"), self.split)):
            control = button(clip, text=text, compact=True, width=46, command=command)
            control.pack(side="right", padx=(0, 4))
            self._clip_controls.append(control)

        saving = ctk.CTkFrame(panel, fg_color="transparent")
        saving.grid(row=4, column=0, sticky="ew", padx=12, pady=(4, 10))
        saving.columnconfigure(0, weight=1)
        hint = label(saving, muted=True, size=12, justify="left", wraplength=420,
                     text=tr("조각 드래그: 이동 · 양 끝 드래그: 길이 · 클릭: 재생 위치 · S: 나누기 · Ctrl+D: 복제 · Delete: 삭제 · Ctrl+휠: 확대"))
        hint.grid(row=0, column=0, sticky="ew")
        saving.bind("<Configure>", lambda event: hint.configure(
            wraplength=max(160, event.width / self._get_widget_scaling() - 190)), add="+")
        self.save_button = button(saving, text=tr("새 MP3로 저장"), accent=True, width=150, command=self.save)
        self.save_button.grid(row=0, column=1, padx=(8, 0))
        self._show_title()

    def _entry(self, parent, variable: tk.StringVar, command, width: int) -> ctk.CTkEntry:
        entry = ctk.CTkEntry(parent, textvariable=variable, width=width, height=28, font=font(12))
        entry.bind("<Return>", command)
        entry.bind("<FocusOut>", command)
        return entry

    # State --------------------------------------------------------------------

    @property
    def mix(self) -> Mix:
        return self.view.mix

    @property
    def has_unsaved(self) -> bool:
        return bool(self.mix) and self.mix != self._saved

    @property
    def playing(self) -> bool:
        return self._player.path is not None

    def _track(self) -> Track | None:
        index = self.view.selected[0]
        return self.mix[index] if 0 <= index < len(self.mix) else None

    def _clip(self) -> Clip | None:
        track, index = self._track(), self.view.selected[1]
        return track.clips[index] if track is not None and index is not None and index < len(track.clips) else None

    def show_tracks(self) -> None:
        self.table.show(self.workspace.rows(), tr("음원 파일이 없습니다.") if self.workspace.folder else tr("공연 음향 폴더를 선택하세요."))
        if self.table.selected not in self.workspace.tracks:
            self.table.select(None)

    def _show_title(self) -> None:
        clips = sum(len(track.clips) for track in self.mix)
        text = tr("트랙 {tracks}개 · 조각 {clips}개 · {time}", tracks=len(self.mix), clips=clips,
                  time=format_position(mixing.length(self.mix) / RATE)) if self.mix else tr("합칠 음원을 추가하세요.")
        self.title_var.set(text + (" *" if self.has_unsaved else ""))

    def _selection_changed(self) -> None:
        track, clip = self._track(), self._clip()
        self.volume_var.set(f"{track.volume:g}" if track is not None else "100")
        self.volume_slider.set(track.volume if track is not None else 100)
        for key, variable in self._clip_vars.items():
            value = getattr(clip, key) / RATE if clip is not None else 0
            variable.set("" if clip is None else format_position(value) if key == "offset" else f"{round(value, 2):g}")
        if not self.playing:
            self.time_var.set(format_position(self.view.cursor / RATE))
        self.update_controls()

    def update_controls(self) -> None:
        idle = not self.workspace.busy
        ready = idle and bool(self.mix)

        def allow(controls, condition: bool) -> None:
            for control in controls:
                control.configure(state="normal" if condition else "disabled")

        allow([self.play_button, self.save_button, *self._mix_buttons], ready and mixing.length(self.mix) > 0)
        allow([self.volume_slider, self.volume_entry, self.delete_track_button], ready and self._track() is not None)
        allow(self._clip_controls, ready and self._clip() is not None)
        allow([self.undo_button], idle and bool(self._undo))
        allow([self.redo_button], idle and bool(self._redo))
        free = not self.workspace.working
        allow([self.add_button], free and self.table.selected is not None)
        allow([self.cut_button], free and self.workspace.cut.recording is not None)
        allow([self.file_button], free)
        self.play_button.configure(text=tr("■ 정지") if self.playing else tr("▶ 재생"))

    def _apply(self, mix: Mix, selected: tuple[int, int | None]) -> None:
        if self.workspace.busy:
            self.view.show(self.mix, self.view.selected)
            return
        self._undo.append((self.mix, self.view.selected))
        self._redo.clear()
        self._show(mix, selected)
        self._release_sources()

    def _show(self, mix: Mix, selected: tuple[int, int | None]) -> None:
        self.stop()
        index = max(0, min(selected[0], len(mix) - 1))
        self.view.show(mix, (index, selected[1]))
        self._show_title()
        self._selection_changed()

    def undo(self) -> None:
        self._travel(self._undo, self._redo)

    def redo(self) -> None:
        self._travel(self._redo, self._undo)

    def _travel(self, source: list, target: list) -> None:
        if source and not self.workspace.busy:
            target.append((self.mix, self.view.selected))
            self._show(*source.pop())

    def _release_sources(self) -> None:
        used = {clip.source for mix in (self.mix, *(mix for mix, _selected in (*self._undo, *self._redo)))
                for track in mix for clip in track.clips}
        if self._sources - used:
            self.view.forget()
        for source in self._sources - used:
            source.close()
        self._sources &= used

    # Adding -------------------------------------------------------------------

    def _temporary(self) -> Path:
        if self._cache is None:
            self._cache = scene_cache.new_directory()
        return self._cache / f"{uuid.uuid4().hex}.wav"

    def _choose(self, path: Path) -> None:
        self.table.select(path)
        self.update_controls()

    def _add_clicked(self, event) -> None:
        found = self.table._line_at(event)
        if found is not None and found[0] is not None and event.x >= self.table.px(58):
            self.add([found[0].path])

    def add_selected(self) -> None:
        if self.table.selected is not None:
            self.add([self.table.selected])

    def add_files(self) -> None:
        chosen = filedialog.askopenfilenames(parent=self.winfo_toplevel(), title=tr("트랙으로 추가할 파일"), filetypes=[
            (tr("음원 / 영상 파일"), "*.wav *.mp3 *.m4a *.aac *.flac *.ogg *.opus *.wma *.aiff *.aif *.mp4 *.mkv *.webm *.mov"),
            (tr("모든 파일"), "*.*")])
        if chosen:
            self.add([Path(path) for path in chosen])

    def add(self, paths: list[Path]) -> None:
        """Decode recordings and put each on a new track at the cursor."""
        if self.workspace.working:
            self.workspace.status_var.set(tr("진행 중인 작업을 완료하거나 취소한 뒤 다시 시도하세요."))
            return
        jobs = [(path.stem, self.workspace.categories.get(path, guess_category(path)), path, self._temporary()) for path in paths]
        self._load(jobs, lambda path, output, runner: wave.decode(path, output, runner, rate=RATE, channels=2))

    def add_cut(self) -> None:
        """Bring the cut page's sound here: its selection, or all of it, as edited."""
        cut = self.workspace.cut
        if cut.recording is None or self.workspace.working:
            return
        first, last = cut.view.selection
        timeline = wave.crop(cut.timeline, first, last) if last > first else cut.timeline
        pcm, path, middle = cut.recording.pcm, cut.recording.path, self._temporary()

        def decode(_path, output, runner) -> None:
            try:
                wave.write_wav(pcm, timeline, middle, runner)
                wave.decode(middle, output, runner, rate=RATE, channels=2)
            finally:
                middle.unlink(missing_ok=True)

        self._load([(path.stem, self.workspace.categories.get(path), path, self._temporary())], decode)

    def _load(self, jobs: list[tuple], decode) -> None:
        self.stop()

        def work(runner) -> list[tuple[str, str | None, wave.Source]]:
            loaded = []
            try:
                for name, category, path, output in jobs:
                    try:
                        decode(path, output, runner)
                    except BaseException:
                        output.unlink(missing_ok=True)
                        raise
                    loaded.append((name, category, wave.Source.open(output, runner)))
            except BaseException:
                discard(loaded)
                raise
            return loaded

        def done(loaded) -> None:
            tracks = tuple(Track(name, category, (Clip(source, 0, source.pcm.frames, self.view.cursor),))
                           for name, category, source in loaded)
            self._sources.update(source for _name, _category, source in loaded)
            self._apply(self.mix + tracks, (len(self.mix) + len(tracks) - 1, 0))

        def discard(loaded) -> None:
            for _name, _category, source in loaded:
                source.close()

        self.workspace.start(work, done, tr("트랙을 불러오는 중… {name}", name=jobs[0][0]), discard=discard)

    # Editing ------------------------------------------------------------------

    def _volume_chosen(self, _event=None) -> str | None:
        track = self._track()
        if track is None:
            return None
        try:
            volume = bounded_number(self.volume_var.get(), tr("트랙 볼륨 (%)"), 0, mixing.MAX_VOLUME)
        except AppError as exc:
            self.workspace.status_var.set(str(exc))
            self._selection_changed()
            return "break"
        if volume != track.volume:
            self._apply(mixing.change_track(self.mix, self.view.selected[0], volume=volume), self.view.selected)
        return "break"

    def _clip_typed(self, _event=None) -> str | None:
        clip = self._clip()
        if clip is None:
            return None
        try:
            offset, fade_in, fade_out = (round(parse_position(self._clip_vars[key].get()) * RATE)
                                         for key in ("offset", "fade_in", "fade_out"))
        except AppError as exc:
            self.workspace.status_var.set(str(exc))
            self._selection_changed()
            return "break"
        # Fields are rounded for display: a field left alone must not move the clip.
        same = lambda typed, value, digits: abs(typed - value) <= RATE * 10 ** -digits / 2 + 1
        changed = replace(clip, offset=clip.offset if same(offset, clip.offset, 3) else offset).faded(
            clip.fade_in if same(fade_in, clip.fade_in, 2) else fade_in, clip.fade_out if same(fade_out, clip.fade_out, 2) else fade_out)
        if changed != clip:
            self._apply(mixing.change_clip(self.mix, *self.view.selected, changed), self.view.selected)
        else:
            self._selection_changed()
        return "break"

    def split(self) -> None:
        clip = self._clip()
        if clip is None:
            return
        parts = mixing.split(clip, self.view.cursor)
        if len(parts) == 1:
            self.workspace.status_var.set(tr("조각 안에서 나눌 위치를 먼저 클릭하세요."))
            return
        index, clip_index = self.view.selected
        self._apply(mixing.change_clip(self.mix, index, clip_index, *parts), (index, clip_index + 1))

    def duplicate(self) -> None:
        """Repeat the clip right after itself on the same track."""
        clip = self._clip()
        if clip is not None:
            index, clip_index = self.view.selected
            self._apply(mixing.change_clip(self.mix, index, clip_index, clip, replace(clip, offset=clip.stop)), (index, clip_index + 1))

    def delete(self) -> None:
        if self._clip() is not None:
            index, clip_index = self.view.selected
            self._apply(mixing.change_clip(self.mix, index, clip_index), (index, None))

    def delete_track(self) -> None:
        if self._track() is not None:
            index = self.view.selected[0]
            self._apply(self.mix[:index] + self.mix[index + 1:], (index, None))

    def key(self, event) -> str | None:
        if not self.mix and not self._undo:
            return None
        commands = {90: self.undo, 89: self.redo, 83: self.save, 68: self.duplicate} if event.state & 0x4 else {
            32: self.toggle, 46: self.delete, 83: self.split, 36: lambda: self.view.set_cursor(0),
            35: lambda: self.view.set_cursor(mixing.length(self.mix))}
        command = commands.get(event.keycode)
        if command is None:
            return None
        command()
        return "break"

    # Playback and saving --------------------------------------------------------

    def toggle(self) -> None:
        if self.playing:
            self.stop()
        else:
            self.play()

    def play(self) -> None:
        if self.workspace.busy or not mixing.length(self.mix):
            return
        if self._rendered is not None and self._rendered[0] == self.mix:
            self._play_file(self._rendered[1])
            return
        self._forget_render()
        mix, output = self.mix, self._temporary()

        def done(path: Path) -> None:
            self._rendered = mix, path
            if self.mix == mix:
                self._play_file(path)

        self.workspace.start(lambda runner: mixing.render(mix, output, runner), done, tr("트랙을 합쳐 재생할 준비를 하는 중…"),
                             discard=lambda path: path.unlink(missing_ok=True))

    def _play_file(self, path: Path) -> None:
        try:
            self._player.open(path)
            start = self.view.cursor if self.view.cursor < mixing.length(self.mix) else 0
            self._player.seek(start / RATE)
            self._player.play()
        except AppError as exc:
            self._player.close()
            self.workspace.on_error(str(exc))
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
        self.view.set_playhead(round(position * RATE))

    def stop(self) -> None:
        if self.playing:
            self._player.close()
            self.view.set_playhead(None)
            self._selection_changed()

    def _forget_render(self) -> None:
        if self._rendered is not None:
            try:
                self._rendered[1].unlink(missing_ok=True)
            except OSError:
                pass  # Removed with the session folder.
            self._rendered = None

    def save(self) -> None:
        if self.workspace.busy or not mixing.length(self.mix):
            return
        self.stop()
        folder = self.workspace.folder
        chosen = filedialog.asksaveasfilename(
            parent=self.winfo_toplevel(), title=tr("새 MP3로 저장"), initialdir=str(folder) if folder else None,
            initialfile=tr("{name}_합본.mp3", name=self.mix[0].name), defaultextension=".mp3", filetypes=[(tr("MP3 음원"), "*.mp3")])
        if not chosen:
            return
        destination = Path(chosen)
        if destination.suffix.lower() != ".mp3":
            destination = destination.with_name(destination.name + ".mp3")
        mix, rendered, partial = self.mix, self._temporary(), destination.with_name(f".{uuid.uuid4().hex}.mp3")

        def work(runner) -> Path:
            try:
                mixing.render(mix, rendered, runner)
                runner.progress_duration = mixing.length(mix) / RATE
                runner.run(backend.mp3_command(rendered, partial, overwrite=True))
                if not partial.is_file() or not partial.stat().st_size:
                    raise AppError(tr("FFmpeg가 MP3 결과 파일을 만들지 못했습니다."))
                runner.check_cancelled()
                partial.replace(destination)
            finally:
                rendered.unlink(missing_ok=True)
                partial.unlink(missing_ok=True)
            return destination

        def done(path: Path) -> None:
            self._saved = mix
            self._show_title()
            self.workspace.reload()
            self.workspace.status_var.set(tr("저장 완료 · {name}", name=path.name))

        self.workspace.start(work, done, tr("MP3로 저장하는 중…"), critical=True)

    def close(self) -> None:
        self._player.close()
        self.view.forget()
        for source in self._sources:
            source.close()
        self._sources.clear()
        if self._cache is not None:
            scene_cache.clear(self._cache)
