"""The operator's running order: any cue, in script order, as often as it is needed.

The list only refers to files, so moving, repeating or removing an entry never
touches a recording or its settings. It is stored in the show folder's
``.scene-order.json`` from the first change on; until then it follows the
numbered list, including files added later.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from pathlib import Path
import tkinter as tk
from tkinter import messagebox

import customtkinter as ctk

from backend import AppError
from i18n import tr
from scene_comments import CommentOrderDialog, ask_script
from scene_library import match_cue_order, read_cue_order, write_cue_order
from ui_theme import ACCENT, BACKGROUND, CATEGORY_TINTS, FONT_FAMILY, button, font, label


@dataclass(eq=False)  # Two entries for one file are still different entries.
class OrderEntry:
    key: str           # Path relative to the show folder, as stored.
    path: Path | None  # None while the file is missing; its place is kept.
    row: ctk.CTkFrame | None = None
    badge: ctk.CTkButton | None = None
    handle: ctk.CTkLabel | None = None


class CueOrderList(ctk.CTkScrollableFrame):
    """Script-order view of the stage panel, which supplies playback and row controls."""

    EDGE = 34  # px from the list's edge where a drag starts to scroll.

    def __init__(self, parent, stage) -> None:
        super().__init__(parent, fg_color=BACKGROUND, corner_radius=8)
        self.columnconfigure(0, weight=1)
        self.stage = stage
        self.folder: Path | None = None
        self.tracks: list[Path] = []
        self.entries: list[OrderEntry] = []
        self.selected: OrderEntry | None = None
        self.customized = False
        self.active = False
        self.dialog: ctk.CTkToplevel | None = None
        self._unreadable = False
        self._rendered = False
        self._drag: OrderEntry | None = None
        self._drag_y = 0
        self._drag_timer = None
        self._marker = tk.Frame(self, height=3, bg=ACCENT)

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
            self.show()
        return problem

    def show(self) -> None:
        """Rows are built when the view is first opened: a large show takes a moment."""
        self.active = True
        if not self._rendered:
            for child in self.winfo_children():
                if child is not self._marker and not isinstance(child, ctk.CTkToplevel):
                    child.destroy()
            for entry in self.entries:
                self._draw(entry)
            self._rendered = True
            self._arrange()
        for path in {entry.path for entry in self.entries if entry.path}:
            self.show_category(path)

    def _draw(self, entry: OrderEntry) -> None:
        if entry.path is None:
            entry.row = ctk.CTkFrame(self, corner_radius=6, fg_color=CATEGORY_TINTS[None])
            entry.row.columnconfigure(1, weight=1)
            title = label(entry.row, text=tr("파일 없음 · {name}", name=entry.key), muted=True, wraplength=300, justify="left")
            title.grid(row=0, column=1, sticky="ew", padx=8, pady=10)
            for widget in (entry.row, title):
                widget.bind("<Button-1>", lambda _event: self.select(entry), add="+")
                widget.bind("<Button-3>", lambda event: self._missing_menu(event, entry), add="+")
        else:
            title = entry.path.stem
            if entry.path.parent != self.folder:
                title = f"{entry.path.parent.relative_to(self.folder).as_posix()} / {title}"
            entry.row, entry.badge = self.stage._make_track_row(self, entry.path, title=title, entry=entry)
        entry.handle = label(entry.row, muted=True, size=12, width=36, cursor="sb_v_double_arrow")
        entry.handle.grid(row=0, column=0, padx=(8, 0), pady=5, sticky="ns")  # Clear of the selection border.
        entry.handle.bind("<ButtonPress-1>", lambda event: self._drag_start(event, entry))
        entry.handle.bind("<B1-Motion>", self._drag_move)
        entry.handle.bind("<ButtonRelease-1>", self._drag_end)

    def _arrange(self) -> None:
        for index, entry in enumerate(self.entries):
            entry.row.grid(row=index, column=0, sticky="ew", pady=3)
            entry.handle.configure(text=f"≡ {index + 1}")
        if not self.entries:
            label(self, text=tr("＋ 추가를 눌러 대본에 나오는 순서대로 음원을 넣으세요."), muted=True, wraplength=400).grid(
                row=0, column=0, padx=12, pady=20)
        self._show_selection()

    def show_category(self, path: Path) -> None:
        if self._rendered:
            category = self.stage.category(path)
            for entry in self.entries:
                if entry.path == path and entry.badge.category != category:
                    entry.badge.set_category(category)
                    entry.row.configure(fg_color=CATEGORY_TINTS[category])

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
                width = 2 if entry is self.selected else 0
                if entry.row.cget("border_width") != width:
                    entry.row.configure(border_width=width, border_color=ACCENT)
        self.stage._refresh_order_tools()

    def _reveal(self, entry: OrderEntry | None) -> None:
        """Scroll an entry into view together with the one after it."""
        if entry is None or not (self.active and self._rendered):
            return
        self.update_idletasks()
        canvas, total = self._parent_canvas, max(1, self.winfo_height())
        following = self.entries[min(self.entries.index(entry) + 1, len(self.entries) - 1)].row
        top, bottom = entry.row.winfo_y(), following.winfo_y() + following.winfo_height()
        if top < canvas.canvasy(0):
            canvas.yview_moveto(top / total)
        elif bottom > canvas.canvasy(canvas.winfo_height()):
            canvas.yview_moveto(max(0, bottom - canvas.winfo_height()) / total)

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
            if entry.row is not None:
                entry.row.destroy()
            self._changed(self.entries[min(index, len(self.entries) - 1)] if self.entries else None)

    def replace_all(self, *, fill: bool) -> None:
        """Start over from the numbered list, or from nothing."""
        question = tr("대본순 목록을 번호순으로 다시 채울까요? 지금 순서는 사라집니다.") if fill else tr("대본순 목록을 모두 비울까요? 음원 파일은 그대로 남습니다.")
        self.replace_with(self.tracks if fill else [], question=question)

    def replace_with(self, paths: list[Path], *, question: str = "", parent=None) -> bool:
        """Swap the whole order, asking first if the operator has arranged one."""
        question = question or tr("지금 대본순 목록을 새 순서로 바꿀까요? 지금 순서는 사라집니다.")
        if self.customized and not messagebox.askyesno(tr("대본순 목록"), question, parent=parent or self.winfo_toplevel()):
            return False
        self.entries = [OrderEntry(path.relative_to(self.folder).as_posix(), path) for path in paths]
        self._rendered = False
        self._changed(None)
        return True

    def open_comments(self) -> None:
        """Fill the order from the open Word script, or from one the operator picks."""
        if not self.tracks:
            self.stage._error(AppError(tr("음원 폴더를 먼저 선택하세요.")))
            return
        path = self.stage.script_path() or ask_script(self.winfo_toplevel())
        if path is None:
            return
        if self.dialog is not None and self.dialog.winfo_exists():
            self.dialog.destroy()
        known = set(self.winfo_children())
        try:
            self.dialog = CommentOrderDialog(self, path)
        except AppError as exc:
            for child in set(self.winfo_children()) - known:
                child.destroy()  # The window that could not be filled.
            self.stage._error(exc)

    def _changed(self, selected: OrderEntry | None) -> None:
        self.selected = selected
        self.customized = True
        if self.active:
            if self._rendered:
                self._arrange()
            else:
                self.show()
            self._reveal(selected)
        try:
            write_cue_order(self.folder, [entry.path.relative_to(self.folder).as_posix() if entry.path else entry.key
                                          for entry in self.entries], keep_previous=self._unreadable)
            self._unreadable = False
        except (AppError, OSError) as exc:
            self.stage._error(AppError(tr("대본순 목록을 저장하지 못했습니다.\n{error}", error=exc)))

    def add_menu_items(self, menu: tk.Menu, entry: OrderEntry) -> None:
        self.select(entry)
        menu.add_command(label=tr("위로 이동"), command=lambda: self.step(-1))
        menu.add_command(label=tr("아래로 이동"), command=lambda: self.step(1))
        if entry.path:
            menu.add_command(label=tr("바로 아래에 한 번 더 넣기"), command=self.duplicate)
        menu.add_command(label=tr("목록에서 빼기"), command=self.remove)
        menu.add_separator()
        menu.add_command(label=tr("번호순으로 다시 채우기…"), command=lambda: self.replace_all(fill=True))
        menu.add_command(label=tr("목록 비우기…"), command=lambda: self.replace_all(fill=False))

    def _missing_menu(self, event, entry: OrderEntry) -> None:
        menu = tk.Menu(self, tearoff=False)
        self.add_menu_items(menu, entry)
        try:
            menu.tk_popup(event.x_root, event.y_root)
        finally:
            menu.grab_release()

    # Dragging the number handle

    def _drag_start(self, event, entry: OrderEntry) -> None:
        self.select(entry)
        self._drag, self._drag_y = entry, event.y_root

    def _drag_move(self, event) -> None:
        if self._drag is None:
            return
        self._drag_y = event.y_root
        self._place_marker()
        if self._drag_timer is None:
            self._scroll_while_dragging()

    def _gap(self) -> int:
        """The gap between rows nearest the pointer; 0 is above the first."""
        y = self._drag_y - self.winfo_rooty()
        return sum(entry.row.winfo_y() + entry.row.winfo_height() / 2 < y for entry in self.entries)

    def _place_marker(self) -> None:
        gap = self._gap()
        if gap < len(self.entries):
            y = self.entries[gap].row.winfo_y() - 3
        else:
            last = self.entries[-1].row
            y = last.winfo_y() + last.winfo_height()
        self._marker.place(x=0, y=max(0, y), relwidth=1)
        self._marker.lift()

    def _scroll_while_dragging(self) -> None:
        """Keep scrolling at the edge, even while the pointer rests there."""
        self._drag_timer = None
        if self._drag is None:
            return
        canvas = self._parent_canvas
        y = self._drag_y - canvas.winfo_rooty()
        direction = -1 if y < self.EDGE else 1 if y > canvas.winfo_height() - self.EDGE else 0
        if direction and canvas.yview() != (0.0, 1.0):
            canvas.yview_scroll(direction * 12, "units")
            self.update_idletasks()
            self._place_marker()
        self._drag_timer = self.after(30, self._scroll_while_dragging)

    def _drag_end(self, event) -> None:
        entry = self._drag
        if entry is None:
            return
        moved = self._drag_timer is not None  # A plain click only selects.
        self._drag_y = event.y_root
        gap = self._gap()
        self._cancel_drag()
        if moved:
            index = self.entries.index(entry)
            self.move(entry, gap if gap <= index else gap - 1)

    def _cancel_drag(self) -> None:
        self._drag = None
        self._marker.place_forget()
        if self._drag_timer is not None:
            self.after_cancel(self._drag_timer)
            self._drag_timer = None

    # Adding cues from the folder

    def open_dialog(self) -> None:
        if self.folder is None:
            return
        if self.dialog is not None and self.dialog.winfo_exists():
            self.dialog.focus_set()
            return
        dialog = self.dialog = ctk.CTkToplevel(self)
        dialog.title(tr("대본순에 음원 추가"))
        dialog.geometry("460x520")
        dialog.transient(self.winfo_toplevel())
        dialog.columnconfigure(0, weight=1)
        dialog.rowconfigure(1, weight=1)
        label(dialog, text=tr("선택한 줄 바로 아래에 넣습니다. 같은 음원을 여러 번 넣을 수 있습니다."), muted=True, size=12,
              wraplength=420, justify="left").grid(row=0, column=0, columnspan=2, sticky="ew", padx=16, pady=(14, 6))
        scale = self._get_widget_scaling()
        choices = tk.Listbox(dialog, selectmode="extended", activestyle="none", exportselection=False, relief="flat",
                             highlightthickness=1, highlightbackground="#c5d1e3", selectbackground=ACCENT,
                             selectforeground="white", font=(FONT_FAMILY, -round(13 * scale)))
        choices.grid(row=1, column=0, sticky="nsew", padx=(16, 0))
        scrollbar = ctk.CTkScrollbar(dialog, command=choices.yview)
        scrollbar.grid(row=1, column=1, sticky="ns", padx=(2, 12))
        choices.configure(yscrollcommand=scrollbar.set)
        tracks = list(self.tracks)

        def describe() -> None:
            uses = Counter(entry.path for entry in self.entries)
            for index, path in enumerate(tracks):
                count = uses[path]
                note = tr("{count}번 넣음", count=count) if count else tr("아직 없음")
                choices.insert(index, f"{path.relative_to(self.folder).as_posix()}  ·  {note}")

        def add(_event=None) -> None:
            picked = choices.curselection()
            if picked and self.folder and tracks == self.tracks:
                self.insert([tracks[index] for index in picked], self.selected)
                position = choices.yview()[0]
                choices.delete(0, "end")
                describe()
                choices.yview_moveto(position)
                choices.selection_set(picked[-1])
            elif tracks != self.tracks:
                dialog.destroy()  # Another show was opened meanwhile.

        describe()
        choices.bind("<Double-Button-1>", add)
        choices.bind("<Return>", add)
        button(dialog, text=tr("추가"), accent=True, command=add).grid(row=2, column=0, columnspan=2, sticky="ew", padx=16, pady=12)
        choices.focus_set()

    def destroy(self) -> None:
        self._cancel_drag()
        super().destroy()
