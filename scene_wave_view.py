"""Canvas widgets of the editor: a zoomable waveform and a light cue table.

Both draw plain Tk canvas items. A show can hold hundreds of cues, and a widget
per cell would make every change of folder noticeably slow.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
import re
import tkinter as tk
from tkinter import font as tkfont

import customtkinter as ctk

from backend import AppError
from i18n import tr
import scene_waveform as wave
from ui_theme import (ACCENT, BACKGROUND, CATEGORY_COLORS, CATEGORY_LABELS, CATEGORY_TINTS, CATEGORY_WAVES,
                      FONT_FAMILY, MUTED, TEXT, ask_category)


_SELECTION = "#d5dfee"
_GRID = "#e3e9f2"
_STEPS = (.001, .002, .005, .01, .02, .05, .1, .2, .5, 1, 2, 5, 10, 15, 30, 60, 120, 300, 600, 1800, 3600)


def format_position(seconds: float, digits: int = 3) -> str:
    """``m:ss.mmm``, rounded once so that 59.9996 s does not become 0:60.000."""
    ticks = round(max(0.0, seconds) * 10 ** digits)
    whole, fraction = divmod(ticks, 10 ** digits)
    text = f"{whole // 60}:{whole % 60:02d}"
    return f"{text}.{fraction:0{digits}d}" if digits else text


def parse_position(text: str) -> float:
    """Read ``83.5``, ``1:23.5`` or ``1:02:03`` as seconds."""
    match = re.fullmatch(r"\s*(?:(?:(\d+):)?(\d+):)?(\d+(?:\.\d*)?|\.\d+)\s*", text)
    if not match:
        raise AppError(tr("시간은 분:초 또는 초로 입력하세요. (예: 1:23.5)"))
    hours, minutes, seconds = (float(part or 0) for part in match.groups())
    return hours * 3600 + minutes * 60 + seconds


def shorten(text: str, font: tkfont.Font, width: float) -> str:
    """Fit a cue name in a cell; keep its beginning, which holds the number."""
    if font.measure(text) <= width:
        return text
    low, high = 0, len(text)
    while low < high:
        middle = (low + high + 1) // 2
        if font.measure(text[:middle] + "…") <= width:
            low = middle
        else:
            high = middle - 1
    return text[:low] + "…" if low else ""


def draw_overview(canvas: tk.Canvas, shape: Sequence[float], gain: float, box: tuple[float, float, float, float],
                  color: str) -> None:
    """Draw a small waveform on a fixed full-scale height, so that rows compare directly."""
    left, top, right, bottom = box
    middle, half, width = (top + bottom) / 2, (bottom - top) / 2, int(right - left)
    canvas.create_rectangle(left, top, right, bottom, fill="white", outline=_GRID)
    if not shape or width < 2:
        return
    count = len(shape)
    heights = [min(1.0, gain * max(shape[x * count // width:max(x * count // width + 1, (x + 1) * count // width)])) * half
               for x in range(width)]
    points = [value for x, height in enumerate(heights) for value in (left + x, middle - height)]
    points += [value for x in range(width - 1, -1, -1) for value in (left + x, middle + heights[x])]
    canvas.create_polygon(points, fill=color, outline=color)


class _Scaled(ctk.CTkFrame):
    """A frame whose raw canvas follows CustomTkinter's display scaling."""

    def __init__(self, parent, **kwargs) -> None:
        super().__init__(parent, **kwargs)
        self._redraw_id = None

    def px(self, value: float) -> int:
        return round(value * self._get_widget_scaling())

    def text_font(self, size: int = 12, weight: str = "normal") -> tkfont.Font:
        return tkfont.Font(root=self, family=FONT_FAMILY, size=-self.px(size), weight=weight)

    def redraw_soon(self, _event=None) -> None:
        """Combine a burst of resize or zoom events into one drawing."""
        if self._redraw_id is None:
            self._redraw_id = self.after_idle(self._redraw_now)

    def _redraw_now(self) -> None:
        self._redraw_id = None
        self.redraw()

    def show_bar(self, bar: ctk.CTkScrollbar, needed: bool) -> None:
        """Blend an unneeded scrollbar into the background.

        Taking it out of the grid while its page is being mapped can leave it on screen.
        """
        color = "#b4c1d4" if needed else "white"
        if bar.cget("button_color") != color:
            bar.configure(button_color=color, button_hover_color="#8fa0b8" if needed else "white")

    def redraw(self) -> None:
        raise NotImplementedError

    def destroy(self) -> None:
        if self._redraw_id is not None:
            self.after_cancel(self._redraw_id)
            self._redraw_id = None
        super().destroy()


