"""The stage's sound panel: the cue lists and the controls of what is playing."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import asdict
from pathlib import Path

from PySide6.QtCore import QPoint, Qt
from PySide6.QtWidgets import QDialog, QGridLayout, QVBoxLayout, QWidget

from backend import AppError
from i18n import tr
from scene_audio import AudioPreparation, CueDeck, format_time
from scene_library import AUDIO_EXTENSIONS, SFX, VIDEO_EXTENSIONS, TrackSettings, bounded_number
from scene_order import CueOrderList, OrderEntry
from scene_settings import LABELS
from scene_tasks import Mailbox, Scheduler, every
from ui_theme import (BACKGROUND, CATEGORY_TINTS, Button, Card, CategoryBadge, CheckBox, Entry, LineLabel, Rows, Segments,
                      Slider, arrange, breakable, category_actions, ask_category, column, label, pick_folder, popup, row,
                      short_path)


NUMBERED, SCRIPT = "번호순", "대본순"


def transport_buttons(run: Callable[[str], None], *, narrow: bool) -> list[Button]:
    """The same five controls appear on every row and for the current cue."""
    actions = ((tr("페이드↑"), "fade_in"), ("▶", "play"), ("‖", "pause"), ("■", "stop"), (tr("페이드↓"), "fade_out"))
    return [Button(text, lambda a=action: run(a), compact=True, narrow=narrow, width=0 if len(text) > 1 else 28)
            for text, action in actions]


class TrackRow(Card):
    """One cue's controls, in either list."""

    def __init__(self, panel: StageAudioFrame, path: Path, title: str = "", entry: OrderEntry | None = None) -> None:
        category = panel.deck.category(path)
        super().__init__(CATEGORY_TINTS[category], 6)
        self.panel, self.path, self.entry = panel, path, entry
        self.badge = CategoryBadge(category, lambda chosen: panel.tag([path], chosen))
        name = title or path.stem
        if path.suffix.lower() in VIDEO_EXTENSIONS:
            name = tr("영상 · {name}", name=name)
        self.title = label(breakable(name), bold=True, wrap=True)
        self.title.setMinimumWidth(64)
        self.loop_button: Button | None = None
        controls = transport_buttons(lambda action: panel.run(action, path, entry), narrow=True)
        if path.suffix.lower() in AUDIO_EXTENSIONS:
            self.loop_button = Button(tr("반복"), lambda: panel.toggle_loop(path), compact=True, narrow=True, toggle=True)
            self.loop_button.setChecked(panel.deck.settings(path).loop)
            controls.append(self.loop_button)
        self.box = row(self.badge, (self.title, 1), row(*controls, spacing=3), margins=(8, 6, 8, 6), spacing=8)
        self.setLayout(self.box)

    def show_category(self, category: str | None) -> None:
        self.badge.set_category(category)
        self.set_color(CATEGORY_TINTS[category])

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.panel.select(self.path, self.entry)

    def mouseDoubleClickEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.panel.run("play", self.path, self.entry)

    def contextMenuEvent(self, event) -> None:
        self.panel.open_menu(event.globalPos(), self.path, self.entry)


