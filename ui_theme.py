"""Shared appearance: colours, the bundled Korean font and SCENE's small widgets."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from pathlib import Path
import re

from PySide6.QtCore import QPoint, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QFontDatabase, QFontInfo, QFontMetrics, QIcon, QPainter, QPalette, QPen, QPixmap
from PySide6.QtWidgets import (QApplication, QButtonGroup, QCheckBox, QFileDialog, QFrame, QHBoxLayout, QLabel, QLayout,
                               QLineEdit, QMenu, QMessageBox, QPushButton, QScrollArea, QSizePolicy, QSlider, QStyle,
                               QStyleOptionSlider, QVBoxLayout, QWidget)

from backend import COMPILED, app_dir
from scene_platform import MACOS, register_font
from ui_translations import tr


VERSION = "2.0"
FONT_FAMILY = "NanumGothic"
BACKGROUND = "#f3f6fa"
TEXT = "#17253d"
MUTED = "#66758c"
ACCENT = "#2563eb"
PLAIN, PLAIN_HOVER = "#e3eaf5", "#d4deed"
# BGM is blue and SFX is orange everywhere: badges, row tints and waveforms.
CATEGORY_LABELS = {"bgm": "BGM", "sfx": "SFX", None: "＋"}
CATEGORY_COLORS = {"bgm": "#2563eb", "sfx": "#c2410c", None: "#d4deed"}
CATEGORY_WAVES = {"bgm": "#3b82f6", "sfx": "#f97316", None: "#7d8da6"}
CATEGORY_TINTS = {"bgm": "#eef4ff", "sfx": "#fff3e8", None: "#ffffff"}

_STYLE = f"""
QWidget#page {{ background: {BACKGROUND}; }}
QDialog {{ background: {BACKGROUND}; }}
QToolTip {{ background: white; color: {TEXT}; border: 1px solid #c5d1e3; padding: 3px; }}
QPushButton {{ background: {PLAIN}; color: {TEXT}; border: 1px solid transparent; border-radius: 6px; padding: 0 9px; }}
QPushButton:hover, QPushButton:pressed {{ background: {PLAIN_HOVER}; }}
QPushButton:focus {{ border-color: {ACCENT}; }}
QPushButton:disabled {{ color: #8b99ae; }}
QPushButton[narrow="true"] {{ padding: 0 5px; }}
QPushButton[accent="true"], QPushButton:checked {{ background: {ACCENT}; color: white; }}
QPushButton[accent="true"]:hover, QPushButton:checked:hover {{ background: #1d4ed8; }}
QPushButton[accent="true"]:focus {{ border-color: {TEXT}; }}
QPushButton[accent="true"]:disabled {{ background: #a9c1f3; color: white; }}
QPushButton[tag="bgm"] {{ background: {CATEGORY_COLORS["bgm"]}; color: white; }}
QPushButton[tag="sfx"] {{ background: {CATEGORY_COLORS["sfx"]}; color: white; }}
QPushButton[tag="sfx"]:hover {{ background: #9a3412; }}
QPushButton[tag="sfx"]:disabled {{ background: #e7b49c; }}
QPushButton[folder="true"] {{ text-align: left; }}
QFrame#segments {{ background: #dbe4f1; border-radius: 6px; }}
QFrame#segments QPushButton {{ background: transparent; border-radius: 5px; padding: 0 8px; }}
QFrame#segments QPushButton:hover {{ background: #cbd8ea; }}
QFrame#segments QPushButton:checked {{ background: #a9c6fb; color: {TEXT}; }}
QFrame#segments QPushButton:checked:disabled {{ background: #c3d4ee; color: #66758c; }}
QFrame#segments QPushButton[tag="bgm"], QFrame#segments QPushButton[tag="sfx"] {{ background: transparent; color: {TEXT}; }}
QFrame#segments QPushButton[tag="bgm"]:checked {{ background: {CATEGORY_COLORS["bgm"]}; color: white; }}
QFrame#segments QPushButton[tag="sfx"]:checked {{ background: {CATEGORY_COLORS["sfx"]}; color: white; }}
QLineEdit, QComboBox {{ background: white; border: 1px solid #aab6c8; border-radius: 6px; padding: 0 7px;
    selection-background-color: {ACCENT}; selection-color: white; }}
QLineEdit:focus, QComboBox:focus {{ border-color: {ACCENT}; }}
QLineEdit:disabled, QComboBox:disabled {{ background: #eef2f8; color: #8b99ae; border-color: #cfd8e5; }}
QComboBox::drop-down {{ border: none; width: 22px; }}
QComboBox QAbstractItemView {{ background: white; selection-background-color: {ACCENT}; selection-color: white; }}
QMenu {{ background: white; border: 1px solid #c5d1e3; padding: 4px; }}
QMenu::item {{ padding: 6px 22px; border-radius: 4px; }}
QMenu::item:selected {{ background: #dbe8ff; }}
QMenu::separator {{ height: 1px; background: #dbe4f1; margin: 4px 8px; }}
QListWidget, QTextEdit, QPlainTextEdit {{ background: #fcfdff; border: 1px solid #dbe4f1; border-radius: 6px;
    selection-background-color: {ACCENT}; selection-color: white; }}
QListWidget::item {{ padding: 4px 6px; }}
QListWidget::item:selected {{ background: {ACCENT}; color: white; }}
QProgressBar {{ background: #d5dfee; border: none; border-radius: 4px; }}
QProgressBar::chunk {{ background: {ACCENT}; border-radius: 4px; }}
QSlider {{ min-height: 20px; }}
QSlider::groove:horizontal {{ height: 5px; background: #c5d1e3; border-radius: 2px; }}
QSlider::sub-page:horizontal {{ background: #7fa6f5; border-radius: 2px; }}
QSlider::handle:horizontal {{ width: 15px; height: 15px; margin: -5px 0; border-radius: 7px; background: {ACCENT}; }}
QSlider::handle:horizontal:hover, QSlider::handle:horizontal:focus {{ background: #1d4ed8; }}
QSlider::handle:horizontal:disabled {{ background: #a9b7cc; }}
QSlider::sub-page:horizontal:disabled {{ background: #c5d1e3; }}
QScrollArea, QScrollArea > QWidget > QWidget#rows {{ background: transparent; border: none; }}
QScrollBar:vertical {{ background: transparent; width: 11px; margin: 1px; }}
QScrollBar:horizontal {{ background: transparent; height: 11px; margin: 1px; }}
QScrollBar::handle {{ background: #b4c1d4; border-radius: 4px; }}
QScrollBar::handle:vertical {{ min-height: 28px; }}
QScrollBar::handle:horizontal {{ min-width: 28px; }}
QScrollBar::handle:hover {{ background: #8fa0b8; }}
QScrollBar::handle:disabled {{ background: transparent; }}
QScrollBar::add-line, QScrollBar::sub-line, QScrollBar::add-page, QScrollBar::sub-page {{ background: none; border: none; width: 0; height: 0; }}
"""

_loaded_fonts: list[Path] = []


def prepare_ui() -> QApplication:
    """Create the application with SCENE's look, or return the one that exists."""
    app = QApplication.instance()
    if app is None:
        from scene_web import prepare_engine
        prepare_engine()  # Qt WebView has to be set up before the application exists.
        app = QApplication(["SCENE App"])
        app.setApplicationName("SCENE App")
        app.setApplicationVersion(VERSION)
        app.setDesktopFileName("scene-app")  # Wayland finds the icon by it.
    if _loaded_fonts:
        return app
    for name in ("NanumGothic-Regular.ttf", "NanumGothic-Bold.ttf"):
        path = app_dir() / "assets" / "fonts" / name
        if not path.is_file():
            raise RuntimeError(tr("동봉된 글꼴 파일을 찾을 수 없습니다: {path}", path=path))
        # For this process only; nothing is installed in the system.
        register_font(path)
        if QFontDatabase.addApplicationFont(str(path)) < 0:
            raise RuntimeError(tr("동봉된 글꼴을 불러올 수 없습니다: {path}", path=path))
        _loaded_fonts.append(path)
    app.setStyle("Fusion")  # The same controls on every system.
    app.styleHints().setColorScheme(Qt.ColorScheme.Light)
    palette = QPalette(QColor(PLAIN), QColor(BACKGROUND))
    for role, color in ((QPalette.ColorRole.WindowText, TEXT), (QPalette.ColorRole.Text, TEXT), (QPalette.ColorRole.ButtonText, TEXT),
                        (QPalette.ColorRole.Base, "white"), (QPalette.ColorRole.Highlight, ACCENT),
                        (QPalette.ColorRole.HighlightedText, "white"), (QPalette.ColorRole.PlaceholderText, "#8b99ae")):
        palette.setColor(role, QColor(color))
    app.setPalette(palette)
    app.setFont(font())
    app.setStyleSheet(_STYLE)
    if not (MACOS and COMPILED):  # The Dock already shows the bundle's icon.
        app.setWindowIcon(_icon())
    return app


def draw_icon(size: int, inset: float = .03) -> QPixmap:
    """SCENE's sign at one size. tools/make_icons.py makes the files for programs and installers from it."""
    picture = QPixmap(size, size)
    picture.fill(Qt.GlobalColor.transparent)
    painter = QPainter(picture)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor(ACCENT))
    edge, side = size * inset, size * (1 - 2 * inset)
    painter.drawRoundedRect(QRectF(edge, edge, side, side), side * .23, side * .23)
    painter.setPen(QColor("white"))
    painter.setFont(font(round(side * .73), True))
    painter.drawText(picture.rect(), Qt.AlignmentFlag.AlignCenter, "S")
    painter.end()
    return picture


def _icon() -> QIcon:
    icon = QIcon()
    for size in (16, 24, 32, 48, 64, 128, 256):
        icon.addPixmap(draw_icon(size))
    return icon


def font(size: int = 13, bold: bool = False) -> QFont:
    face = QFont(FONT_FAMILY)
    face.setPixelSize(size)
    face.setBold(bold)
    return face


def font_report() -> dict:
    regular, bold = QFontInfo(font(12)), QFontInfo(font(12, True))
    if regular.family().replace(" ", "").lower() != FONT_FAMILY.lower():
        raise RuntimeError(tr("동봉된 나눔고딕 글꼴이 적용되지 않았습니다."))
    return {"family": regular.family(), "bold_family": bold.family(), "files": [str(path) for path in _loaded_fonts],
            "korean_width": QFontMetrics(font(12)).horizontalAdvance("한글 음원 다운로드")}


def fit_window(window: QWidget, *, width: int, height: int, min_width: int, min_height: int) -> None:
    """Centre a window inside the part of the display that the system leaves free."""
    area = window.screen().availableGeometry()
    room = QSize(max(320, area.width() - 32), max(320, area.height() - 56))
    size = QSize(width, height).boundedTo(room)
    window.setMinimumSize(QSize(min_width, min_height).boundedTo(size))
    window.resize(size)
    window.move(area.x() + (area.width() - size.width()) // 2, area.y() + max(28, (area.height() - size.height()) // 2))


# Layout -----------------------------------------------------------------------

def arrange(layout: QLayout, *items, margins: tuple[int, int, int, int] = (0, 0, 0, 0), spacing: int = 6) -> QLayout:
    """Fill a box layout: widgets, layouts, a number for stretch, or (item, stretch)."""
    layout.setContentsMargins(*margins)
    layout.setSpacing(spacing)
    for item in items:
        stretch = 0
        if isinstance(item, tuple):
            item, stretch = item
        if isinstance(item, int):
            layout.addStretch(item)
        elif isinstance(item, QLayout):
            layout.addLayout(item, stretch)
        else:
            layout.addWidget(item, stretch)
    return layout


def row(*items, **options) -> QHBoxLayout:
    return arrange(QHBoxLayout(), *items, **options)


def column(*items, **options) -> QVBoxLayout:
    return arrange(QVBoxLayout(), *items, **options)


class Card(QFrame):
    """A plain rounded surface. Painting it directly keeps long lists light."""

    def __init__(self, color: str = "white", radius: int = 8, layout: QLayout | None = None) -> None:
        super().__init__()
        self.color, self.selected, self._radius = color, False, radius
        if layout is not None:
            self.setLayout(layout)

    def set_color(self, color: str) -> None:
        if color != self.color:
            self.color = color
            self.update()

    def set_selected(self, selected: bool) -> None:
        if selected != self.selected:
            self.selected = selected
            self.update()

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setBrush(QColor(self.color))
        painter.setPen(QPen(QColor(ACCENT), 2) if self.selected else Qt.PenStyle.NoPen)
        inset = 1 if self.selected else 0
        painter.drawRoundedRect(QRectF(self.rect()).adjusted(inset, inset, -inset, -inset), self._radius, self._radius)


class Rows(QScrollArea):
    """A vertical list of widgets that scrolls and follows the available width."""

    def __init__(self, *, margins: tuple[int, int, int, int] = (6, 6, 6, 6), spacing: int = 6) -> None:
        super().__init__()
        self.setWidgetResizable(True)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setMinimumWidth(80)
        self.body = QWidget(objectName="rows")
        self.rows = QVBoxLayout(self.body)
        self.rows.setContentsMargins(*margins)
        self.rows.setSpacing(spacing)
        self.rows.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.setWidget(self.body)

    def clear(self) -> None:
        clear_layout(self.rows)


def clear_layout(layout: QLayout) -> None:
    while (item := layout.takeAt(0)) is not None:
        if item.widget() is not None:
            item.widget().hide()
            item.widget().deleteLater()
        elif item.layout() is not None:
            clear_layout(item.layout())


# Text and controls --------------------------------------------------------------

def label(text: str = "", *, muted: bool = False, size: int = 13, bold: bool = False, wrap: bool = False) -> QLabel:
    widget = QLabel(text)
    _dress(widget, muted, size, bold)
    if wrap:
        widget.setWordWrap(True)
        widget.setMinimumWidth(40)
        policy = QSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        policy.setHeightForWidth(True)
        widget.setSizePolicy(policy)
    return widget


def _dress(widget: QLabel, muted: bool, size: int, bold: bool) -> None:
    widget.setTextFormat(Qt.TextFormat.PlainText)
    widget.setFont(font(size, bold))
    if muted:
        set_text_color(widget, MUTED)


def set_text_color(widget: QWidget, color: str) -> None:
    palette = widget.palette()
    palette.setColor(QPalette.ColorRole.WindowText, QColor(color))
    widget.setPalette(palette)


class LineLabel(QLabel):
    """One line that is shortened with … instead of widening its window."""

    def __init__(self, text: str = "", *, muted: bool = False, size: int = 13, bold: bool = False) -> None:
        super().__init__(text)
        _dress(self, muted, size, bold)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def minimumSizeHint(self) -> QSize:
        return QSize(30, super().minimumSizeHint().height())

    def paintEvent(self, _event) -> None:
        shown = self.fontMetrics().elidedText(self.text(), Qt.TextElideMode.ElideRight, self.width())
        self.setToolTip(self.text() if shown != self.text() else "")
        painter = QPainter(self)
        painter.setPen(self.palette().color(QPalette.ColorRole.WindowText))
        painter.drawText(self.rect(), Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, shown)


class NameLabel(QLabel):
    """A file name that wraps after its separators, where Qt only breaks at spaces.

    A zero-width space would do, but the font has none and macOS then searches every other font.
    """

    def __init__(self, text: str = "", *, muted: bool = False, size: int = 13, bold: bool = False) -> None:
        super().__init__(text)
        _dress(self, muted, size, bold)
        self.setWordWrap(True)  # Without it Qt drops the height for width again when the font arrives.
        policy = QSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        policy.setHeightForWidth(True)
        self.setSizePolicy(policy)

    def lines(self, width: int) -> list[str]:
        measure, lines, line = self.fontMetrics().horizontalAdvance, [], ""
        for part in re.findall(r"[^\s_\-./]*[\s_\-./]+|[^\s_\-./]+", self.text()):
            if line and measure((line + part).rstrip()) > width:
                lines.append(line.rstrip())
                line = ""
            line += part
            while len(line) > 1 and measure(line.rstrip()) > width:  # A single word longer than the label.
                fits = next((end for end in range(len(line) - 1, 1, -1) if measure(line[:end]) <= width), 1)
                lines.append(line[:fits])
                line = line[fits:]
        return [*lines, line.rstrip()]

    def heightForWidth(self, width: int) -> int:
        return len(self.lines(width)) * self.fontMetrics().lineSpacing()

    def sizeHint(self) -> QSize:
        return QSize(self.fontMetrics().horizontalAdvance(self.text()), self.fontMetrics().lineSpacing())

    def minimumSizeHint(self) -> QSize:
        return QSize(40, self.fontMetrics().lineSpacing())

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setPen(self.palette().color(QPalette.ColorRole.WindowText))
        painter.drawText(self.rect(), Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, "\n".join(self.lines(self.width())))


def short_path(path: Path | str, limit: int = 46) -> str:
    """Keep the end of a long folder path, which names the show."""
    path = Path(path)
    if len(str(path)) <= limit or len(path.parts) < 3:
        return str(path)
    return str(Path("…", *path.parts[-2:]))


class Button(QPushButton):
    """A push button that Enter presses too, as it does everywhere else in SCENE."""

    def __init__(self, text: str, command: Callable[[], object] | None = None, *, accent: bool = False,
                 compact: bool = False, narrow: bool = False, tag: str | None = None, toggle: bool = False, width: int = 0) -> None:
        super().__init__(text)
        self.setFont(font(12 if compact else 13, accent or tag is not None))
        self.setFixedHeight(28 if compact else 36)
        self.setAutoDefault(False)
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)  # A click leaves Space and Enter to what had them.
        for name, value in (("accent", accent), ("narrow", narrow), ("tag", tag)):
            if value:
                self.setProperty(name, value)
        self._width = width or (0 if compact else 96)
        if toggle:
            self.setCheckable(True)
        if command is not None:
            self.clicked.connect(lambda _checked=False: command())

    def sizeHint(self) -> QSize:
        """At least the chosen width, but always room for the whole text."""
        return super().sizeHint().expandedTo(QSize(self._width, 0))

    def nextCheckState(self) -> None:
        """A toggle shows the app's state; the command decides whether it changes."""

    def keyPressEvent(self, event) -> None:
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.click()
        else:
            super().keyPressEvent(event)


class Segments(QFrame):
    """A row of mutually exclusive choices. ``chosen`` reports only the operator's choice."""

    chosen = Signal(object)

    def __init__(self, options: Iterable[tuple[object, str]], *, size: int = 13, height: int = 28, tagged: bool = False) -> None:
        super().__init__(objectName="segments")
        self._buttons: dict[object, QPushButton] = {}
        self._group = QButtonGroup(self)
        layout = arrange(QHBoxLayout(self), margins=(2, 2, 2, 2), spacing=1)
        for key, text in options:
            control = QPushButton(text)
            control.setFont(font(size, tagged))
            control.setFixedHeight(height - 4)
            control.setCheckable(True)
            control.setFocusPolicy(Qt.FocusPolicy.TabFocus)
            if tagged:
                control.setProperty("tag", key)
            control.clicked.connect(lambda _checked=False, k=key: self.chosen.emit(k))
            self._group.addButton(control)
            self._buttons[key] = control
            layout.addWidget(control)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)

    def value(self) -> object:
        return next((key for key, control in self._buttons.items() if control.isChecked()), None)

    def set(self, key: object) -> None:
        self._buttons[key].setChecked(True)

    def choose(self, key: object) -> None:
        """Press a choice."""
        self._buttons[key].click()


class Slider(QSlider):
    """A slider over real numbers that jumps to where it is pressed.

    ``moved`` reports only what the operator does, never ``set``.
    """

    moved = Signal(float)
    settled = Signal()  # The end of a drag, a click or a key press.

    def __init__(self, low: float, high: float, value: float, step: float = 1, *, width: int = 0) -> None:
        super().__init__(Qt.Orientation.Horizontal)
        self.low, self.step = low, step
        self.set_high(high)
        self.set(value)
        if width:
            self.setFixedWidth(width)
        else:
            self.setMinimumWidth(60)
        self.actionTriggered.connect(self._acted)

    def set_high(self, high: float) -> None:
        self.setRange(0, max(1, round((high - self.low) / self.step)))

    def get(self) -> float:
        return round(self.low + self.sliderPosition() * self.step, 6)

    def set(self, value: float) -> None:
        self.setValue(round((value - self.low) / self.step))

    def _acted(self, _action: int) -> None:
        self.moved.emit(self.get())
        self.settled.emit()

    def _press(self, x: float) -> None:
        option = QStyleOptionSlider()
        self.initStyleOption(option)
        style, handle = self.style(), 15
        groove = style.subControlRect(QStyle.ComplexControl.CC_Slider, option, QStyle.SubControl.SC_SliderGroove, self)
        self.setValue(QStyle.sliderValueFromPosition(self.minimum(), self.maximum(), round(x - groove.x() - handle / 2),
                                                     max(1, groove.width() - handle)))
        self.moved.emit(self.get())

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.setSliderDown(True)
            self._press(event.position().x())

    def mouseMoveEvent(self, event) -> None:
        if self.isSliderDown():
            self._press(event.position().x())

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self.isSliderDown():
            self.setSliderDown(False)
            self.settled.emit()

    def wheelEvent(self, event) -> None:
        event.ignore()  # Scrolling a list past a slider must not change it.


class Entry(QLineEdit):
    """A text field. ``committed`` reports Enter and, after an edit, leaving the field."""

    committed = Signal()

    def __init__(self, text: str = "", *, width: int = 0, height: int = 28, size: int = 12, hint: str = "") -> None:
        super().__init__(text)
        self.setFont(font(size))
        self.setFixedHeight(height)
        self.setPlaceholderText(hint)
        if width:
            self.setFixedWidth(width)
        else:
            self.setMinimumWidth(60)
        self.editingFinished.connect(self.committed)


class CheckBox(QCheckBox):
    def __init__(self, text: str = "", checked: bool = False, command: Callable[[], object] | None = None) -> None:
        super().__init__(text)
        self.setChecked(checked)
        if command is not None:
            self.toggled.connect(lambda _checked: command())

    def keyPressEvent(self, event) -> None:
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.click()
        else:
            super().keyPressEvent(event)


def paint_badge(painter: QPainter, box: QRectF, category: str | None) -> None:
    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor(CATEGORY_COLORS[category]))
    painter.drawRoundedRect(box, box.height() / 2, box.height() / 2)
    painter.setPen(QColor("white" if category else TEXT))
    painter.setFont(font(11, True))
    painter.drawText(box, Qt.AlignmentFlag.AlignCenter, CATEGORY_LABELS[category])
    painter.restore()


class CategoryBadge(QPushButton):
    """A clickable BGM/SFX tag; ＋ invites the operator to tag an unknown cue."""

    def __init__(self, category: str | None, choose: Callable[[str | None], None]) -> None:
        super().__init__()
        self.category = category
        self.setFixedSize(44, 22)
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self.setAutoDefault(False)
        self.clicked.connect(lambda _checked=False: ask_category(self, self.mapToGlobal(QPoint(0, self.height())), choose))

    def set_category(self, category: str | None) -> None:
        self.category = category
        self.update()

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        paint_badge(painter, QRectF(self.rect()).adjusted(1, 1, -1, -1), self.category)
        if self.hasFocus():
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setPen(QColor(TEXT))
            painter.drawRoundedRect(QRectF(self.rect()).adjusted(.5, .5, -.5, -.5), 10, 10)


# Menus and dialogs ----------------------------------------------------------------

def popup(owner: QWidget, position: QPoint, actions: Sequence[tuple[str, Callable[[], object]] | None]) -> QMenu:
    """Show a context menu without blocking; ``None`` is a separator."""
    menu = QMenu(owner)
    menu.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
    for action in actions:
        if action is None:
            menu.addSeparator()
        else:
            text, command = action
            # The menu is gone by the time a command opens a dialog of its own.
            menu.addAction(text).triggered.connect(lambda _checked=False, c=command: QTimer.singleShot(0, owner, c))
    menu.popup(position)
    return menu


def category_actions(choose: Callable[[str | None], None]) -> list[tuple[str, Callable[[], object]]]:
    """The tag choices; ``None`` means automatic tagging."""
    return [(tr("BGM 딱지"), lambda: choose("bgm")), (tr("SFX 딱지"), lambda: choose("sfx")),
            (tr("자동 (파일명·폴더 기준)"), lambda: choose(None))]


def ask_category(owner: QWidget, position: QPoint, choose: Callable[[str | None], None]) -> QMenu:
    return popup(owner, position, category_actions(choose))


def ask(parent: QWidget, title: str, text: str) -> bool:
    return QMessageBox.question(parent, title, text) == QMessageBox.StandardButton.Yes


def show_error(parent: QWidget, title: str, text: str) -> QMessageBox:
    """Report without blocking: sound, fades and video go on behind the message."""
    box = QMessageBox(QMessageBox.Icon.Critical, title, text, QMessageBox.StandardButton.Ok, parent)
    box.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
    box.open()
    return box


def _filters(kinds: Sequence[tuple[str, str]]) -> str:
    return ";;".join(f"{name} ({patterns})" for name, patterns in kinds)


def pick_folder(parent: QWidget, title: str, start: Path | str | None = None) -> Path | None:
    chosen = QFileDialog.getExistingDirectory(parent, title, str(start or ""))
    return Path(chosen) if chosen else None


def pick_file(parent: QWidget, title: str, kinds: Sequence[tuple[str, str]]) -> Path | None:
    chosen, _kind = QFileDialog.getOpenFileName(parent, title, "", _filters(kinds))
    return Path(chosen) if chosen else None


def pick_files(parent: QWidget, title: str, kinds: Sequence[tuple[str, str]]) -> list[Path]:
    return [Path(chosen) for chosen in QFileDialog.getOpenFileNames(parent, title, "", _filters(kinds))[0]]


def pick_mp3(parent: QWidget, title: str, suggestion: Path) -> Path | None:
    """Ask where to save; the name always ends in .mp3."""
    chosen, _kind = QFileDialog.getSaveFileName(parent, title, str(suggestion), _filters([(tr("MP3 음원"), "*.mp3")]))
    if not chosen:
        return None
    path = Path(chosen)
    if path.suffix.lower() == ".mp3":
        return path
    path = path.with_name(path.name + ".mp3")
    # The dialog only asked about the name without its ending.
    return path if not path.exists() or ask(parent, title, tr("같은 이름의 파일이 있습니다. 바꿀까요?\n{path}", path=path)) else None