class TimeView(_Scaled):
    """A canvas along a time axis: ruler, zoom, scrolling and playhead, in frames.

    A subclass provides ``frames`` and ``rate``, places the canvas and draws.
    """

    CLOSEST = .5  # Frames per pixel at the highest zoom.

    def __init__(self, parent, **kwargs) -> None:
        super().__init__(parent, fg_color="white", corner_radius=8, **kwargs)
        self.playhead: int | None = None
        self.start = 0.0
        self.frames_per_pixel = 1.0
        self._fitted = True
        self.canvas = tk.Canvas(self, background="white", highlightthickness=0, takefocus=True, height=self.px(180))
        self.scrollbar = ctk.CTkScrollbar(self, orientation="horizontal", command=self._scroll, height=14)
        self.canvas.bind("<Configure>", self._resized)
        self.canvas.bind("<ButtonPress-1>", self._press)
        self.canvas.bind("<B1-Motion>", self._drag)
        self.canvas.bind("<ButtonRelease-1>", self._release)
        self.canvas.bind("<Motion>", self._hover)
        self.canvas.bind("<MouseWheel>", self._wheel)

    @property
    def frames(self) -> int:
        raise NotImplementedError

    @property
    def rate(self) -> int:
        raise NotImplementedError

    @property
    def cursor_frame(self) -> int:
        """Where zooming with the buttons is centred."""
        return 0

    @property
    def width(self) -> int:
        return max(1, self.canvas.winfo_width())

    @property
    def _dragging(self) -> bool:
        return False

    def _press(self, event) -> None: ...

    def _drag(self, event) -> None: ...

    def _release(self, event) -> None: ...

    def _hover(self, event) -> None: ...

    def set_playhead(self, frame: int | None) -> None:
        self.playhead = frame
        if frame is not None and not self._dragging:
            # Turn the page when playback leaves the visible part.
            if not self.start <= frame <= self.start + self.width * self.frames_per_pixel:
                self._move_to(frame)
        self._draw_playhead()

    # View ---------------------------------------------------------------------

    def fit(self) -> None:
        self.start, self._fitted = 0.0, True
        self.frames_per_pixel = max(self.CLOSEST, self.frames / self.width)
        self.redraw_soon()

    def zoom(self, factor: float, x: float | None = None) -> None:
        """Zoom around a pixel, the cursor in view, or the middle of the view."""
        if not self.frames:
            return
        if x is None:
            x = self._x(self.cursor_frame)
            if not 0 <= x <= self.width:
                x = self.width / 2
        frame = self.start + x * self.frames_per_pixel
        widest = max(self.CLOSEST, self.frames / self.width)
        self.frames_per_pixel = max(self.CLOSEST, min(widest, self.frames_per_pixel / factor))
        self._fitted = self.frames_per_pixel >= widest
        self._move_to(frame - x * self.frames_per_pixel)

    def _move_to(self, start: float) -> None:
        self.start = max(0.0, min(start, self.frames - self.width * self.frames_per_pixel))
        self.redraw_soon()

    def _scroll(self, action: str, value: str, unit: str = "units") -> None:
        if action == "moveto":
            self._move_to(float(value) * self.frames)
        else:
            step = self.width * self.frames_per_pixel * (.9 if unit == "pages" else .1)
            self._move_to(self.start + float(value) * step)

    def _wheel(self, event) -> str:
        turns = event.delta / 120
        if event.state & 0x4:  # Control
            self.zoom(1.25 ** turns, event.x)
        else:
            self._move_to(self.start - turns * self.width * self.frames_per_pixel * .1)
        return "break"

    def _resized(self, _event) -> None:
        if self._fitted:
            self.fit()
        else:
            self._move_to(self.start)

    def _x(self, frame: float) -> float:
        return (frame - self.start) / self.frames_per_pixel

    def _clamp(self, frame: float) -> int:
        return max(0, min(self.frames, round(frame)))

    def _frame(self, x: float) -> int:
        return self._clamp(self.start + x * self.frames_per_pixel)

    def _draw_ruler(self, end: float) -> None:
        rate, height, text = self.rate, self.px(24), self.text_font(11)
        step = next((s for s in _STEPS if s * rate / self.frames_per_pixel >= self.px(84)), _STEPS[-1])
        digits = 0 if step >= 1 else 1 if step >= .1 else 2 if step >= .01 else 3
        self.canvas.create_rectangle(0, 0, self.width, height, fill=BACKGROUND, width=0)
        index = int(self.start / rate / step)
        while index * step * rate <= min(end, self.frames):
            x = self._x(index * step * rate)
            if x >= -1:
                self.canvas.create_line(x, height * .55, x, height, fill=MUTED)
                self.canvas.create_text(x + self.px(4), height / 2, anchor="w", fill=MUTED, font=text,
                                        text=format_position(index * step, digits))
            index += 1

    def _draw_playhead(self) -> None:
        if not self.canvas.find_withtag("playhead"):
            return
        x = -10 if self.playhead is None else self._x(self.playhead)
        self.canvas.coords("playhead", x, 0, x, self.canvas.winfo_height())


