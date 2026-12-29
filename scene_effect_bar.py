"""The strip under the waveform that holds the settings of one chosen effect."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from PySide6.QtWidgets import QStackedLayout, QWidget

from backend import AppError
from i18n import tr
from scene_library import bounded_number
from ui_theme import Button, Card, Entry, Segments, Slider, label, row


@dataclass(frozen=True)
class Range:
    key: str
    title: str
    low: float
    high: float
    initial: float
    step: float = 1


@dataclass(frozen=True)
class Choice:
    key: str
    options: tuple[tuple[object, str], ...]
    initial: object


@dataclass(frozen=True)
class Form:
    """``apply`` and ``preview`` receive the values by key."""
    controls: tuple[Range | Choice, ...]
    apply: Callable[[dict], None]
    preview: Callable[[dict], None] | None = None


class _Page(QWidget):
    """One effect's settings, which keep their values while another effect is open."""

    def __init__(self, bar: EffectBar, form: Form) -> None:
        super().__init__()
        self._bar, self.form = bar, form
        self.fields: dict[str, Entry | Segments] = {}
        items = []
        for control in form.controls:
            items += self._range(control) if isinstance(control, Range) else self._choice(control)
        self.buttons = [Button(tr("적용"), lambda: self.submit(form.apply), accent=True, compact=True)]
        if form.preview is not None:
            self.buttons.insert(0, Button(tr("미리듣기"), lambda: self.submit(form.preview), compact=True))
        self.setLayout(row(*items, 1, *self.buttons, Button("×", bar.on_close, compact=True, narrow=True, width=28),
                           margins=(10, 5, 8, 5), spacing=5))

    def _range(self, control: Range) -> list[QWidget]:
        slider = Slider(control.low, control.high, control.initial, control.step, width=76)
        field = Entry(f"{control.initial:g}", width=46, height=26)
        slider.moved.connect(lambda value: field.setText(f"{value:g}"))

        def follow(text: str) -> None:
            try:
                slider.set(max(control.low, min(control.high, float(text))))
            except ValueError:
                pass  # Checked when it is applied.

        field.textEdited.connect(follow)
        field.returnPressed.connect(lambda: self.submit(self.form.apply))
        self.fields[control.key] = field
        return [label(control.title, size=12), slider, field]

    def _choice(self, control: Choice) -> list[QWidget]:
        choice = Segments(control.options, size=12, height=26)
        choice.set(control.initial)
        self.fields[control.key] = choice
        return [choice]

    def values(self) -> dict:
        return {control.key: bounded_number(self.fields[control.key].text(), control.title, control.low, control.high)
                if isinstance(control, Range) else self.fields[control.key].value() for control in self.form.controls}

    def submit(self, action: Callable[[dict], None]) -> None:
        try:
            values = self.values()
        except AppError as exc:
            self._bar.on_error(str(exc))
            return
        action(values)


class EffectBar(Card):
    """Shows one effect's page; each page is built once."""

    def __init__(self, *, on_error: Callable[[str], None], on_close: Callable[[], None]) -> None:
        super().__init__("#eaf1fc")
        self.on_error, self.on_close = on_error, on_close
        self._stack = QStackedLayout(self)
        self._pages: dict[str, _Page] = {}
        self.setFixedHeight(38)

    @property
    def page(self) -> _Page | None:
        return self._stack.currentWidget()

    @property
    def buttons(self) -> list[Button]:
        return self.page.buttons if self.page is not None else []

    def show_form(self, name: str, form: Form) -> None:
        if name not in self._pages:
            self._pages[name] = _Page(self, form)
            self._stack.addWidget(self._pages[name])
        self._stack.setCurrentWidget(self._pages[name])
