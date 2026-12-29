"""The editor's loudness table: compare a show's cues and convert a group to match."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QPainter
from PySide6.QtWidgets import QVBoxLayout, QWidget

from backend import AppError
from i18n import tr
from scene_library import BACKUP_FOLDER, BGM, CATEGORIES, SFX, Replacement, bounded_number, file_signature
from scene_loudness import (TARGET_RANGE, Loudness, Plan, Track, analyze, match_loudness, plan, suggested_target, undo)
from scene_wave_view import Column, CueRow, CueTable, draw_overview, write
from ui_theme import (CATEGORY_COLORS, CATEGORY_LABELS, CATEGORY_TINTS, CATEGORY_WAVES, MUTED, TEXT, Button, Card, Entry, LineLabel,
                      arrange, column, label, row, set_text_color)


class _Group(Card):
    """Controls for one category: its target loudness and its convert button."""

    def __init__(self, category: str, panel: LoudnessPanel) -> None:
        super().__init__(CATEGORY_TINTS[category])
        self.category, self.panel = category, panel
        self.chosen = False  # Whether the operator typed a target.
        self.title = LineLabel(size=14, bold=True)
        set_text_color(self.title, CATEGORY_COLORS[category])
        self.summary = LineLabel(muted=True, size=12)
        self.entry = Entry(width=66)
        self.entry.textEdited.connect(self._typed)
        self.auto_button = Button(tr("자동"), self.suggest, compact=True)
        self.match_button = Button(tr("{category}끼리 맞추기", category=CATEGORY_LABELS[category]), lambda: panel.match(category),
                                   compact=True, tag=category, width=130)
        self.setLayout(column(self.title, self.summary, row(label(tr("목표 음량"), size=12), self.entry, label("LUFS", size=12, muted=True),
                                                           self.auto_button, 1, self.match_button), margins=(12, 8, 12, 10), spacing=4))

    def _typed(self, _text: str) -> None:
        self.chosen = True
        self.panel.refresh()

    def suggest(self) -> None:
        """Return to the group's middle loudness, which changes the fewest files."""
        self.chosen = False
        target = suggested_target(self.panel.group(self.category))
        self.entry.setText("" if target is None else f"{target:g}")
        self.panel.refresh()

    def target(self) -> float | None:
        try:
            return bounded_number(self.entry.text(), tr("목표 음량"), *TARGET_RANGE)
        except AppError:
            return None