class WaveView(TimeView):
    """Waveform with a time ruler, selection, zoom and playhead, in source frames."""

    def __init__(self, parent, *, on_select: Callable[[], None]) -> None:
        super().__init__(parent)
        self.on_select = on_select
        self.pcm: wave.PcmFile | None = None
        self.peaks: wave.Peaks | None = None
        self.timeline: wave.Timeline = ()
        self.category: str | None = None
        self.selection = (0, 0)
        self._message = ""
        self._anchor: int | None = None
        self.columnconfigure(0, weight=1)
        self.rowconfigure(0, weight=1)
        self.canvas.grid(row=0, column=0, sticky="nsew", padx=6, pady=(6, 0))
        self.scrollbar.grid(row=1, column=0, sticky="ew", padx=6, pady=(0, 4))
        self.canvas.bind("<Double-Button-1>", self._select_piece)

    # Contents -----------------------------------------------------------------

    def show(self, pcm: wave.PcmFile, peaks: wave.Peaks, timeline: wave.Timeline, category: str | None) -> None:
        self.pcm, self.peaks, self.timeline, self.category = pcm, peaks, timeline, category
        self.selection, self.playhead, self._message = (0, 0), None, ""
        self.fit()

    def clear(self, message: str = "") -> None:
        self.pcm = self.peaks = self.playhead = None
        self.timeline, self.selection, self._message = (), (0, 0), message
        self.redraw_soon()

    def set_timeline(self, timeline: wave.Timeline, selection: tuple[int, int]) -> None:
        self.timeline, self.selection, self.playhead = timeline, selection, None
        if self._fitted:
            self.fit()
        else:
            self._move_to(self.start)

    def set_selection(self, first: int, last: int) -> None:
        first, last = sorted((self._clamp(first), self._clamp(last)))
        self.selection = (first, last)
        self._draw_selection()
        self.on_select()

    @property
    def frames(self) -> int:
        return wave.length(self.timeline)

    @property
    def rate(self) -> int:
        return self.pcm.rate

    @property
    def cursor_frame(self) -> int:
        return self.selection[0]

    @property
    def _dragging(self) -> bool:
        return self._anchor is not None

    def zoom_to_selection(self) -> None:
        first, last = self.selection
        if last > first:
            self._fitted = False
            self.frames_per_pixel = max(self.CLOSEST, (last - first) * 1.1 / self.width)
            self._move_to(first - (last - first) * .05)

    # Selection ----------------------------------------------------------------

    def _edge_at(self, x: float) -> int | None:
        """The index of the selection edge under the pointer, if there is one."""
        if self.selection[0] == self.selection[1]:
            return None
        distances = [abs(self._x(frame) - x) for frame in self.selection]
        nearest = distances.index(min(distances))
        return nearest if distances[nearest] <= self.px(5) else None

    def _hover(self, event) -> None:
        self.canvas.configure(cursor="sb_h_double_arrow" if self._edge_at(event.x) is not None else "")

    def _press(self, event) -> None:
        self.canvas.focus_set()
        if self.pcm is None:
            return
        frame, edge = self._frame(event.x), self._edge_at(event.x)
        if edge is not None:
            self._anchor = self.selection[1 - edge]
        elif event.state & 0x1:  # Shift extends from the farther edge.
            first, last = self.selection
            self._anchor = first if abs(frame - first) >= abs(frame - last) else last
        else:
            self._anchor = frame
        self.set_selection(self._anchor, frame)

    def _drag(self, event) -> None:
        if self._anchor is None:
            return
        if event.x < 0 or event.x > self.width:
            overshoot = event.x if event.x < 0 else event.x - self.width
            self._move_to(self.start + overshoot * self.frames_per_pixel)
        self.set_selection(self._anchor, self._frame(max(0, min(self.width, event.x))))

    def _release(self, _event) -> None:
        self._anchor = None

    def _select_piece(self, event) -> None:
        """Select the part between two cut marks, or everything."""
        if self.pcm is None:
            return
        frame = self._frame(event.x)
        marks = [0, *wave.joins(self.timeline), self.frames]
        self._anchor = None
        self.set_selection(max((m for m in marks if m <= frame), default=0),
                           min((m for m in marks if m > frame), default=self.frames))

    # Drawing ------------------------------------------------------------------

    def _lanes(self) -> list[tuple[float, float]]:
        top, bottom = self.px(24), self.canvas.winfo_height() - 1
        count = self.pcm.channels if self.pcm is not None else 1
        height = (bottom - top) / count
        return [(top + index * height, top + (index + 1) * height) for index in range(count)]

    def redraw(self) -> None:
        canvas = self.canvas
        canvas.delete("all")
        if self.pcm is None or not self.frames:
            canvas.create_text(self.width / 2, canvas.winfo_height() / 2, text=self._message, fill=MUTED,
                               font=self.text_font(13), width=self.width * .85, justify="center")
            self.scrollbar.set(0, 1)
            return
        end = self.start + self.width * self.frames_per_pixel
        self.scrollbar.set(self.start / self.frames, min(1, end / self.frames))
        canvas.create_rectangle(0, 0, 0, 0, fill=_SELECTION, width=0, tags="selection")
        lanes = self._lanes()
        self._draw_ruler(end)
        columns = wave.outline(self.pcm, self.peaks, self.timeline, self.start, self.frames_per_pixel, self.width)
        for (top, bottom), values in zip(lanes, columns):
            middle, half = (top + bottom) / 2, (bottom - top) / 2 - self.px(3)
            canvas.create_line(0, middle, self.width, middle, fill=_GRID)
            if top > lanes[0][0]:
                canvas.create_line(0, top, self.width, top, fill="#c5d0e0")
            if len(values) < 2:
                continue
            outline = [v for x, (_low, high, _rms) in enumerate(values) for v in (x, middle - high * half)]
            outline += [v for x in range(len(values) - 1, -1, -1) for v in (x, middle - values[x][0] * half)]
            canvas.create_polygon(outline, fill=CATEGORY_WAVES[self.category], outline=CATEGORY_WAVES[self.category])
            if self.frames_per_pixel > 32:
                # The darker core shows the average level: how loud the cue sounds.
                body = [v for x, item in enumerate(values) for v in (x, middle - min(item[2], max(0, item[1])) * half)]
                body += [v for x in range(len(values) - 1, -1, -1)
                         for v in (x, middle + min(values[x][2], max(0, -values[x][0])) * half)]
                color = CATEGORY_COLORS[self.category] if self.category else "#56657d"
                canvas.create_polygon(body, fill=color, outline=color)
        for frame in wave.joins(self.timeline):
            x = self._x(frame)
            if 0 <= x <= self.width:
                canvas.create_line(x, lanes[0][0], x, lanes[-1][1], fill="#475569", dash=(3, 3))
        canvas.create_line(0, 0, 0, 0, fill=TEXT, width=max(1, self.px(1)), tags="cursor")
        canvas.create_line(0, 0, 0, 0, fill="#dc2626", width=max(1, self.px(1.5)), tags="playhead")
        self._draw_selection()
        self._draw_playhead()

    def _draw_selection(self) -> None:
        if self.pcm is None or not self.canvas.find_withtag("cursor"):
            return
        first, last = (self._x(frame) for frame in self.selection)
        height = self.canvas.winfo_height()
        self.canvas.coords("selection", first, self.px(24), last, height)
        self.canvas.coords("cursor", first, self.px(24), first, height)


