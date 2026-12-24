"""The strip under the waveform that holds the settings of one chosen effect."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
import tkinter as tk

import customtkinter as ctk

from backend import AppError
from i18n import tr
from scene_library import bounded_number
from ui_theme import button, font, label


@dataclass(frozen=True)
class Slider:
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
    controls: tuple[Slider | Choice, ...]
    apply: Callable[[dict], None]
    preview: Callable[[dict], None] | None = None


class _Page(ctk.CTkFrame):
    """One effect's settings, which keep their values while another effect is open."""

    def __init__(self, parent: EffectBar, form: Form) -> None:
        super().__init__(parent, fg_color="transparent")
        self.bar, self.form = parent, form
        self.readers: dict[str, Callable[[], object]] = {}
        for control in form.controls:
            if isinstance(control, Slider):
                self._add_slider(control)
            else:
                self._add_choice(control)
        close = button(self, text="✕", compact=True, width=28, command=parent.on_close)
        close.pack(side="right", padx=(4, 8), pady=5)
        self.apply_button = button(self, text=tr("적용"), accent=True, compact=True, width=56,
                                   command=lambda: self.submit(form.apply))
        self.apply_button.pack(side="right", padx=(4, 0), pady=5)
        self.buttons = [self.apply_button]
        if form.preview is not None:
            preview = button(self, text=tr("미리듣기"), compact=True, width=66, command=lambda: self.submit(form.preview))
            preview.pack(side="right", padx=(4, 0), pady=5)
            self.buttons.append(preview)

    def _add_slider(self, control: Slider) -> None:
        label(self, text=control.title, size=12).pack(side="left", padx=(10, 4), pady=5)
        value = tk.StringVar(self, f"{control.initial:g}")
        steps = round((control.high - control.low) / control.step)
        slider = ctk.CTkSlider(self, from_=control.low, to=control.high, number_of_steps=steps, width=76, height=16,
                               command=lambda moved: value.set(f"{round(moved / control.step) * control.step + 0.0:g}"))
        slider.set(control.initial)
        slider.pack(side="left")
        entry = ctk.CTkEntry(self, textvariable=value, width=44, height=26, font=font(12), justify="right")
        entry.pack(side="left", padx=(3, 0))

        def follow(_event) -> None:
            try:
                slider.set(max(control.low, min(control.high, float(value.get()))))
            except ValueError:
                pass  # Checked when it is applied.

        entry.bind("<KeyRelease>", follow)
        entry.bind("<Return>", lambda _event: self.submit(self.form.apply))
        self.readers[control.key] = value.get

    def _add_choice(self, control: Choice) -> None:
        names = dict(control.options)
        value = tk.StringVar(self, names[control.initial])
        ctk.CTkSegmentedButton(self, values=list(names.values()), variable=value, font=font(12), height=26).pack(
            side="left", padx=(10, 0), pady=5)
        self.readers[control.key] = lambda: next(key for key, text in names.items() if text == value.get())

    def values(self) -> dict:
        result = {}
        for control in self.form.controls:
            value = self.readers[control.key]()
            if isinstance(control, Slider):
                value = bounded_number(value, control.title, control.low, control.high)
            result[control.key] = value
        return result

    def submit(self, action: Callable[[dict], None]) -> None:
        try:
            values = self.values()
        except AppError as exc:
            self.bar.on_error(str(exc))
            return
        action(values)


class EffectBar(ctk.CTkFrame):
    """Shows one effect's page. Pages are built once: discarded Tk variables could
    otherwise be finalized on a worker thread, which has to wait for the interface."""

    def __init__(self, parent, *, on_error: Callable[[str], None], on_close: Callable[[], None]) -> None:
        super().__init__(parent, fg_color="#eaf1fc", corner_radius=8)
        self.on_error, self.on_close = on_error, on_close
        self.page: _Page | None = None
        self._pages: dict[str, _Page] = {}

    @property
    def buttons(self) -> list[ctk.CTkButton]:
        return self.page.buttons if self.page is not None else []

    def show(self, name: str, form: Form) -> None:
        if name not in self._pages:
            self._pages[name] = _Page(self, form)
        if self.page is not None:
            self.page.pack_forget()
        self.page = self._pages[name]
        self.page.pack(fill="x")