class LoudnessPanel(QWidget):
    """Shows every cue on the same scale, before and after matching its group."""

    def __init__(self, workspace) -> None:
        super().__init__()
        self.workspace = workspace
        self.tracks: dict[Path, Track] = {}
        self._measured: dict[tuple[Path, tuple[int, int]], Loudness] = {}
        self._plans: dict[Path, Plan | None] = {}
        self._history: list[list[Replacement]] = []
        self.groups = {category: _Group(category, self) for category in CATEGORIES}
        self.table = CueTable(on_tag=workspace.tag, row_height=44, columns=(
            Column(tr("지금 음파"), 190, lambda painter, row, box: self._draw_wave(painter, row, box, False)),
            Column(tr("맞춘 뒤"), 190, lambda painter, row, box: self._draw_wave(painter, row, box, True)),
            Column(tr("음량 (LUFS)"), 90, self._draw_level),
            Column(tr("변화"), 76, self._draw_change),
            Column(tr("상태"), 176, self._draw_status)))
        note = label(tr("같은 딱지끼리 들리는 크기(LUFS)를 맞춰 MP3로 변환합니다. 원본은 {folder} 폴더에 보관하고, 기존 증폭 설정은 100%로 되돌립니다.",
                        folder=BACKUP_FOLDER), muted=True, size=12, wrap=True)
        self.measure_button = Button(tr("음량 다시 분석"), lambda: self.measure(True), compact=True)
        self.undo_button = Button(tr("마지막 맞추기 되돌리기"), self.undo, compact=True)
        arrange(QVBoxLayout(self), row(*((group, 1) for group in self.groups.values()), spacing=10), (self.table, 1),
                row((note, 1), self.measure_button, self.undo_button), spacing=8)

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
        self.table.show_rows(rows, tr("음원 파일이 없습니다.") if workspace.folder else tr("공연 음향 폴더를 선택하세요."))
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
        self.workspace.status.setText(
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
            group.title.setText(tr("{category} {count}개", category=CATEGORY_LABELS[category], count=len(tracks)))
            levels = [track.loudness.level for track in tracks if track.measurable]
            if targets[category] is None and group.chosen:
                summary = tr("{minimum}~{maximum} LUFS 범위로 입력하세요.", minimum=f"{TARGET_RANGE[0]:g}", maximum=f"{TARGET_RANGE[1]:g}")
            elif levels:
                summary = tr("음량 {low} ~ {high} LUFS · 변환할 파일 {count}개", low=f"{min(levels):.1f}",
                             high=f"{max(levels):.1f}", count=len(self._pending(category)))
            else:
                summary = tr("분석한 음원이 없습니다.")
            group.summary.setText(summary)
        self.table.refresh()
        self.update_controls()

    def _pending(self, category: str) -> list[Plan]:
        plans = (self._plans.get(track.path) for track in self.group(category))
        return [item for item in plans if item is not None and (not item.skip or item.track.amplification != 100)]

    def update_controls(self) -> None:
        busy, working = self.workspace.busy, self.workspace.working
        self.table.refresh()
        for category, group in self.groups.items():
            ready = bool(self.group(category)) and not busy
            for control in (group.entry, group.auto_button):
                control.setEnabled(ready)
            group.match_button.setEnabled(bool(self._pending(category)) and not working)
        self.measure_button.setEnabled(bool(self.tracks) and not working)
        self.undo_button.setEnabled(bool(self._history) and not working)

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
            self.workspace.status.setText(tr("{category} {count}개의 음파 크기를 맞췄습니다. 원본은 {folder} 폴더에 있습니다.",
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
            self.workspace.status.setText(tr("{count}개를 맞추기 전 원본으로 되돌렸습니다.", count=len(changes) - len(problems)))
            if problems:
                self.workspace.on_error("\n".join(problems))

        self.workspace.start(lambda _runner: undo(changes), done, tr("원본으로 되돌리는 중…"), critical=True)

    # Table cells --------------------------------------------------------------

    def _draw_wave(self, painter: QPainter, row: CueRow, box: QRectF, after: bool) -> None:
        track, item = self.tracks.get(row.path), self._plans.get(row.path)
        if track is None or track.loudness is None or (after and item is None):
            return
        gain = 10 ** (item.gain / 20) if after and not item.skip else 1.0
        draw_overview(painter, track.loudness.shape, gain, box.adjusted(4, 4, -4, -4), CATEGORY_WAVES[row.category])

    @staticmethod
    def _text(painter: QPainter, box: QRectF, text: str, color: str = TEXT, *, bold: bool = False) -> None:
        write(painter, box.adjusted(3, 0, -3, 0), text, color, 12, bold=bold, align=Qt.AlignmentFlag.AlignCenter)

    def _draw_level(self, painter: QPainter, row: CueRow, box: QRectF) -> None:
        track = self.tracks.get(row.path)
        if track is not None and track.measurable:
            self._text(painter, box, f"{track.loudness.level:.1f}", bold=True)

    def _draw_change(self, painter: QPainter, row: CueRow, box: QRectF) -> None:
        item = self._plans.get(row.path)
        if item is not None and not item.skip:
            self._text(painter, box, f"{item.gain:+.1f} dB", CATEGORY_COLORS[row.category])

    def _draw_status(self, painter: QPainter, row: CueRow, box: QRectF) -> None:
        self._text(painter, box, *self.status(row.path))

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
            return tr("맞음"), "#15803d"
        if item.limited:
            needed = self.groups[track.category].target() - track.loudness.level
            return (tr("한계까지만 키움") if item.gain < needed - .05 else tr("변환 예정 · 피크 제한")), "#b45309"
        return tr("변환 예정"), TEXT
