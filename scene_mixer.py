"""The editor's multitrack page: arrange several recordings and save them as one cue."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
import uuid

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import QGridLayout, QScrollBar, QVBoxLayout, QWidget

import backend
from backend import AppError
from i18n import tr
import scene_cache
from scene_library import bounded_number, guess_category
import scene_mix as mixing
from scene_mix import RATE, Clip, Mix, Track
from scene_wave_view import RULER, CueTable, TimeView, band, fill, format_position, parse_position, write
import scene_waveform as wave
from ui_theme import (ACCENT, BACKGROUND, CATEGORY_COLORS, CATEGORY_TINTS, CATEGORY_WAVES, MUTED, TEXT, Button, Card, Entry,
                      LineLabel, Slider, arrange, column, label, pick_files, pick_mp3, row)


_LANE, _HEAD = 76, 128


class _Heads(QWidget):
    """Names, mute and solo beside the lanes."""

    def __init__(self, view: MixView) -> None:
        super().__init__()
        self.view = view
        self.setFixedWidth(_HEAD)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.view.press_head(event.position())

    def wheelEvent(self, event) -> None:
        self.view.scroll_lanes(event.angleDelta().y() / 120)
        event.accept()

    def paintEvent(self, _event) -> None:
        painter, view = QPainter(self), self.view
        painter.fillRect(self.rect(), QColor("white"))
        for index, track in enumerate(view.shown):
            top, bottom = view.lane(index)
            if bottom < RULER or top > self.height():
                continue
            chosen = index == view.selected[0]
            painter.setPen(QPen(QColor(ACCENT if chosen else "#c5d0e0"), 2 if chosen else 1))
            painter.setBrush(QColor(CATEGORY_TINTS[track.category]))
            painter.drawRect(QRectF(1, top + 1, _HEAD - 3, _LANE - 3))
            write(painter, QRectF(8, top + 8, _HEAD - 16, 24), track.name, TEXT, 12, bold=True)
            for left, text, on, color in ((8, "M", track.muted, "#b91c1c"), (40, "S", track.solo, "#15803d")):
                box = QRectF(left, top + 42, 26, 22)
                painter.fillRect(box, QColor(color if on else "#dbe4f1"))
                write(painter, box, text, "white" if on else TEXT, 11, bold=True, align=Qt.AlignmentFlag.AlignCenter)
            write(painter, QRectF(70, top + 42, _HEAD - 78, 22), f"{track.volume:g}%", MUTED, 11, bold=True,
                  align=Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight)
        painter.fillRect(QRectF(0, 0, _HEAD, RULER), QColor(BACKGROUND))


class MixView(TimeView):
    """Track lanes with draggable clips."""

    selected_changed = Signal()

    def __init__(self, *, on_change: Callable[[Mix, tuple[int, int | None]], None]) -> None:
        super().__init__()
        self.on_change = on_change
        self.mix: Mix = ()
        self.selected: tuple[int, int | None] = (0, None)
        self.cursor = 0
        self._drag_from: tuple[str, float, Clip] | None = None  # What is held, where, and as it was.
        self._drag_mix: Mix | None = None
        self._moved = False
        self._outlines: dict[tuple, list] = {}
        self.heads = _Heads(self)
        self.lanes_bar = QScrollBar(Qt.Orientation.Vertical)
        self.lanes_bar.valueChanged.connect(lambda _value: self.redraw())

    def redraw(self) -> None:
        super().redraw()
        self.heads.update()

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

    def show_mix(self, mix: Mix, selected: tuple[int, int | None]) -> None:
        self.mix, self.selected = mix, selected
        self._drag_from = self._drag_mix = None
        if len(self._outlines) > 200:
            self._outlines.clear()
        self._sync_lanes()
        self._reveal(selected[0])
        if self._fitted:
            self.fit()
        else:
            self._move_to(self.start)

    def set_cursor(self, frame: int) -> None:
        self.cursor = self._clamp(frame)
        self.redraw()
        self.selected_changed.emit()

    # Lanes --------------------------------------------------------------------

    @property
    def _room(self) -> int:
        return max(1, self.height() - RULER)

    @property
    def _taller(self) -> bool:
        return self.lanes_bar.maximum() > 0

    def _sync_lanes(self) -> None:
        self.lanes_bar.setPageStep(self._room)
        self.lanes_bar.setSingleStep(_LANE // 2)
        self.lanes_bar.setRange(0, max(0, len(self.mix) * _LANE - self._room))
        self.lanes_bar.setEnabled(self._taller)

    def resizeEvent(self, event) -> None:
        self._sync_lanes()
        super().resizeEvent(event)

    def lane(self, index: int) -> tuple[float, float]:
        top = RULER + index * _LANE - self.lanes_bar.value()
        return top, top + _LANE

    def _lane_at(self, y: float) -> int:
        return int((y - RULER + self.lanes_bar.value()) // _LANE)

    def _reveal(self, index: int) -> None:
        self.lanes_bar.setValue(min(index * _LANE, max(self.lanes_bar.value(), (index + 1) * _LANE - self._room)))

    def scroll_lanes(self, turns: float) -> None:
        self.lanes_bar.setValue(round(self.lanes_bar.value() - turns * _LANE / 2))

    def wheelEvent(self, event) -> None:
        sideways = event.modifiers() & (Qt.KeyboardModifier.ShiftModifier | Qt.KeyboardModifier.ControlModifier)
        if self._taller and not sideways and event.angleDelta().y():
            self.scroll_lanes(event.angleDelta().y() / 120)
            event.accept()
        else:
            super().wheelEvent(event)

    # Pointer ------------------------------------------------------------------

    def _hit(self, x: float, y: float) -> tuple[int, int | None, str]:
        """Track, clip and the part of the clip under the pointer."""
        index = self._lane_at(y)
        if y < RULER or not 0 <= index < len(self.mix):
            return -1, None, ""
        reach = 5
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

    def press_head(self, at: QPointF) -> None:
        self.setFocus()
        index = self._lane_at(at.y())
        if at.y() < RULER or not 0 <= index < len(self.mix):
            return
        track, height = self.mix[index], at.y() - self.lane(index)[0]
        self.selected = index, None
        if 40 <= height <= 66 and at.x() < 68:
            values = {"muted": not track.muted} if at.x() < 36 else {"solo": not track.solo}
            self.on_change(mixing.change_track(self.mix, index, **values), self.selected)
        else:
            self.redraw()
            self.selected_changed.emit()

    def mousePressEvent(self, event) -> None:
        if not self.mix or event.button() != Qt.MouseButton.LeftButton:
            return
        x, y = event.position().x(), event.position().y()
        index, clip_index, part = self._hit(x, y)
        if index >= 0:
            self.selected = index, clip_index
        if clip_index is None:
            self.set_cursor(self._frame(x))
            return
        self._drag_from = part, self.start + x * self.frames_per_pixel, self.mix[index].clips[clip_index]
        self._moved = False
        self.redraw()
        self.selected_changed.emit()

    def mouseMoveEvent(self, event) -> None:
        x, y = event.position().x(), event.position().y()
        if self._drag_from is None:
            part = self._hit(x, y)[2]
            self.setCursor({"body": Qt.CursorShape.SizeAllCursor, "": Qt.CursorShape.ArrowCursor}.get(part, Qt.CursorShape.SizeHorCursor))
            return
        part, origin, clip = self._drag_from
        shift = round(self.start + x * self.frames_per_pixel - origin)
        if not self._moved and abs(shift) < 3 * self.frames_per_pixel and self._lane_at(y) == self.selected[0]:
            return  # A click is not a move.
        self._moved = True
        index, clip_index = self.selected
        if part == "body":
            offset = mixing.snap(self.mix, clip, clip.offset + shift, round(6 * self.frames_per_pixel), (self.cursor,))
            self._drag_mix, _place = mixing.move_clip(self.mix, index, clip_index, offset, self._target_lane(y))
        else:
            first, last = clip.offset + (shift if part == "start" else 0), clip.stop + (shift if part == "end" else 0)
            self._drag_mix = mixing.change_clip(self.mix, index, clip_index, clip.resized(first, last))
        self.redraw()

    def _target_lane(self, y: float) -> int:
        return max(0, min(len(self.mix) - 1, self._lane_at(y)))

    def mouseReleaseEvent(self, event) -> None:
        if self._drag_from is None:
            return
        part, _origin, _clip = self._drag_from
        self.mouseMoveEvent(event)
        mix, moved = self._drag_mix, self._moved
        self._drag_from = self._drag_mix = None
        if not moved:
            self.set_cursor(self._frame(event.position().x()))  # A plain click also marks where to play or split.
            return
        if mix is None or mix == self.mix:
            self.redraw()
            return
        index, clip_index = self.selected
        if part == "body":
            target = self._target_lane(event.position().y())
            clip_index = clip_index if target == index else len(mix[target].clips) - 1
            index = target
        self.on_change(mix, (index, clip_index))

    # Drawing ------------------------------------------------------------------

    def draw(self, painter: QPainter) -> None:
        if not self.mix:
            self._draw_message(painter, tr("왼쪽 목록에서 음원을 두 번 눌러 트랙으로 추가하세요.\n조각을 끌어 위치를 맞추고, 양 끝을 끌어 길이를 조절합니다."))
            return
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, False)
        sounding = {track.key for track in mixing.audible(self.shown)}
        for index, track in enumerate(self.shown):
            top, bottom = self.lane(index)
            if bottom < RULER or top > self.height():
                continue
            chosen = index == self.selected[0]
            painter.fillRect(QRectF(0, top, self.width(), _LANE - 1), QColor("#eef3fb" if chosen else "#f8fafd"))
            painter.setPen(QColor("#c5d0e0"))
            painter.drawLine(QPointF(0, bottom - 1), QPointF(self.width(), bottom - 1))
            for clip_index, clip in enumerate(track.clips):
                self._draw_clip(painter, track, clip, top, bottom, track.key in sounding,
                                chosen and clip_index == self.selected[1] and self._drag_mix is None)
        self._draw_ruler(painter)
        x = self._x(self.cursor)
        painter.setPen(QColor(TEXT))
        painter.drawLine(QPointF(x, 16), QPointF(x, self.height()))

    def _draw_clip(self, painter: QPainter, track: Track, clip: Clip, top: float, bottom: float, sounding: bool, chosen: bool) -> None:
        left, right = self._x(clip.offset), self._x(clip.stop)
        if right < 0 or left > self.width():
            return
        gap = 5
        color = CATEGORY_WAVES[track.category] if sounding else "#b4c1d4"
        painter.setPen(QPen(QColor(ACCENT if chosen else color), 2 if chosen else 1))
        painter.setBrush(QColor("white"))
        painter.drawRect(QRectF(left, top + gap, right - left, bottom - top - 2 * gap))
        first = max(0, int(-left))
        count = min(round(right - left), self.width() + int(max(0, -left))) - first
        if count >= 2:
            half = (bottom - top) / 2 - gap - 3
            values = self._outline(clip, first * self.frames_per_pixel, count)
            scale = track.volume / 100 * half
            if len(values) >= 2:
                fill(painter, band(left + first, (top + bottom) / 2, [min(half, high * scale) for _low, high in values],
                                   [max(-half, low * scale) for low, _high in values]), color)
        painter.setPen(QColor(CATEGORY_COLORS[track.category] if track.category else TEXT))
        for corner, edge, fade in ((left, 1, clip.fade_in), (right, -1, clip.fade_out)):
            if fade:
                painter.drawLine(QPointF(corner, bottom - gap), QPointF(corner + edge * fade / self.frames_per_pixel, top + gap))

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


class MixPanel(QWidget):
    """Several recordings on one time axis; the originals are only read."""

    def __init__(self, workspace, player) -> None:
        super().__init__()
        self.workspace = workspace
        self._player = player
        self._saved: Mix = ()
        self._undo: list[tuple[Mix, tuple[int, int | None]]] = []
        self._redo: list[tuple[Mix, tuple[int, int | None]]] = []
        self._sources: set[wave.Source] = set()
        self._cache: Path | None = None
        self._rendered: tuple[Mix, Path] | None = None
        self.table = CueTable(on_select=self._choose, on_open=lambda path: self.add([path]), on_tag=workspace.tag)
        self.add_button = Button(tr("＋ 선택한 음원 추가"), self.add_selected, accent=True, compact=True)
        self.cut_button = Button(tr("＋ 컷 편집 중인 음원 추가"), self.add_cut, compact=True)
        self.file_button = Button(tr("＋ 다른 파일 추가…"), self.add_files, compact=True)
        side = QWidget()
        side.setFixedWidth(250)
        side.setLayout(column((self.table, 1), self.add_button, self.cut_button, self.file_button, spacing=5))
        arrange(QVBoxLayout(self), row(side, (self._build_editor(), 1), spacing=8))
        self._show_title()

    def _build_editor(self) -> Card:
        def small(text: str, command: Callable[[], object]) -> Button:
            return Button(text, command, compact=True, narrow=True)

        self.title = LineLabel(size=15, bold=True)
        self.view = MixView(on_change=self._apply)
        self.view.selected_changed.connect(self._selection_changed)
        self._mix_buttons = [Button("－", lambda: self.view.zoom(1 / 1.6), compact=True, narrow=True, width=30),
                             Button("＋", lambda: self.view.zoom(1.6), compact=True, narrow=True, width=30), small(tr("전체 보기"), self.view.fit)]
        lanes = QGridLayout()
        lanes.addWidget(self.view.heads, 0, 0)
        lanes.addWidget(self.view, 0, 1)
        lanes.addWidget(self.view.lanes_bar, 0, 2)
        lanes.addWidget(self.view.scrollbar, 1, 1)
        arrange(lanes, spacing=0)

        self.play_button = Button(tr("▶ 재생"), self.toggle, accent=True, compact=True, width=76)
        self.time_label = label(format_position(0), size=14, bold=True)
        self.time_label.setMinimumWidth(84)
        self.volume_slider = Slider(0, mixing.MAX_VOLUME, 100, width=130)
        self.volume_slider.moved.connect(lambda value: self.volume_entry.setText(f"{value:.0f}"))
        self.volume_slider.settled.connect(self._volume_chosen)
        self.volume_entry = Entry("100", width=48)
        self.volume_entry.committed.connect(self._volume_chosen)
        self.undo_button, self.redo_button = small(tr("실행 취소"), self.undo), small(tr("다시 실행"), self.redo)
        self.fields = {"offset": Entry(width=78), "fade_in": Entry(width=46), "fade_out": Entry(width=46)}
        texts = {"offset": tr("조각 시작"), "fade_in": tr("페이드 인 (초)"), "fade_out": tr("페이드 아웃 (초)")}
        clip = []
        for key, field in self.fields.items():
            field.committed.connect(self._clip_typed)
            clip += [label(texts[key], muted=True, size=12), field]
        parts = [small(tr("나누기"), self.split), small(tr("복제"), self.duplicate), small(tr("조각 삭제"), self.delete)]
        self._clip_controls = [*self.fields.values(), *parts]
        self.delete_track_button = small(tr("트랙 삭제"), self.delete_track)
        self.save_button = Button(tr("새 MP3로 저장"), self.save, accent=True, width=150)
        hint = label(tr("조각 드래그: 이동 · 양 끝 드래그: 길이 · 클릭: 재생 위치 · S: 나누기 · Ctrl+D: 복제 · Delete: 삭제 · Ctrl+휠: 확대"),
                     muted=True, size=12, wrap=True)
        return Card(layout=column(
            row((self.title, 1), *self._mix_buttons, spacing=4), (lanes, 1),
            row(self.play_button, self.time_label, label(tr("트랙 볼륨 (%)"), muted=True, size=12), self.volume_slider,
                self.volume_entry, 1, self.undo_button, self.redo_button),
            row(*clip, 1, *parts, self.delete_track_button, spacing=4), row((hint, 1), self.save_button),
            margins=(12, 8, 12, 10)))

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
        self.table.show_rows(self.workspace.rows(), tr("음원 파일이 없습니다.") if self.workspace.folder else tr("공연 음향 폴더를 선택하세요."))
        if self.table.selected not in self.workspace.tracks:
            self.table.select(None)

    def _show_title(self) -> None:
        clips = sum(len(track.clips) for track in self.mix)
        text = tr("트랙 {tracks}개 · 조각 {clips}개 · {time}", tracks=len(self.mix), clips=clips,
                  time=format_position(mixing.length(self.mix) / RATE)) if self.mix else tr("합칠 음원을 추가하세요.")
        self.title.setText(text + (" *" if self.has_unsaved else ""))

    def _selection_changed(self) -> None:
        track, clip = self._track(), self._clip()
        self.volume_entry.setText(f"{track.volume:g}" if track is not None else "100")
        self.volume_slider.set(track.volume if track is not None else 100)
        for key, field in self.fields.items():
            value = getattr(clip, key) / RATE if clip is not None else 0
            field.setText("" if clip is None else format_position(value) if key == "offset" else f"{round(value, 2):g}")
        if not self.playing:
            self.time_label.setText(format_position(self.view.cursor / RATE))
        self.update_controls()

    def update_controls(self) -> None:
        idle = not self.workspace.busy
        ready = idle and bool(self.mix)

        def allow(controls, condition: bool) -> None:
            for control in controls:
                control.setEnabled(condition)

        allow([self.play_button, self.save_button, *self._mix_buttons], ready and mixing.length(self.mix) > 0)
        allow([self.volume_slider, self.volume_entry, self.delete_track_button], ready and self._track() is not None)
        allow(self._clip_controls, ready and self._clip() is not None)
        allow([self.undo_button], idle and bool(self._undo))
        allow([self.redo_button], idle and bool(self._redo))
        free = not self.workspace.working
        allow([self.add_button], free and self.table.selected is not None)
        allow([self.cut_button], free and self.workspace.cut.recording is not None)
        allow([self.file_button], free)
        self.play_button.setText(tr("■ 정지") if self.playing else tr("▶ 재생"))

    def _apply(self, mix: Mix, selected: tuple[int, int | None]) -> None:
        if self.workspace.busy:
            self.view.show_mix(self.mix, self.view.selected)
            return
        self._undo.append((self.mix, self.view.selected))
        self._redo.clear()
        self._show(mix, selected)
        self._release_sources()

    def _show(self, mix: Mix, selected: tuple[int, int | None]) -> None:
        self.stop()
        index = max(0, min(selected[0], len(mix) - 1))
        self.view.show_mix(mix, (index, selected[1]))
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

    def add_selected(self) -> None:
        if self.table.selected is not None:
            self.add([self.table.selected])

    def add_files(self) -> None:
        chosen = pick_files(self, tr("트랙으로 추가할 파일"), [
            (tr("음원 / 영상 파일"), "*.wav *.mp3 *.m4a *.aac *.flac *.ogg *.opus *.wma *.aiff *.aif *.mp4 *.mkv *.webm *.mov"),
            (tr("모든 파일"), "*")])
        if chosen:
            self.add(chosen)

    def add(self, paths: list[Path]) -> None:
        """Decode recordings and put each on a new track at the cursor."""
        if self.workspace.working:
            self.workspace.status.setText(tr("진행 중인 작업을 완료하거나 취소한 뒤 다시 시도하세요."))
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

    def _volume_chosen(self) -> None:
        track = self._track()
        if track is None:
            return
        try:
            volume = bounded_number(self.volume_entry.text(), tr("트랙 볼륨 (%)"), 0, mixing.MAX_VOLUME)
        except AppError as exc:
            self.workspace.status.setText(str(exc))
            self._selection_changed()
            return
        if volume != track.volume:
            self._apply(mixing.change_track(self.mix, self.view.selected[0], volume=volume), self.view.selected)

    def _clip_typed(self) -> None:
        clip = self._clip()
        if clip is None:
            return
        try:
            offset, fade_in, fade_out = (round(parse_position(self.fields[key].text()) * RATE)
                                         for key in ("offset", "fade_in", "fade_out"))
        except AppError as exc:
            self.workspace.status.setText(str(exc))
            self._selection_changed()
            return

        def same(typed: int, value: int, digits: int) -> bool:
            """Fields are rounded for display: a field left alone must not move the clip."""
            return abs(typed - value) <= RATE * 10 ** -digits / 2 + 1

        changed = replace(clip, offset=clip.offset if same(offset, clip.offset, 3) else offset).faded(
            clip.fade_in if same(fade_in, clip.fade_in, 2) else fade_in, clip.fade_out if same(fade_out, clip.fade_out, 2) else fade_out)
        if changed != clip:
            self._apply(mixing.change_clip(self.mix, *self.view.selected, changed), self.view.selected)
        else:
            self._selection_changed()

    def split(self) -> None:
        clip = self._clip()
        if clip is None:
            return
        parts = mixing.split(clip, self.view.cursor)
        if len(parts) == 1:
            self.workspace.status.setText(tr("조각 안에서 나눌 위치를 먼저 클릭하세요."))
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

    def shortcut(self, key: Qt.Key, control: bool) -> Callable[[], None] | None:
        if not self.mix and not self._undo:
            return None
        return ({Qt.Key.Key_Z: self.undo, Qt.Key.Key_Y: self.redo, Qt.Key.Key_S: self.save, Qt.Key.Key_D: self.duplicate} if control else {
            Qt.Key.Key_Space: self.toggle, Qt.Key.Key_Delete: self.delete, Qt.Key.Key_Backspace: self.delete, Qt.Key.Key_S: self.split,
            Qt.Key.Key_Home: lambda: self.view.set_cursor(0), Qt.Key.Key_End: lambda: self.view.set_cursor(mixing.length(self.mix))}).get(key)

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
        self.time_label.setText(format_position(position))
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
        destination = pick_mp3(self, tr("새 MP3로 저장"), (self.workspace.folder or Path.home()) / tr("{name}_합본.mp3", name=self.mix[0].name))
        if destination is None:
            return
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
            self.workspace.status.setText(tr("저장 완료 · {name}", name=path.name))

        self.workspace.start(work, done, tr("MP3로 저장하는 중…"), critical=True)

    def release(self) -> None:
        self._player.close()
        self.view.show_mix((), (0, None))  # It may be painted once more before it is deleted.
        self.view.forget()
        for source in self._sources:
            source.close()
        self._sources.clear()
        if self._cache is not None:
            scene_cache.clear(self._cache)