@dataclass(frozen=True)
class CueRow:
    path: Path
    category: str | None
    folder: str = ""


@dataclass(frozen=True)
class Column:
    """An extra table column; ``draw`` receives the canvas, the row and its cell."""
    title: str
    width: int
    draw: Callable[[tk.Canvas, CueRow, tuple[float, float, float, float]], None]


class CueTable(_Scaled):
    """Tagged cues grouped by folder. Click the badge or right-click to change a tag."""

    def __init__(self, parent, *, on_tag: Callable[[list[Path], str | None], None],
                 on_select: Callable[[Path], None] | None = None, columns: Sequence[Column] = (),
                 row_height: int = 34) -> None:
        super().__init__(parent, fg_color="white", corner_radius=8)
        self.on_tag, self.on_select, self.columns, self.row_height = on_tag, on_select, columns, row_height
        self.rows: list[CueRow] = []
        self.selected: Path | None = None
        self._message = ""
        self._lines: list[tuple[float, float, CueRow | None, str]] = []
        self.columnconfigure(0, weight=1)
        self.rowconfigure(1, weight=1)
        self.header = tk.Canvas(self, background=BACKGROUND, highlightthickness=0, height=self.px(26))
        if columns:
            self.header.grid(row=0, column=0, sticky="ew", padx=(6, 0), pady=(6, 0))
        self.canvas = tk.Canvas(self, background="white", highlightthickness=0, takefocus=True, width=self.px(200))
        self.canvas.grid(row=1, column=0, sticky="nsew", padx=(6, 0), pady=6)
        self.scrollbar = ctk.CTkScrollbar(self, command=self.canvas.yview, width=14)
        self.scrollbar.grid(row=1, column=1, sticky="ns", padx=(0, 2), pady=6)
        self.canvas.configure(yscrollcommand=self._scrolled)
        self.canvas.bind("<Configure>", self.redraw_soon)
        self.canvas.bind("<Button-1>", self._click)
        self.canvas.bind("<Button-3>", self._ask)
        self.canvas.bind("<MouseWheel>", self._wheel)
        self.canvas.bind("<Up>", lambda _event: self._step(-1))
        self.canvas.bind("<Down>", lambda _event: self._step(1))

    def show(self, rows: Sequence[CueRow], message: str = "") -> None:
        self.rows, self._message = list(rows), message
        self.redraw_soon()

    def select(self, path: Path | None) -> None:
        self.selected = path
        self.redraw_soon()
        for top, bottom, row, _folder in self._lines:
            if row is not None and row.path == path:
                self._reveal(top, bottom)

    def _scrolled(self, first: str, last: str) -> None:
        self.scrollbar.set(first, last)
        self.show_bar(self.scrollbar, float(first) > 0 or float(last) < 1)

    def _reveal(self, top: float, bottom: float) -> None:
        total = max(1, self._lines[-1][1])
        first, height = self.canvas.canvasy(0), self.canvas.winfo_height()
        if top < first:
            self.canvas.yview_moveto(top / total)
        elif bottom > first + height:
            self.canvas.yview_moveto((bottom - height) / total)

    def _wheel(self, event) -> str:
        if self._lines and self._lines[-1][1] > self.canvas.winfo_height():
            self.canvas.yview_scroll(round(-event.delta / 40), "units")
        return "break"

    def _line_at(self, event) -> tuple[CueRow | None, str] | None:
        y = self.canvas.canvasy(event.y)
        return next(((row, folder) for top, bottom, row, folder in self._lines if top <= y < bottom), None)

    def _click(self, event) -> None:
        self.canvas.focus_set()
        found = self._line_at(event)
        if found is None or found[0] is None:
            return
        if event.x < self.px(58):
            self._ask(event)
        elif self.on_select is not None:
            self.on_select(found[0].path)

    def _ask(self, event) -> None:
        found = self._line_at(event)
        if found is None:
            return
        row, folder = found
        paths = [row.path] if row is not None else [item.path for item in self.rows if item.folder == folder]
        ask_category(self, event.x_root, event.y_root, lambda category: self.on_tag(paths, category))

    def _step(self, offset: int) -> str:
        paths = [row.path for row in self.rows]
        if self.on_select is not None and paths:
            index = paths.index(self.selected) + offset if self.selected in paths else 0
            if 0 <= index < len(paths):
                self.on_select(paths[index])
        return "break"

    def redraw(self) -> None:
        canvas, width = self.canvas, self.canvas.winfo_width()
        position = canvas.yview()[0]
        canvas.delete("all")
        self._lines = []
        bold, small = self.text_font(12, "bold"), self.text_font(11, "bold")
        # Columns stay at the right edge; the name takes what is left.
        cells, right = [], width - self.px(4)
        for column in reversed(self.columns):
            cells.insert(0, (column, right - self.px(column.width), right))
            right -= self.px(column.width)
        self._draw_header(cells)
        if not self.rows:
            canvas.create_text(width / 2, self.px(40), text=self._message, fill=MUTED, font=self.text_font(12),
                               width=width * .85, justify="center", anchor="n")
        y, folder = 0, ""
        for row in self.rows:
            if row.folder != folder:
                folder = row.folder
                bottom = y + self.px(28)
                canvas.create_text(self.px(8), (y + bottom) / 2 + self.px(2), anchor="w", fill=MUTED, font=small,
                                   text=shorten("▾ " + folder, small, width - self.px(16)))
                self._lines.append((y, bottom, None, folder))
                y = bottom
            bottom = y + self.px(self.row_height)
            middle, chosen = (y + bottom) / 2, row.path == self.selected
            canvas.create_rectangle(self.px(1), y + 1, width - self.px(2), bottom - 1, fill=CATEGORY_TINTS[row.category],
                                    outline=ACCENT if chosen else "", width=self.px(2) if chosen else 0)
            # A thick round-capped line is a pill.
            canvas.create_line(self.px(18), middle, self.px(42), middle, width=self.px(20), capstyle="round",
                               fill=CATEGORY_COLORS[row.category])
            canvas.create_text(self.px(30), middle, text=CATEGORY_LABELS[row.category], font=small,
                               fill="white" if row.category else TEXT)
            canvas.create_text(self.px(60), middle, anchor="w", fill=TEXT, font=bold,
                               text=shorten(row.path.stem, bold, right - self.px(66)))
            for column, left, end in cells:
                column.draw(canvas, row, (left, y, end, bottom))
            self._lines.append((y, bottom, row, folder))
            y = bottom
        canvas.configure(scrollregion=(0, 0, width, max(1, y)))
        canvas.yview_moveto(position)
        self._scrolled(*canvas.yview())  # Tk reports nothing when only the page was hidden.

    def _draw_header(self, cells) -> None:
        self.header.delete("all")
        text = self.text_font(11, "bold")
        for column, left, right in cells:
            self.header.create_text((left + right) / 2, self.px(13), text=shorten(column.title, text, right - left),
                                    fill=MUTED, font=text)