class StageAudioFrame(QWidget):
    """Local stage media list; the constructor opens no device and no dialog."""

    SEEK_DELAY = 150  # ms; every seek restarts a device or a video decoder.

    def __init__(self, settings: dict, *, on_error: Callable[[str], None], preparation=None, player_factory=None) -> None:
        super().__init__()
        self._report = on_error
        self.script_path: Callable[[], Path | None] = lambda: None  # The Word script open beside this panel, if any.
        self.video_status: Callable[[], dict] | None = None
        self._rows: dict[Path, TrackRow] = {}
        self._contents: dict[Path, tuple[list[Path], list[Path]]] = {}  # Cues and subfolders of each folder.
        self._folder_groups: dict[Path, tuple[Button, QWidget]] = {}
        self._expanded_folders: set[Path] = set()
        self._rows_stale = False
        self._highlighted: TrackRow | None = None
        self._closed = False
        self._seek_target: float | None = None
        self._default_folder = str(settings.get("audio_folder", ""))
        self._scheduler = Scheduler(self)
        self._mail = Mailbox(self._sound_ready)
        self.deck = CueDeck(self._scheduler, preparation or AudioPreparation(self._mail.post),
                            **({"player_factory": player_factory} if player_factory else {}))
        self.deck.on_select, self.deck.on_change = self._cue_selected, self._refresh
        self.deck.on_note, self.deck.on_error = self._show_folder_summary, self._error
        self._timer = every(self, 100, self._tick)
        self._seek_timer = every(self, self.SEEK_DELAY, self._seek_now)
        self._seek_timer.setSingleShot(True)
        self._build()
        self.update_settings(settings)
        self._load_default_folder()

    def _build(self) -> None:
        self.folder_label = label(tr("음원은 BGM 번호순, 하위 폴더는 이름순으로 표시합니다."), muted=True, wrap=True)
        self.view_switch = Segments(((NUMBERED, tr(NUMBERED)), (SCRIPT, tr(SCRIPT))), size=12)
        self.view_switch.chosen.connect(lambda view: self.show_order(view == SCRIPT))
        self.list = Rows()
        self.list_card = Card(BACKGROUND, layout=column(self.list))
        self.order = CueOrderList(self)
        self.order_card = Card(BACKGROUND, layout=column(self.order))
        # Only these change the running order, so they are shown only with it.
        tools = [Button(text, command, compact=True, narrow=True, width=0 if len(text) > 1 else 28) for text, command in (
            (tr("댓글로 채우기"), self.order.open_comments), (tr("＋ 추가"), self.order.open_dialog),
            ("▲", lambda: self.order.step(-1)), ("▼", lambda: self.order.step(1)),
            (tr("한 번 더"), self.order.duplicate), (tr("빼기"), self.order.remove))]
        self._entry_tools = tools[2:]
        self.order_tools = QWidget()
        self.order_tools.setLayout(row(*tools, spacing=3))
        arrange(QVBoxLayout(self),
                row((self.folder_label, 1), Button(tr("폴더 선택"), self._choose_folder, compact=True),
                    Button(tr("새로고침"), self.reload, compact=True)),
                row(self.view_switch, 1, self.order_tools),
                (self.list_card, 1), (self.order_card, 1), self._build_current(), self._build_effects(),
                margins=(12, 4, 12, 12), spacing=6)
        self._show_empty(tr("음원 / 영상 폴더를 선택하세요. 하위 폴더도 함께 불러옵니다."))
        self.show_order(False)

    def _build_current(self) -> Card:
        self.current_label = LineLabel(tr("현재 재생 · 선택한 음원 없음"), bold=True)
        self.loop_button = Button(tr("1곡 반복"), self._toggle_current_loop, compact=True, toggle=True)
        self.seek_slider = Slider(0, 1, 0, .01)
        self.seek_slider.moved.connect(self._seek)
        self.seek_slider.settled.connect(self._seek_now)
        self.time_label = label("0:00 / 0:00", muted=True, size=12)
        self.volume_label = label("100%", size=12)
        self.volume_label.setFixedWidth(38)
        self.volume_slider = Slider(0, 100, 100)
        self.volume_slider.moved.connect(self._volume)
        return Card("#eaf1fc", layout=column(
            row((self.current_label, 1), self.loop_button, Button(tr("음원 설정"), self._settings_selected, compact=True)),
            row((self.seek_slider, 1), self.time_label),
            row(*((control, 1) for control in transport_buttons(self.run, narrow=False)), spacing=4),
            row(self.volume_label, (self.volume_slider, 1)), margins=(12, 8, 12, 8), spacing=5))

    def _build_effects(self) -> Card:
        """SFX that sound over the main cue; always present, so controls never move mid-show."""
        self.effects_label = LineLabel(size=12)
        self.effects_slider = Slider(0, 100, 100, width=110)
        self.effects_slider.moved.connect(self.deck.set_effects_volume)
        self.effects_stop = Button(tr("■ SFX 정지"), self.deck.stop_effects, compact=True)
        return Card(CATEGORY_TINTS[SFX], layout=row((self.effects_label, 1), self.effects_slider, self.effects_stop,
                                                    margins=(12, 6, 10, 6)))

    # The two lists ------------------------------------------------------------------

    def show_order(self, script: bool) -> None:
        """Switch between the folder's numbered list and the operator's running order."""
        self.view_switch.set(SCRIPT if script else NUMBERED)
        self.list_card.setVisible(not script)
        self.order_card.setVisible(script)
        self.order_tools.setVisible(script)
        if script:
            self.order.show_entries()
        else:
            self.order.active = False
            if self._rows_stale:
                self._build_rows()
        self.refresh_order_tools()

    def refresh_order_tools(self) -> None:
        for tool in self._entry_tools:
            tool.setEnabled(self.order.selected is not None)

    def update_settings(self, settings: dict) -> None:
        previous = self.deck.defaults
        self.deck.defaults = TrackSettings.from_dict(settings.get("audio", settings))
        if self.deck.defaults.skip_silence != previous.skip_silence:
            self.deck.prepare_all()
        folder = str(settings.get("audio_folder", ""))
        if folder != self._default_folder:
            self._default_folder = folder
            self._load_default_folder()

    def _load_default_folder(self) -> None:
        if self._default_folder:
            try:
                self.load_folder(Path(self._default_folder))
            except AppError as exc:
                self.folder_label.setText(str(exc))

    def _error(self, error: Exception) -> None:
        self._report(str(error))

    def _try(self, work: Callable, *values) -> None:
        try:
            work(*values)
        except (AppError, OSError, ValueError) as exc:
            self._error(exc)

    def _choose_folder(self) -> None:
        folder = pick_folder(self, tr("무대 음원 / 영상 폴더"), self.deck.folder)
        if folder is not None:
            self._try(self.load_folder, folder)

    def reload(self) -> None:
        if self.deck.folder is not None:
            self._try(self.load_folder, self.deck.folder)

    def _show_folder_summary(self, note: str = "") -> None:
        if self.deck.folder is not None:
            self.folder_label.setText(tr("{folder} · {count}개", folder=short_path(self.deck.folder), count=len(self.deck.tracks))
                                      + (f" · {note}" if note else ""))

    def load_folder(self, folder: Path) -> None:
        deck = self.deck
        before = deck.folder, deck.tracks
        deck.load(folder)
        opened = deck.folder != before[0]
        if opened:
            self._expanded_folders.clear()
        self._show_folder_summary()
        if before == (deck.folder, deck.tracks) and self._contents and not self._rows_stale:
            for path in self._rows:
                self._show_cue(path)
        else:
            self._rows_stale = True  # Drawn below, or when the operator returns to this view.
        problem = self.order.load(deck.folder, deck.tracks)
        # A show that has its own order opens with it; reloading keeps the chosen view.
        self.show_order(self.order.customized if opened else self.order.active)
        self._refresh()
        if problem:
            self._error(AppError(problem))

    def _show_empty(self, text: str) -> None:
        self.list.rows.addWidget(label(text, muted=True, wrap=True))

    def _build_rows(self) -> None:
        folder = self.deck.folder
        self._rows_stale = False
        self._highlighted = None
        self.list.clear()
        self._rows.clear()
        self._folder_groups.clear()
        self._contents = {folder: ([], [])}
        for path in self.deck.tracks:
            directory = path.parent
            missing = []
            while directory not in self._contents:
                self._contents[directory] = ([], [])
                missing.append(directory)
                directory = directory.parent
            for made in missing:
                self._contents[made.parent][1].append(made)
            self._contents[path.parent][0].append(path)
        self._expanded_folders.intersection_update(self._contents)
        if self.deck.tracks:
            self._fill(folder, self.list.rows)
        else:
            self._show_empty(tr("지원하는 음원 / 영상 파일이 없습니다."))
        self._highlight()

    def _fill(self, directory: Path, rows) -> None:
        cues, children = self._contents[directory]
        for path in cues:
            self._rows[path] = TrackRow(self, path)
            rows.addWidget(self._rows[path])
        for child in sorted(children, key=lambda p: (p.name.casefold(), p.name)):
            header = Button(f"▶ {child.name}", lambda p=child: self.toggle_folder(p), compact=True)
            header.setProperty("folder", True)
            header.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
            header.customContextMenuRequested.connect(lambda position, h=header, p=child: ask_category(
                self, h.mapToGlobal(position), lambda category: self.tag_folder(p, category)))
            body = QWidget()
            arrange(QVBoxLayout(body), margins=(14, 0, 0, 0))
            body.hide()
            self._folder_groups[child] = (header, body)
            rows.addWidget(header)
            rows.addWidget(body)
            if child in self._expanded_folders:
                self._expanded_folders.discard(child)
                self.toggle_folder(child)

    def toggle_folder(self, directory: Path) -> None:
        """Fold or unfold a subfolder, whose rows are made when they are first seen."""
        header, body = self._folder_groups[directory]
        expand = directory not in self._expanded_folders
        if expand:
            self._expanded_folders.add(directory)
            if not body.layout().count():
                self._fill(directory, body.layout())
        else:
            self._expanded_folders.discard(directory)
        body.setVisible(expand)
        header.setText(f"{'▼' if expand else '▶'} {directory.name}")

    def _show_cue(self, path: Path) -> None:
        """Bring a cue's tag and loop button up to date in both lists."""
        category, loop = self.deck.category(path), self.deck.settings(path).loop
        for shown in [self._rows.get(path), *self.order.rows_of(path)]:
            if shown is not None:
                shown.show_category(category)
                if shown.loop_button is not None:
                    shown.loop_button.setChecked(loop)

    # Choices about a cue ------------------------------------------------------------------

    def tag(self, paths: list[Path], category: str | None) -> None:
        try:
            for path in paths:
                self.deck.tag(path, category)
                self._show_cue(path)
        except (AppError, OSError) as exc:
            self._error(exc)

    def tag_folder(self, directory: Path, category: str | None) -> None:
        self.tag([path for path in self.deck.tracks if path.is_relative_to(directory)], category)

    def toggle_loop(self, path: Path) -> None:
        self._try(self.deck.toggle_loop, path)
        self._show_cue(path)
        self._refresh()

    def _toggle_current_loop(self) -> None:
        path = self.deck.current()
        if path is not None:
            self.toggle_loop(path)

    def select(self, path: Path, entry: OrderEntry | None = None) -> None:
        self.deck.selected = path
        self._cue_selected(path, entry)
        self._refresh()

    def _cue_selected(self, path: Path, entry: OrderEntry | None = None) -> None:
        """Mark a cue in both lists and unfold the folders around it."""
        self.order.follow(path, entry)
        if not self._rows_stale:
            for directory in reversed(path.parents):
                if directory in self._folder_groups and directory not in self._expanded_folders:
                    self.toggle_folder(directory)
        self._highlight()

    def _highlight(self) -> None:
        chosen = self._rows.get(self.deck.selected)
        if chosen is not self._highlighted:
            if self._highlighted is not None:
                self._highlighted.set_selected(False)
            if chosen is not None:
                chosen.set_selected(True)
            self._highlighted = chosen

    def open_menu(self, position: QPoint, path: Path, entry: OrderEntry | None = None) -> None:
        self.select(path, entry)
        actions = [(tr("이 음원 설정"), lambda: self.open_settings(path))]
        if path.suffix.lower() in AUDIO_EXTENSIONS:
            actions.append((tr("1곡 반복 끄기") if self.deck.settings(path).loop else tr("1곡 반복 켜기"),
                            lambda: self.toggle_loop(path)))
        actions += [None, *category_actions(lambda category: self.tag([path], category)), None]
        actions += self.order.menu_actions(entry) if entry is not None else [
            (tr("대본순 끝에 추가"), lambda: self.order.insert([path]))]
        popup(self, position, actions)

    def _settings_selected(self) -> None:
        path = self.deck.selected or self.deck.transport.path
        if path is not None:
            self.open_settings(path)

    def open_settings(self, path: Path) -> None:
        try:
            dialog = TrackSettingsDialog(self, path)
        except AppError as exc:
            self._error(exc)
        else:
            dialog.open()

    def cue_changed(self, path: Path) -> None:
        self._show_cue(path)
        self._refresh()

    # Playing ----------------------------------------------------------------------------------

    def run(self, action: str, path: Path | None = None, entry: OrderEntry | None = None) -> None:
        """A button was pressed: for its own cue, or for the current one."""
        if entry is not None:
            self.select(path, entry)
        if path is not None:
            self._try(self.deck.perform, action, path)
        else:
            self._try(self.deck.execute, action)

    def _sound_ready(self, path: Path, rendition, sound: Path | None, error: str) -> None:
        self.deck.prepared(path, rendition, sound, error)

    def _volume(self, value: float) -> None:
        self.volume_label.setText(f"{value:.0f}%")
        self._try(self.deck.set_volume, value)

    def _seek(self, value: float) -> None:
        """Dragging sends dozens of positions; only the one it settles on is worth a restart."""
        self._seek_target = value
        self._seek_timer.start()

    def _seek_now(self) -> None:
        target, self._seek_target = self._seek_target, None
        self._seek_timer.stop()
        if target is not None:
            self._try(self.deck.seek, target)

    def _refresh(self) -> None:
        """Show what sounds now. Fades call this thirty times a second."""
        if self._closed:
            return
        deck, transport = self.deck, self.deck.transport
        states = {"playing": tr("재생 중"), "paused": tr("일시정지"), "stopped": tr("정지")}
        if deck.video is not None:
            text = tr("프로젝터 영상 · {name}", name=deck.video.stem)
        elif transport.path is not None:
            text = f"{states[transport.state]} · {transport.path.stem}"
        elif deck.selected is not None:
            text = tr("선택 · {name}", name=deck.selected.stem)
        else:
            text = tr("현재 재생 · 선택한 음원 없음")
        self.current_label.setText(text)
        if deck.video is None:
            self._show_volume(transport.volume)
        cue = deck.current()
        live = cue is not None and cue == transport.path and transport.state != "stopped"
        self.loop_button.setEnabled(cue is not None)
        self.loop_button.setChecked(cue is not None and (transport.loop if live else deck.settings(cue).loop))
        sounding = [(path, effect) for path, effect in deck.effects.items() if effect.state != "stopped"]
        names = [("‖ " if effect.state == "paused" else "") + (tr("반복") + " " if effect.loop else "") + path.stem
                 for path, effect in sounding]
        self.effects_label.setText("SFX · " + (", ".join(names) if names else tr("BGM과 함께 재생됩니다")))
        self.effects_stop.setEnabled(bool(sounding))
        self.effects_slider.setEnabled(bool(sounding))
        if sounding and not self.effects_slider.isSliderDown():
            self.effects_slider.set(sounding[-1][1].volume)
        if deck.live and not self._timer.isActive():
            self._timer.start()

    def _show_volume(self, volume: float) -> None:
        self.volume_label.setText(f"{volume:.0f}%")
        if not self.volume_slider.isSliderDown():
            self.volume_slider.set(volume)

    def _show_position(self, position: float, duration: float) -> None:
        if self._seek_target is None and not self.seek_slider.isSliderDown():  # Do not pull the slider away from a drag.
            self.seek_slider.set_high(max(1, duration))
            self.seek_slider.set(position)
        self.time_label.setText(f"{format_time(position)} / {format_time(duration)}")

    def _tick(self) -> None:
        deck = self.deck
        deck.poll()
        if deck.video is not None and self.video_status is not None:
            status = self.video_status()
            if status["state"] == "stopped":
                deck.video_ended()
            else:
                self._show_volume(status["volume"])
                self._show_position(status["position"], status["duration"])
                return
        player = deck.transport.player
        self._show_position(player.position(), player.duration)
        if not deck.live:
            self._timer.stop()  # Nothing moves until the next cue starts it again.

    # Lifetime ------------------------------------------------------------------------------------

    def close_deck(self) -> None:
        if not self._closed:
            self._closed = True
            self._timer.stop()
            self._seek_timer.stop()
            self._mail.close()
            self.deck.close()


