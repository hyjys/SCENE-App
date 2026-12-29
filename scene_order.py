"""The operator's running order: any cue, in script order, as often as it is needed.

The list only refers to files, so moving, repeating or removing an entry never
touches a recording or its settings. It is stored in the show folder's
``.scene-order.json`` from the first change on; until then it follows the
numbered list, including files added later.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import QPoint, QPointF, Qt, QTimer
from PySide6.QtWidgets import QAbstractItemView, QDialog, QFrame, QLabel, QListWidget, QVBoxLayout

from backend import AppError
from i18n import tr
from scene_comments import CommentOrderDialog, ask_script
from scene_library import match_cue_order, read_cue_order, write_cue_order
from scene_tasks import every
from ui_theme import ACCENT, CATEGORY_TINTS, Button, Card, Rows, arrange, ask, breakable, label, popup, row


@dataclass(eq=False)  # Two entries for one file are still different entries.
class OrderEntry:
    key: str           # Path relative to the show folder, as stored.
    path: Path | None  # None while the file is missing; its place is kept.
    row: Card | None = None
    handle: _Handle | None = None


class _Handle(QLabel):
    """The entry's number, which is dragged to move it."""

    def __init__(self, order: CueOrderList, entry: OrderEntry) -> None:
        super().__init__()
        self._order, self._entry = order, entry
        self.setCursor(Qt.CursorShape.SizeVerCursor)
        self.setMinimumWidth(36)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._order.drag_start(self._entry, event.globalPosition())

    def mouseMoveEvent(self, event) -> None:
        self._order.drag_move(event.globalPosition())

    def mouseReleaseEvent(self, event) -> None:
        self._order.drag_end(event.globalPosition())


class _MissingRow(Card):
    def __init__(self, order: CueOrderList, entry: OrderEntry) -> None:
        super().__init__(CATEGORY_TINTS[None], 6)
        self._order, self._entry = order, entry
        self.box = row((label(breakable(tr("파일 없음 · {name}", name=entry.key)), muted=True, wrap=True), 1), margins=(8, 10, 8, 10))
        self.setLayout(self.box)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._order.select(self._entry)

    def contextMenuEvent(self, event) -> None:
        self._order.select(self._entry)
        popup(self, event.globalPos(), self._order.menu_actions(self._entry))


