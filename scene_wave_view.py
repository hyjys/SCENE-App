"""Painted widgets of the editor: a zoomable waveform and a light cue table.

A show can hold hundreds of cues, and a widget per cell would make every change
of folder noticeably slow. Both paint only what is on screen.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
import re

from PySide6.QtCore import QPoint, QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QFontMetricsF, QPainter, QPen, QPixmap, QPolygonF
from PySide6.QtWidgets import QAbstractScrollArea, QScrollBar, QSizePolicy, QWidget

from backend import AppError
from i18n import tr
import scene_waveform as wave
from ui_theme import (ACCENT, BACKGROUND, CATEGORY_COLORS, CATEGORY_TINTS, CATEGORY_WAVES, MUTED, TEXT, ask_category,
                      font, paint_badge)


_SELECTION = "#d5dfee"
_GRID = "#e3e9f2"
_STEPS = (.001, .002, .005, .01, .02, .05, .1, .2, .5, 1, 2, 5, 10, 15, 30, 60, 120, 300, 600, 1800, 3600)
RULER = 24
_LEFT = Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft
_CENTER = Qt.AlignmentFlag.AlignCenter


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


def write(painter: QPainter, box: QRectF, text: str, color: str = MUTED, size: int = 12, *, bold: bool = False,
          align: Qt.AlignmentFlag = _LEFT) -> None:
    """One line of text, shortened with … to fit its cell; the beginning holds the cue number."""
    face = font(size, bold)
    painter.setFont(face)
    painter.setPen(QColor(color))
    painter.drawText(box, align, QFontMetricsF(face).elidedText(text, Qt.TextElideMode.ElideRight, box.width()))


def band(left: float, middle: float, highs: Sequence[float], lows: Sequence[float]) -> QPolygonF:
    """The outline of a waveform: one height above and one below the middle for every pixel."""
    points = [QPointF(left + x, middle - high) for x, high in enumerate(highs)]
    points += [QPointF(left + x, middle - lows[x]) for x in range(len(lows) - 1, -1, -1)]
    return QPolygonF(points)


def fill(painter: QPainter, shape: QPolygonF, color: str) -> None:
    painter.setPen(QColor(color))
    painter.setBrush(QColor(color))
    painter.drawPolygon(shape)
    painter.setBrush(Qt.BrushStyle.NoBrush)


def draw_overview(painter: QPainter, shape: Sequence[float], gain: float, box: QRectF, color: str) -> None:
    """Draw a small waveform on a fixed full-scale height, so that rows compare directly."""
    half, width, count = box.height() / 2, int(box.width()), len(shape)
    painter.fillRect(box, QColor("white"))
    painter.setPen(QColor(_GRID))
    painter.drawRect(box)
    if not shape or width < 2:
        return
    heights = [min(1.0, gain * max(shape[x * count // width:max(x * count // width + 1, (x + 1) * count // width)])) * half
               for x in range(width)]
    fill(painter, band(box.left(), box.center().y(), heights, [-height for height in heights]), color)


class TimeView(QWidget):
    """A canvas along a time axis: ruler, zoom, scrolling and playhead, in frames.

    A subclass provides ``frames``, ``rate`` and ``draw``, and may paint moving
    parts in ``draw_over``. The drawing is kept as a picture, so a playhead that
    moves many times a second costs next to nothing.
    """

    CLOSEST = .5  # Frames per pixel at the highest zoom.

    def __init__(self) -> None:
        super().__init__()
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setMouseTracking(True)
        self.setMinimumSize(120, 90)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.playhead: int | None = None
        self.start = 0.0
        self.frames_per_pixel = 1.0
        self._fitted = True
        self._picture: QPixmap | None = None
        self.scrollbar = QScrollBar(Qt.Orientation.Horizontal)
        self.scrollbar.valueChanged.connect(self._scrolled)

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
    def _dragging(self) -> bool:
        return False

    def draw(self, painter: QPainter) -> None:
        raise NotImplementedError

    def draw_over(self, painter: QPainter) -> None: ...

    def redraw(self) -> None:
        """Paint everything again; several requests make one drawing."""
        self._picture = None
        self.update()

    def paintEvent(self, _event) -> None:
        if self._picture is None:
            ratio = self.devicePixelRatioF()
            self._picture = QPixmap(self.size() * ratio)
            self._picture.setDevicePixelRatio(ratio)
            self._picture.fill(QColor("white"))
            painter = QPainter(self._picture)
            self.draw(painter)
            painter.end()
        painter = QPainter(self)
        painter.drawPixmap(0, 0, self._picture)
        self.draw_over(painter)
        if self.playhead is not None:
            painter.setPen(QPen(QColor("#dc2626"), 2))
            x = self._x(self.playhead)
            painter.drawLine(QPointF(x, 0), QPointF(x, self.height()))

    def set_playhead(self, frame: int | None) -> None:
        self.playhead = frame
        if frame is not None and not self._dragging:
            # Turn the page when playback leaves the visible part.
            if not self.start <= frame <= self.start + self.width() * self.frames_per_pixel:
                self._move_to(frame)
        self.update()

    # View ---------------------------------------------------------------------

    def fit(self) -> None:
        self.start, self._fitted = 0.0, True
        self.frames_per_pixel = max(self.CLOSEST, self.frames / max(1, self.width()))
        self._sync_scrollbar()
        self.redraw()

    def zoom(self, factor: float, x: float | None = None) -> None:
        """Zoom around a pixel, the cursor in view, or the middle of the view."""
        if not self.frames:
            return
        if x is None:
            x = self._x(self.cursor_frame)
            if not 0 <= x <= self.width():
                x = self.width() / 2
        frame = self.start + x * self.frames_per_pixel
        widest = max(self.CLOSEST, self.frames / self.width())
        self.frames_per_pixel = max(self.CLOSEST, min(widest, self.frames_per_pixel / factor))
        self._fitted = self.frames_per_pixel >= widest
        self._move_to(frame - x * self.frames_per_pixel)

    def _move_to(self, start: float) -> None:
        self.start = max(0.0, min(start, self.frames - self.width() * self.frames_per_pixel))
        self._sync_scrollbar()
        self.redraw()

    def _sync_scrollbar(self) -> None:
        """The scrollbar counts pixels, which stay within its range for any length."""
        page, bar = max(1, self.width()), self.scrollbar
        bar.blockSignals(True)
        bar.setRange(0, max(0, round(self.frames / self.frames_per_pixel) - page))
        bar.setEnabled(bar.maximum() > 0)  # An unneeded bar keeps its place but is not drawn.
        bar.setPageStep(page)
        bar.setSingleStep(max(1, page // 10))
        bar.setValue(round(self.start / self.frames_per_pixel))
        bar.blockSignals(False)

    def _scrolled(self, value: int) -> None:
        self._move_to(value * self.frames_per_pixel)

    def wheelEvent(self, event) -> None:
        turns = (event.angleDelta().y() or event.angleDelta().x()) / 120
        if event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            self.zoom(1.25 ** turns, event.position().x())
        else:
            self._move_to(self.start - turns * self.width() * self.frames_per_pixel * .1)
        event.accept()

    def resizeEvent(self, _event) -> None:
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

    def _draw_ruler(self, painter: QPainter) -> None:
        rate, end = self.rate, self.start + self.width() * self.frames_per_pixel
        step = next((s for s in _STEPS if s * rate / self.frames_per_pixel >= 84), _STEPS[-1])
        digits = 0 if step >= 1 else 1 if step >= .1 else 2 if step >= .01 else 3
        painter.fillRect(QRectF(0, 0, self.width(), RULER), QColor(BACKGROUND))
        index = int(self.start / rate / step)
        while index * step * rate <= min(end, self.frames):
            x = self._x(index * step * rate)
            if x >= -1:
                painter.setPen(QColor(MUTED))
                painter.drawLine(QPointF(x, RULER * .55), QPointF(x, RULER))
                write(painter, QRectF(x + 4, 0, 80, RULER), format_position(index * step, digits), MUTED, 11)
            index += 1

    def _draw_message(self, painter: QPainter, text: str) -> None:
        painter.setFont(font(13))
        painter.setPen(QColor(MUTED))
        painter.drawText(QRectF(self.rect()).adjusted(self.width() * .08, 0, -self.width() * .08, 0),
                         Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap, text)


class WaveView(TimeView):
    """Waveform with a time ruler, selection, zoom and playhead, in source frames."""

    selected = Signal()

    def __init__(self) -> None:
        super().__init__()
        self.pcm: wave.PcmFile | None = None
        self.peaks: wave.Peaks | None = None
        self.timeline: wave.Timeline = ()
        self.category: str | None = None
        self.selection = (0, 0)
        self._message = ""
        self._anchor: int | None = None
        self._known: tuple = (None, [])

    # Contents -----------------------------------------------------------------

    def show_sound(self, pcm: wave.PcmFile, peaks: wave.Peaks, timeline: wave.Timeline, category: str | None) -> None:
        self.pcm, self.peaks, self.timeline, self.category = pcm, peaks, timeline, category
        self.selection, self.playhead, self._message = (0, 0), None, ""
        self.fit()

    def clear(self, message: str = "") -> None:
        self.pcm = self.peaks = self.playhead = None
        self._known = (None, [])
        self.timeline, self.selection, self._message = (), (0, 0), message
        self.fit()

    def set_timeline(self, timeline: wave.Timeline, selection: tuple[int, int]) -> None:
        self.timeline, self.selection, self.playhead = timeline, selection, None
        if self._fitted:
            self.fit()
        else:
            self._move_to(self.start)

    def set_selection(self, first: int, last: int) -> None:
        first, last = sorted((self._clamp(first), self._clamp(last)))
        self.selection = (first, last)
        self.redraw()
        self.selected.emit()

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
            self.frames_per_pixel = max(self.CLOSEST, (last - first) * 1.1 / self.width())
            self._move_to(first - (last - first) * .05)

    # Selection ----------------------------------------------------------------

    def _edge_at(self, x: float) -> int | None:
        """The index of the selection edge under the pointer, if there is one."""
        if self.selection[0] == self.selection[1]:
            return None
        distances = [abs(self._x(frame) - x) for frame in self.selection]
        nearest = distances.index(min(distances))
        return nearest if distances[nearest] <= 5 else None

    def mousePressEvent(self, event) -> None:
        if self.pcm is None or event.button() != Qt.MouseButton.LeftButton:
            return
        x = event.position().x()
        frame, edge = self._frame(x), self._edge_at(x)
        if edge is not None:
            self._anchor = self.selection[1 - edge]
        elif event.modifiers() & Qt.KeyboardModifier.ShiftModifier:  # Extends from the farther edge.
            first, last = self.selection
            self._anchor = first if abs(frame - first) >= abs(frame - last) else last
        else:
            self._anchor = frame
        self.set_selection(self._anchor, frame)

    def mouseMoveEvent(self, event) -> None:
        x = event.position().x()
        if self._anchor is None:
            self.setCursor(Qt.CursorShape.SizeHorCursor if self._edge_at(x) is not None else Qt.CursorShape.ArrowCursor)
            return
        if x < 0 or x > self.width():
            self._move_to(self.start + (x if x < 0 else x - self.width()) * self.frames_per_pixel)
        self.set_selection(self._anchor, self._frame(max(0, min(self.width(), x))))

    def mouseReleaseEvent(self, _event) -> None:
        self._anchor = None

    def mouseDoubleClickEvent(self, event) -> None:
        """Select the part between two cut marks, or everything."""
        if self.pcm is None:
            return
        frame = self._frame(event.position().x())
        marks = [0, *wave.joins(self.timeline), self.frames]
        self._anchor = None
        self.set_selection(max((m for m in marks if m <= frame), default=0),
                           min((m for m in marks if m > frame), default=self.frames))

    # Drawing ------------------------------------------------------------------

    def _lanes(self) -> list[tuple[float, float]]:
        count = self.pcm.channels if self.pcm is not None else 1
        height = (self.height() - 1 - RULER) / count
        return [(RULER + index * height, RULER + (index + 1) * height) for index in range(count)]

    def draw(self, painter: QPainter) -> None:
        if self.pcm is None or not self.frames:
            self._draw_message(painter, self._message)
            return
        first, last = (self._x(frame) for frame in self.selection)
        painter.fillRect(QRectF(first, RULER, last - first, self.height() - RULER), QColor(_SELECTION))
        lanes = self._lanes()
        self._draw_ruler(painter)
        for (top, bottom), values in zip(lanes, self._columns()):
            middle, half = (top + bottom) / 2, (bottom - top) / 2 - 3
            painter.setPen(QColor(_GRID))
            painter.drawLine(QPointF(0, middle), QPointF(self.width(), middle))
            if top > lanes[0][0]:
                painter.setPen(QColor("#c5d0e0"))
                painter.drawLine(QPointF(0, top), QPointF(self.width(), top))
            if len(values) < 2:
                continue
            fill(painter, band(0, middle, [high * half for _low, high, _rms in values], [low * half for low, _high, _rms in values]),
                 CATEGORY_WAVES[self.category])
            if self.frames_per_pixel > 32:
                # The darker core shows the average level: how loud the cue sounds.
                fill(painter, band(0, middle, [min(rms, max(0, high)) * half for _low, high, rms in values],
                                   [-min(rms, max(0, -low)) * half for low, _high, rms in values]),
                     CATEGORY_COLORS[self.category] if self.category else "#56657d")
        painter.setPen(QPen(QColor("#475569"), 1, Qt.PenStyle.DashLine))
        for frame in wave.joins(self.timeline):
            x = self._x(frame)
            if 0 <= x <= self.width():
                painter.drawLine(QPointF(x, RULER), QPointF(x, self.height()))
        painter.setPen(QColor(TEXT))
        painter.drawLine(QPointF(first, RULER), QPointF(first, self.height()))

    def _columns(self) -> list[list[tuple[float, float, float]]]:
        """The visible levels, calculated once for each place, zoom and edit."""
        key = self.timeline, self.start, self.frames_per_pixel, self.width()
        if self._known[0] != key:
            self._known = key, wave.outline(self.pcm, self.peaks, self.timeline, self.start, self.frames_per_pixel, self.width())
        return self._known[1]


@dataclass(frozen=True)
class CueRow:
    path: Path
    category: str | None
    folder: str = ""


@dataclass(frozen=True)
class Column:
    """An extra table column; ``draw`` receives the painter, the row and its cell."""
    title: str
    width: int
    draw: Callable[[QPainter, CueRow, QRectF], None]


class CueTable(QAbstractScrollArea):
    """Tagged cues grouped by folder. Click the badge or right-click to change a tag."""

    BADGE = 58  # Everything left of the name belongs to the badge.
    HEADER = 26

    def __init__(self, *, on_tag: Callable[[list[Path], str | None], None],
                 on_select: Callable[[Path], None] | None = None, on_open: Callable[[Path], None] | None = None,
                 columns: Sequence[Column] = (), row_height: int = 34) -> None:
        super().__init__()
        self.on_tag, self.on_select, self.on_open = on_tag, on_select, on_open
        self.columns, self.row_height = columns, row_height
        self.rows: list[CueRow] = []
        self.selected: Path | None = None
        self._message = ""
        self._lines: list[tuple[int, int, CueRow | None, str]] = []
        self.setStyleSheet("CueTable { background: white; border: none; border-radius: 8px; }")
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setMinimumWidth(120)
        self.verticalScrollBar().setSingleStep(20)
        self.setViewportMargins(5, 5, 2, 5)

    def show_rows(self, rows: Sequence[CueRow], message: str = "") -> None:
        self.rows, self._message, self._lines = list(rows), message, []
        y, folder = self.HEADER if self.columns else 0, ""
        for row in self.rows:
            if row.folder != folder:
                folder = row.folder
                self._lines.append((y, y + 28, None, folder))
                y += 28
            self._lines.append((y, y + self.row_height, row, folder))
            y += self.row_height
        self._fit_scrollbar()
        self.viewport().update()

    def _fit_scrollbar(self) -> None:
        height = self.viewport().height()
        self.verticalScrollBar().setPageStep(height)
        self.verticalScrollBar().setRange(0, max(0, (self._lines[-1][1] if self._lines else 0) - height))

    def resizeEvent(self, _event) -> None:
        self._fit_scrollbar()

    def scrollContentsBy(self, _dx: int, _dy: int) -> None:
        self.viewport().update()

    def refresh(self) -> None:
        self.viewport().update()

    def select(self, path: Path | None) -> None:
        self.selected = path
        bar, height = self.verticalScrollBar(), self.viewport().height()
        covered = self.HEADER if self.columns else 0
        for top, bottom, row, _folder in self._lines:
            if row is not None and row.path == path:
                bar.setValue(min(top - covered, max(bar.value(), bottom - height)))
        self.viewport().update()

    def line_at(self, y: float) -> tuple[CueRow | None, str] | None:
        if self.columns and y < self.HEADER:
            return None
        y += self.verticalScrollBar().value()
        return next(((row, folder) for top, bottom, row, folder in self._lines if top <= y < bottom), None)

    def row_center(self, path: Path) -> QPoint:
        """Where a row is on the viewport."""
        top, bottom = next((top, bottom) for top, bottom, row, _folder in self._lines if row is not None and row.path == path)
        return QPoint(self.viewport().width() // 3, (top + bottom) // 2 - self.verticalScrollBar().value())

    def mousePressEvent(self, event) -> None:
        found = self.line_at(event.position().y())
        if event.button() != Qt.MouseButton.LeftButton or found is None or found[0] is None:
            return
        if event.position().x() < self.BADGE:
            self._ask(event.globalPosition().toPoint(), found)
        elif self.on_select is not None:
            self.on_select(found[0].path)

    def mouseDoubleClickEvent(self, event) -> None:
        found = self.line_at(event.position().y())
        if self.on_open is not None and found is not None and found[0] is not None and event.position().x() >= self.BADGE:
            self.on_open(found[0].path)

    def contextMenuEvent(self, event) -> None:
        found = self.line_at(event.pos().y())
        if found is not None:
            self._ask(event.globalPos(), found)

    def _ask(self, position: QPoint, found: tuple[CueRow | None, str]) -> None:
        row, folder = found
        paths = [row.path] if row is not None else [item.path for item in self.rows if item.folder == folder]
        ask_category(self, position, lambda category: self.on_tag(paths, category))

    def keyPressEvent(self, event) -> None:
        offset = {Qt.Key.Key_Up: -1, Qt.Key.Key_Down: 1}.get(event.key())
        paths = [row.path for row in self.rows]
        if offset is None or self.on_select is None or not paths:
            event.ignore()  # The editor's own shortcuts.
            return
        index = paths.index(self.selected) + offset if self.selected in paths else 0
        if 0 <= index < len(paths):
            self.on_select(paths[index])

    def paintEvent(self, event) -> None:
        painter, view = QPainter(self.viewport()), self.viewport()
        width, offset = view.width(), self.verticalScrollBar().value()
        # Columns stay at the right edge; the name takes what is left.
        cells, right = [], width
        for column in reversed(self.columns):
            right -= column.width
            cells.insert(0, (column, right))
        if not self.rows:
            painter.setFont(font(12))
            painter.setPen(QColor(MUTED))
            painter.drawText(QRectF(width * .07, 40, width * .86, view.height() - 40),
                             Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop | Qt.TextFlag.TextWordWrap, self._message)
        for top, bottom, row, folder in self._lines:
            top, bottom = top - offset, bottom - offset
            if bottom < event.rect().top() or top > event.rect().bottom():
                continue
            if row is None:
                write(painter, QRectF(8, top + 3, width - 16, bottom - top - 3), "▼ " + folder, MUTED, 11, bold=True)
                continue
            box = QRectF(1, top + 1, width - 2, bottom - top - 2)
            painter.fillRect(box, QColor(CATEGORY_TINTS[row.category]))
            if row.path == self.selected:
                painter.setPen(QPen(QColor(ACCENT), 2))
                painter.drawRect(box.adjusted(1, 1, -1, -1))
            paint_badge(painter, QRectF(8, box.center().y() - 10, 44, 20), row.category)
            write(painter, QRectF(60, top, right - 66, bottom - top), row.path.stem, TEXT, 12, bold=True)
            for column, left in cells:
                column.draw(painter, row, QRectF(left, top, column.width, bottom - top))
        if self.columns:
            painter.fillRect(QRectF(0, 0, width, self.HEADER), QColor(BACKGROUND))
            for column, left in cells:
                write(painter, QRectF(left, 0, column.width, self.HEADER), column.title, MUTED, 11, bold=True, align=_CENTER)
