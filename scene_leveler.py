"""The editor's loudness table: compare a show's cues and convert a group to match."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path
import tkinter as tk

import customtkinter as ctk

from backend import AppError
from i18n import tr
from scene_library import BACKUP_FOLDER, BGM, CATEGORIES, SFX, Replacement, bounded_number, file_signature
from scene_loudness import (TARGET_RANGE, Loudness, Plan, Track, analyze, match_loudness, plan, suggested_target, undo)
from scene_wave_view import Column, CueRow, CueTable, draw_overview, shorten
from ui_theme import CATEGORY_COLORS, CATEGORY_LABELS, CATEGORY_TINTS, CATEGORY_WAVES, MUTED, TEXT, button, font, label


class _Group:
    """Controls for one category: its target loudness and its convert button."""

    def __init__(self, parent, column: int, category: str, panel: LoudnessPanel) -> None:
        self.category, self.panel = category, panel
        self.chosen = False  # Whether the operator typed a target.
        card = ctk.CTkFrame(parent, fg_color=CATEGORY_TINTS[category], corner_radius=8)
        card.grid(row=0, column=column, sticky="ew", padx=(0, 5) if column == 0 else (5, 0))
        card.columnconfigure(1, weight=1)
        self.title_var = tk.StringVar(card)
        title = label(card, textvariable=self.title_var, size=14, bold=True)
        title.configure(text_color=CATEGORY_COLORS[category])
        title.grid(row=0, column=0, columnspan=2, sticky="ew", padx=12, pady=(8, 0))
        self.summary_var = tk.StringVar(card)
        label(card, textvariable=self.summary_var, muted=True, size=12).grid(row=1, column=0, columnspan=2, sticky="ew", padx=12)
        row = ctk.CTkFrame(card, fg_color="transparent")
        row.grid(row=2, column=0, columnspan=2, sticky="ew", padx=12, pady=(4, 10))
        label(row, text=tr("목표 음량"), size=12).pack(side="left", padx=(0, 6))
        self.target_var = tk.StringVar(card)
        self.entry = ctk.CTkEntry(row, textvariable=self.target_var, width=66, height=28, font=font(12))
        self.entry.pack(side="left")
        self.entry.bind("<KeyRelease>", self._typed)
        label(row, text="LUFS", size=12, muted=True).pack(side="left", padx=(4, 6))
        self.auto_button = button(row, text=tr("자동"), compact=True, width=54, command=self.suggest)
        self.auto_button.pack(side="left")
        self.match_button = button(row, text=tr("{category}끼리 맞추기", category=CATEGORY_LABELS[category]), accent=True,
                                   compact=True, width=130, command=lambda: panel.match(category))
        color = CATEGORY_COLORS[category]
        self.match_button.configure(fg_color=color, hover_color=color)
        self.match_button.pack(side="right")

    def _typed(self, _event=None) -> None:
        self.chosen = True
        self.panel.refresh()

    def suggest(self) -> None:
        """Return to the group's middle loudness, which changes the fewest files."""
        self.chosen = False
        target = suggested_target(self.panel.group(self.category))
        self.target_var.set("" if target is None else f"{target:g}")
        self.panel.refresh()

    def target(self) -> float | None:
        try:
            return bounded_number(self.target_var.get(), tr("목표 음량"), *TARGET_RANGE)
        except AppError:
            return None