class CueOrderList(Rows):
    """Script-order view of the stage panel, which supplies playback and row controls."""

    EDGE = 34  # px from the list's edge where a drag starts to scroll.

    def __init__(self, panel) -> None:
        super().__init__()
        self.panel = panel
        self.folder: Path | None = None
        self.tracks: list[Path] = []
        self.entries: list[OrderEntry] = []
        self.selected: OrderEntry | None = None
        self.customized = False
        self.active = False
        self.dialog: QDialog | None = None
        self._unreadable = False
        self._rendered = False
        self._drag: OrderEntry | None = None
        self._drag_from = self._drag_at = QPointF()
        self._moving = False
        self._marker = QFrame(self.body)
        self._marker.setStyleSheet(f"background: {ACCENT};")
        self._marker.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self._marker.hide()
        self._scroll_timer = every(self, 30, self._scroll_while_dragging)

    # Loading and drawing

    def load(self, folder: Path, tracks: list[Path]) -> str:
        """Read a show's order; a damaged file is reported, not fatal to the show."""
        problem = ""
        self._unreadable = False
        try:
            keys = read_cue_order(folder)
        except AppError as exc:
            keys, problem, self._unreadable = None, str(exc), True
        self.customized = keys is not None
        if keys is None:
            keys = [path.relative_to(folder).as_posix() for path in tracks]
        paths = match_cue_order(keys, folder, tracks)
        unchanged = (self.folder == folder
                     and [(entry.key, entry.path) for entry in self.entries] == list(zip(keys, paths)))
        self.folder, self.tracks = folder, tracks
        if not unchanged:
            self._cancel_drag()
            self.selected = None
            self.entries = [OrderEntry(key, path) for key, path in zip(keys, paths)]
            self._rendered = False
        if self.active:
            self.show_entries()
        return problem

    def show_entries(self) -> None:
        """Rows are built when the view is first opened: a large show takes a moment."""
        self.active = True
        if not self._rendered:
            self.clear()
            for entry in self.entries:
                self._draw(entry)
            self._rendered = True
            self._arrange()

    def _draw(self, entry: OrderEntry) -> None:
        if entry.path is None:
            entry.row = _MissingRow(self, entry)
        else:
            from scene_cue_panel import TrackRow
            title = entry.path.stem
            if entry.path.parent != self.folder:
                title = f"{entry.path.parent.relative_to(self.folder).as_posix()} / {title}"
            entry.row = TrackRow(self.panel, entry.path, title, entry)
        entry.handle = _Handle(self, entry)
        entry.row.box.insertWidget(0, entry.handle)

    def _arrange(self) -> None:
        for index, entry in enumerate(self.entries):
            if self.rows.indexOf(entry.row) != index:
                self.rows.insertWidget(index, entry.row)
            entry.handle.setText(f"≡ {index + 1}")
        if not self.entries and not self.rows.count():
            self.rows.addWidget(label(tr("＋ 추가를 눌러 대본에 나오는 순서대로 음원을 넣으세요."), muted=True, wrap=True))
        self._show_selection()

    def rows_of(self, path: Path) -> list[Card]:
        return [entry.row for entry in self.entries if entry.path == path and entry.row is not None] if self._rendered else []

    # Selection

    def select(self, entry: OrderEntry | None) -> None:
        self.selected = entry
        self._show_selection()

    def follow(self, path: Path, entry: OrderEntry | None = None) -> None:
        """Mark the pressed entry, or the next use of a cue started from the script."""
        if entry is None and self.selected in self.entries and self.selected.path == path:
            return
        if entry is None:
            start = self.entries.index(self.selected) + 1 if self.selected in self.entries else 0
            entry = next((e for e in self.entries[start:] + self.entries[:start] if e.path == path), None)
            self.select(entry)
            self._reveal(entry)
        else:
            self.select(entry)

    def _show_selection(self) -> None:
        if self._rendered:
            for entry in self.entries:
                entry.row.set_selected(entry is self.selected)
        self.panel.refresh_order_tools()

    def _reveal(self, entry: OrderEntry | None) -> None:
        """Scroll an entry into view together with the one after it."""
        if entry is not None and self.active and self._rendered:
            following = self.entries[min(self.entries.index(entry) + 1, len(self.entries) - 1)]
            # New rows get their place when the layout has run.
            QTimer.singleShot(0, entry.row, lambda: (self.ensureWidgetVisible(following.row, 0, 4), self.ensureWidgetVisible(entry.row, 0, 4)))

    # Editing

    def move(self, entry: OrderEntry, index: int) -> None:
        index = max(0, min(len(self.entries) - 1, index))
        if self.entries.index(entry) != index:
            self.entries.remove(entry)
            self.entries.insert(index, entry)
            self._changed(entry)

    def step(self, offset: int) -> None:
        if self.selected:
            self.move(self.selected, self.entries.index(self.selected) + offset)

    def insert(self, paths: list[Path], after: OrderEntry | None = None) -> None:
        """Add cues after an entry, or at the end; the last one added becomes selected."""
        index = self.entries.index(after) + 1 if after in self.entries else len(self.entries)
        added = [OrderEntry(path.relative_to(self.folder).as_posix(), path) for path in paths]
        if added:
            if not self.entries:
                self._rendered = False  # Replaces the hint shown in an empty list.
            self.entries[index:index] = added
            if self._rendered:
                for entry in added:
                    self._draw(entry)
            self._changed(added[-1])

    def duplicate(self) -> None:
        if self.selected and self.selected.path:
            self.insert([self.selected.path], self.selected)

    def remove(self) -> None:
        if self.selected:
            index = self.entries.index(self.selected)
            entry = self.entries.pop(index)
            if self._rendered:
                self.rows.removeWidget(entry.row)
                entry.row.hide()
                entry.row.deleteLater()
            self._changed(self.entries[min(index, len(self.entries) - 1)] if self.entries else None)

    def replace_all(self, *, fill: bool) -> None:
        """Start over from the numbered list, or from nothing."""
        question = (tr("대본순 목록을 번호순으로 다시 채울까요? 지금 순서는 사라집니다.") if fill
                    else tr("대본순 목록을 모두 비울까요? 음원 파일은 그대로 남습니다."))
        self.replace_with(self.tracks if fill else [], question=question)

    def replace_with(self, paths: list[Path], *, question: str = "", parent=None) -> bool:
        """Swap the whole order, asking first if the operator has arranged one."""
        question = question or tr("지금 대본순 목록을 새 순서로 바꿀까요? 지금 순서는 사라집니다.")
        if self.customized and not ask(parent or self, tr("대본순 목록"), question):
            return False
        self.entries = [OrderEntry(path.relative_to(self.folder).as_posix(), path) for path in paths]
        self._rendered = False
        self._changed(None)
        return True

    def _changed(self, selected: OrderEntry | None) -> None:
        self.selected = selected
        self.customized = True
        if self.active:
            if self._rendered:
                self._arrange()
            else:
                self.show_entries()
            self._reveal(selected)
        try:
            write_cue_order(self.folder, [entry.path.relative_to(self.folder).as_posix() if entry.path else entry.key
                                          for entry in self.entries], keep_previous=self._unreadable)
            self._unreadable = False
        except (AppError, OSError) as exc:
            self.panel._error(AppError(tr("대본순 목록을 저장하지 못했습니다.\n{error}", error=exc)))

    def menu_actions(self, entry: OrderEntry) -> list[tuple[str, Callable[[], object]] | None]:
        actions = [(tr("위로 이동"), lambda: self.step(-1)), (tr("아래로 이동"), lambda: self.step(1))]
        if entry.path:
            actions.append((tr("바로 아래에 한 번 더 넣기"), self.duplicate))
        return [*actions, (tr("목록에서 빼기"), self.remove), None,
                (tr("번호순으로 다시 채우기…"), lambda: self.replace_all(fill=True)),
                (tr("목록 비우기…"), lambda: self.replace_all(fill=False))]

    # Dragging the number handle

    def drag_start(self, entry: OrderEntry, position: QPointF) -> None:
        self.select(entry)
        self._drag, self._drag_from, self._moving = entry, position, False

    def drag_move(self, position: QPointF) -> None:
        if self._drag is None:
            return
        self._drag_at = position
        if not self._moving and abs(position.y() - self._drag_from.y()) < 4:
            return  # A plain click only selects.
        self._moving = True
        self._place_marker()
        self._scroll_timer.start()

    def drag_end(self, position: QPointF) -> None:
        entry, moving = self._drag, self._moving
        self._drag_at = position
        gap = self._gap() if moving else 0
        self._cancel_drag()
        if entry is not None and moving:
            index = self.entries.index(entry)
            self.move(entry, gap if gap <= index else gap - 1)

    def _gap(self) -> int:
        """The gap between rows nearest the pointer; 0 is above the first."""
        y = self.body.mapFromGlobal(self._drag_at).y()
        return sum(entry.row.geometry().center().y() < y for entry in self.entries)

    def _place_marker(self) -> None:
        gap = self._gap()
        y = self.entries[gap].row.y() - 4 if gap < len(self.entries) else self.entries[-1].row.geometry().bottom() + 2
        self._marker.setGeometry(4, max(0, y), self.body.width() - 8, 3)
        self._marker.show()
        self._marker.raise_()

    def _scroll_while_dragging(self) -> None:
        """Keep scrolling at the edge, even while the pointer rests there."""
        y = self.viewport().mapFromGlobal(self._drag_at).y()
        direction = -1 if y < self.EDGE else 1 if y > self.viewport().height() - self.EDGE else 0
        if direction:
            bar = self.verticalScrollBar()
            bar.setValue(bar.value() + direction * 12)
            self._place_marker()

    def _cancel_drag(self) -> None:
        self._drag, self._moving = None, False
        self._scroll_timer.stop()
        self._marker.hide()

    # Adding cues

    def open_comments(self) -> None:
        """Fill the order from the open Word script, or from one the operator picks."""
        if not self.tracks:
            self.panel._error(AppError(tr("음원 폴더를 먼저 선택하세요.")))
            return
        path = self.panel.script_path() or ask_script(self)
        if path is None:
            return
        try:
            dialog = CommentOrderDialog(self, path)
        except AppError as exc:
            self.panel._error(exc)
            return
        self._open(dialog)

    def open_dialog(self) -> None:
        if self.folder is not None:
            self._open(AddCuesDialog(self))

    def _open(self, dialog: QDialog) -> None:
        if self.dialog is not None:
            self.dialog.close()
        self.dialog = dialog
        dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        dialog.destroyed.connect(lambda _dialog=None: self._forget(dialog))
        dialog.show()

    def _forget(self, dialog: QDialog) -> None:
        if self.dialog is dialog:
            self.dialog = None