class TrackSettingsDialog(QDialog):
    """Volumes, fades, silence and looping of one cue."""

    def __init__(self, panel: StageAudioFrame, path: Path) -> None:
        super().__init__(panel)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.panel, self.path = panel, path
        values = asdict(panel.deck.settings(path))
        looping = values.pop("loop")
        values.pop("skip_silence")
        own_skip = (panel.deck.entry(path) or {}).get("skip_silence")
        self.setWindowTitle(tr("이 음원 설정"))
        self.setMinimumWidth(420)
        self._names = {key: tr({**LABELS, "amplification": "음원 증폭 (%)"}[key]) for key in values}
        self.fields = {key: Entry(f"{value:g}", height=32, size=13) for key, value in values.items()}
        form = QGridLayout()
        form.setSpacing(8)
        form.setColumnStretch(1, 1)
        for index, key in enumerate(values):
            form.addWidget(label(self._names[key]), index, 0)
            form.addWidget(self.fields[key], index, 1)
        self.loop = CheckBox(tr("1곡 반복 (끌 때까지 계속 재생)"), looping)
        self.skip = Segments(((None, tr("앱 설정 따름")), (True, tr("건너뛰기")), (False, tr("그대로 재생"))), size=12)
        self.skip.set(own_skip)
        self._audio = path.suffix.lower() in AUDIO_EXTENSIONS
        if self._audio:
            form.addWidget(label(tr("앞뒤 무음")), len(values), 0)
            form.addWidget(self.skip, len(values), 1)
            form.addWidget(self.loop, len(values) + 1, 0, 1, 2)
        self.message = label(tr("증폭 100%는 원본 음량입니다. 설정은 이 폴더에 저장됩니다."), size=12, wrap=True)
        arrange(QVBoxLayout(self), label(breakable(path.name), bold=True, wrap=True), form, self.message,
                row((Button(tr("전역 기본값 사용"), lambda: self.save(reset=True)), 1), (Button(tr("저장"), self.save, accent=True), 1)),
                margins=(16, 14, 16, 14), spacing=12)

    def save(self, reset: bool = False) -> None:
        try:
            values = None
            if not reset:
                values = {key: bounded_number(field.text(), self._names[key], 0,
                                              600 if key.endswith("seconds") else 1000 if key == "amplification" else 100)
                          for key, field in self.fields.items()}
                if self._audio:
                    values["loop"] = self.loop.isChecked()
                    if self.skip.value() is not None:
                        values["skip_silence"] = self.skip.value()
            self.panel.deck.save_settings(self.path, values)
        except (OSError, AppError) as exc:
            self.message.setText(str(exc))
            return
        self.close()
        self.panel.cue_changed(self.path)