class LoudnessPanel(ctk.CTkFrame):
    """Shows every cue on the same scale, before and after matching its group."""

    def __init__(self, parent, workspace) -> None:
        super().__init__(parent, fg_color="transparent")
        self.workspace = workspace
        self.tracks: dict[Path, Track] = {}
        self._measured: dict[tuple[Path, tuple[int, int]], Loudness] = {}
        self._plans: dict[Path, Plan | None] = {}
        self._history: list[list[Replacement]] = []
        self.columnconfigure(0, weight=1)
        self.rowconfigure(1, weight=1)
        cards = ctk.CTkFrame(self, fg_color="transparent")
        cards.grid(row=0, column=0, sticky="ew", pady=(0, 8))
        cards.columnconfigure((0, 1), weight=1, uniform="cards")
        self.groups = {category: _Group(cards, index, category, self) for index, category in enumerate(CATEGORIES)}
        self.table = CueTable(self, on_tag=workspace.tag, row_height=44, columns=(
            Column(tr("지금 음파"), 190, lambda canvas, row, box: self._draw_wave(canvas, row, box, False)),
            Column(tr("맞춘 뒤"), 190, lambda canvas, row, box: self._draw_wave(canvas, row, box, True)),
            Column(tr("음량 (LUFS)"), 90, self._draw_level),
            Column(tr("변화"), 76, self._draw_change),
            Column(tr("상태"), 176, self._draw_status)))
        self.table.grid(row=1, column=0, sticky="nsew")
        footer = ctk.CTkFrame(self, fg_color="transparent")
        footer.grid(row=2, column=0, sticky="ew", pady=(6, 4))
        footer.columnconfigure(0, weight=1)
        note = label(footer, muted=True, size=12, justify="left", wraplength=560,
                     text=tr("같은 딱지끼리 들리는 크기(LUFS)를 맞춰 MP3로 변환합니다. 원본은 {folder} 폴더에 보관하고, 기존 증폭 설정은 100%로 되돌립니다.",
                             folder=BACKUP_FOLDER))
        note.grid(row=0, column=0, sticky="ew")
        footer.bind("<Configure>", lambda event: note.configure(
            wraplength=max(200, event.width / self._get_widget_scaling() - 270)), add="+")
        self.measure_button = button(footer, text=tr("음량 다시 분석"), compact=True, width=120, command=lambda: self.measure(True))
        self.measure_button.grid(row=0, column=1, padx=6)
        self.undo_button = button(footer, text=tr("마지막 맞추기 되돌리기"), compact=True, width=150, command=self.undo)
        self.undo_button.grid(row=0, column=2)

    # Measurements -------------------------------------------------------------

    def reset(self) -> None:
        """Start over for another show folder."""
        self.tracks = {}
        self._measured.clear()
        self._history.clear()
        for group in self.groups.values():
            group.chosen = False

    def show_tracks(self) -> None:
        workspace = self.workspace
        self.tracks = {path: self._known(path) for path in workspace.tracks}
        order = {BGM: 0, SFX: 1, None: 2}
        rows = [CueRow(path, workspace.categories[path], self._place(path))
                for path in sorted(workspace.tracks, key=lambda path: order[workspace.categories[path]])]
        self.table.show(rows, tr("음원 파일이 없습니다.") if workspace.folder else tr("공연 음향 폴더를 선택하세요."))
        for group in self.groups.values():
            if not group.chosen:
                group.suggest()
        self.refresh()

    def _place(self, path: Path) -> str:
        """Heading of a row: its category, since matching works across subfolders."""
        category = self.workspace.categories[path]
        return tr("딱지 없음 · 맞추기에서 제외") if category is None else CATEGORY_LABELS[category]

    def _known(self, path: Path) -> Track:
        track = Track(path, self.workspace.categories[path], self.workspace.amplifications[path])
        try:
            loudness = self._measured.get((path, file_signature(path)))
        except OSError as exc:
            return replace(track, error=str(exc))
        previous = self.tracks.get(path)
        error = previous.error if previous is not None and loudness is None else ""
        return replace(track, loudness=loudness, error=error)

    def group(self, category: str) -> list[Track]:
        return [track for track in self.tracks.values() if track.category == category]

    def measure(self, again: bool = False) -> None:
        """Measure files that are new or have changed; everything when asked again."""
        if self.workspace.busy or self.workspace.folder is None:
            return
        if again:
            self._measured.clear()
            self.tracks = {path: replace(track, loudness=None, error="") for path, track in self.tracks.items()}
        pending = [track for track in self.tracks.values() if track.loudness is None and not track.error]
        if not pending:
            return
        self.refresh()

        def work(batch) -> list[tuple[Track, tuple[int, int] | None]]:
            signatures = {}
            for track in pending:
                try:
                    signatures[track.path] = file_signature(track.path)
                except OSError:
                    pass  # The meter reports the missing file.
            return [(track, signatures.get(track.path)) for track in analyze(pending, batch)]

        self.workspace.start(work, self._analyzed, tr("음량을 분석하는 중… ({count}개)", count=len(pending)), batch=True)

    def _analyzed(self, results: list[tuple[Track, tuple[int, int] | None]]) -> None:
        for track, signature in results:
            if track.loudness is not None and signature is not None:
                self._measured[track.path, signature] = track.loudness
            elif track.path in self.tracks:
                self.tracks[track.path] = replace(self.tracks[track.path], error=track.error)
        self.show_tracks()
        failed = sum(bool(track.error) for track, _signature in results)
        self.workspace.status_var.set(
            tr("음량 분석 완료 · 읽지 못한 파일 {count}개", count=failed) if failed else tr("음량 분석 완료"))

    # Plan ---------------------------------------------------------------------

    def refresh(self) -> None:
        """Recalculate the table for the current targets."""
        targets = {category: group.target() for category, group in self.groups.items()}
        self._plans = {}
        for path, track in self.tracks.items():
            target = targets.get(track.category)
            self._plans[path] = plan(track, target) if target is not None else None
        for category, group in self.groups.items():
            tracks = self.group(category)
            group.title_var.set(tr("{category} {count}개", category=CATEGORY_LABELS[category], count=len(tracks)))
            levels = [track.loudness.level for track in tracks if track.measurable]
            if targets[category] is None and group.chosen:
                summary = tr("{minimum}~{maximum} LUFS 범위로 입력하세요.", minimum=f"{TARGET_RANGE[0]:g}", maximum=f"{TARGET_RANGE[1]:g}")
            elif levels:
                summary = tr("음량 {low} ~ {high} LUFS · 변환할 파일 {count}개", low=f"{min(levels):.1f}",
                             high=f"{max(levels):.1f}", count=len(self._pending(category)))
            else:
                summary = tr("분석한 음원이 없습니다.")
            group.summary_var.set(summary)
        self.table.redraw_soon()
        self.update_controls()

    def _pending(self, category: str) -> list[Plan]:
        plans = (self._plans.get(track.path) for track in self.group(category))
        return [item for item in plans if item is not None and (not item.skip or item.track.amplification != 100)]

    def update_controls(self) -> None:
        busy, working = self.workspace.busy, self.workspace.working
        self.table.redraw_soon()
        for category, group in self.groups.items():
            ready = bool(self.group(category)) and not busy
            for control in (group.entry, group.auto_button):
                control.configure(state="normal" if ready else "disabled")
            group.match_button.configure(state="normal" if self._pending(category) and not working else "disabled")
        self.measure_button.configure(state="normal" if self.tracks and not working else "disabled")
        self.undo_button.configure(state="normal" if self._history and not working else "disabled")

    # Conversion ---------------------------------------------------------------

    def _blocked_by_cut(self, paths: Sequence[Path]) -> bool:
        """An unsaved cut belongs to the current file, so it must be settled first."""
        cut = self.workspace.cut
        if cut.recording is None or cut.recording.path not in paths:
            return False
        if cut.has_unsaved:
            self.workspace.on_error(tr("컷 편집 중인 음원을 먼저 저장하거나 편집을 취소하세요: {name}", name=cut.recording.path.name))
            return True
        cut.unload()
        return False

    def match(self, category: str) -> None:
        group, name = self.groups[category], CATEGORY_LABELS[category]
        plans, target = self._pending(category), group.target()
        if not plans or target is None or self.workspace.working or self._blocked_by_cut([p.track.path for p in plans]):
            return
        if not self.workspace.confirm(
                tr("음파 크기 맞추기"),
                tr("{category} {count}개를 {target} LUFS에 맞춰 MP3로 변환하고 원본과 바꿉니다.\n원본은 각 폴더의 {folder} 안에 보관하며, 바로 되돌릴 수 있습니다.",
                   category=name, count=len(plans), target=f"{target:g}", folder=BACKUP_FOLDER)):
            return

        def done(finished: list[tuple[Replacement, Track]]) -> None:
            for change, track in finished:
                self._measured[track.path, change.signature] = track.loudness
            self._history.append([change for change, _track in finished])
            # Matching must not move the target that the group was matched to.
            group.chosen = True
            self.workspace.reload()
            self.workspace.status_var.set(tr("{category} {count}개의 음파 크기를 맞췄습니다. 원본은 {folder} 폴더에 있습니다.",
                                             category=name, count=len(finished), folder=BACKUP_FOLDER))

        self.workspace.start(lambda batch: match_loudness(plans, target, batch), done,
                             tr("음파 크기를 맞춰 변환하는 중… ({count}개)", count=len(plans)), critical=True, batch=True)

    def undo(self) -> None:
        if not self._history or self.workspace.working:
            return
        changes = self._history[-1]
        if self._blocked_by_cut([change.output for change in changes]):
            return

        def done(problems: list[str]) -> None:
            self._history.pop()
            self.workspace.reload()
            self.workspace.status_var.set(tr("{count}개를 맞추기 전 원본으로 되돌렸습니다.", count=len(changes) - len(problems)))
            if problems:
                self.workspace.on_error("\n".join(problems))

        self.workspace.start(lambda _runner: undo(changes), done, tr("원본으로 되돌리는 중…"), critical=True)

    # Table cells --------------------------------------------------------------

    def _draw_wave(self, canvas: tk.Canvas, row: CueRow, box, after: bool) -> None:
        track, item = self.tracks.get(row.path), self._plans.get(row.path)
        if track is None or track.loudness is None or (after and item is None):
            return
        left, top, right, bottom = box
        gap = self.table.px(4)
        gain = 10 ** (item.gain / 20) if after and item is not None and not item.skip else 1.0
        draw_overview(canvas, track.loudness.shape, gain, (left + gap, top + gap, right - gap, bottom - gap),
                      CATEGORY_WAVES[row.category])

    def _text(self, canvas: tk.Canvas, box, text: str, color: str = TEXT, *, bold: bool = False) -> None:
        left, top, right, bottom = box
        face = self.table.text_font(12, "bold" if bold else "normal")
        canvas.create_text((left + right) / 2, (top + bottom) / 2, fill=color, font=face,
                           text=shorten(text, face, right - left - self.table.px(6)))

    def _draw_level(self, canvas: tk.Canvas, row: CueRow, box) -> None:
        track = self.tracks.get(row.path)
        if track is not None and track.measurable:
            self._text(canvas, box, f"{track.loudness.level:.1f}", bold=True)

    def _draw_change(self, canvas: tk.Canvas, row: CueRow, box) -> None:
        item = self._plans.get(row.path)
        if item is not None and not item.skip:
            self._text(canvas, box, f"{item.gain:+.1f} dB", CATEGORY_COLORS[row.category])

    def _draw_status(self, canvas: tk.Canvas, row: CueRow, box) -> None:
        text, color = self.status(row.path)
        self._text(canvas, box, text, color)

    def status(self, path: Path) -> tuple[str, str]:
        track, item = self.tracks.get(path), self._plans.get(path)
        if track is None:
            return "", MUTED
        if track.error:
            return tr("읽을 수 없음"), "#b91c1c"
        if track.loudness is None:
            return (tr("분석 중…") if self.workspace.working else tr("분석 필요")), MUTED
        if track.loudness.silent:
            return tr("무음"), MUTED
        if track.category is None:
            return tr("딱지를 붙여 주세요"), MUTED
        if item is None:
            return tr("목표 음량 확인"), "#b91c1c"
        if item.skip:
            if track.amplification != 100:
                return tr("증폭 {percent}% → 100%", percent=f"{track.amplification:g}"), TEXT
            return tr("✓ 맞음"), "#15803d"
        if item.limited:
            needed = self.groups[track.category].target() - track.loudness.level
            return (tr("한계까지만 키움") if item.gain < needed - .05 else tr("변환 예정 · 피크 제한")), "#b45309"
        return tr("변환 예정"), TEXT