class AddCuesDialog(QDialog):
    """Stays open beside the list, so that several cues can be added in turn."""

    def __init__(self, order: CueOrderList) -> None:
        super().__init__(order)
        self.order, self.tracks = order, list(order.tracks)
        self.setWindowTitle(tr("대본순에 음원 추가"))
        self.resize(460, 520)
        self.choices = QListWidget()
        self.choices.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.choices.addItems([""] * len(self.tracks))
        self.choices.itemActivated.connect(lambda _item: self.add())  # Enter or a double click.
        self._describe()
        arrange(QVBoxLayout(self),
                label(tr("선택한 줄 바로 아래에 넣습니다. 같은 음원을 여러 번 넣을 수 있습니다."), muted=True, size=12, wrap=True),
                (self.choices, 1), Button(tr("추가"), self.add, accent=True), margins=(16, 14, 16, 14), spacing=10)

    def _describe(self) -> None:
        uses = Counter(entry.path for entry in self.order.entries)
        for index, path in enumerate(self.tracks):
            note = tr("{count}번 넣음", count=uses[path]) if uses[path] else tr("아직 없음")
            self.choices.item(index).setText(f"{path.relative_to(self.order.folder).as_posix()}  ·  {note}")

    def add(self) -> None:
        if self.tracks != self.order.tracks:
            self.close()  # Another show was opened meanwhile.
            return
        picked = sorted(index.row() for index in self.choices.selectedIndexes())
        if picked:
            self.order.insert([self.tracks[index] for index in picked], self.order.selected)
            self._describe()
