"""Shared CustomTkinter appearance and privately loaded Korean fonts."""

from __future__ import annotations

import ctypes
from pathlib import Path
import sys
import tkinter as tk
from tkinter import font as tkfont

import customtkinter as ctk
from ui_translations import tr


VERSION = "1.2"
FONT_FAMILY = "NanumGothic"
BACKGROUND = "#f3f6fa"
TEXT = "#17253d"
MUTED = "#66758c"
ACCENT = "#2563eb"
# BGM is blue and SFX is orange everywhere: badges, row tints and waveforms.
CATEGORY_LABELS = {"bgm": "BGM", "sfx": "SFX", None: "＋"}
CATEGORY_COLORS = {"bgm": "#2563eb", "sfx": "#c2410c", None: "#d4deed"}
CATEGORY_WAVES = {"bgm": "#3b82f6", "sfx": "#f97316", None: "#7d8da6"}
CATEGORY_TINTS = {"bgm": "#eef4ff", "sfx": "#fff3e8", None: "white"}
_loaded_fonts: list[Path] = []


def enable_dpi_awareness() -> None:
    """Set awareness before Tk caches the display's pixel dimensions."""
    if sys.platform == "win32":
        try:
            # Match CustomTkinter's per-monitor awareness, but run before its
            # Tk superclass creates the first window and caches screen sizes.
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
        except (AttributeError, OSError):
            try:
                ctypes.windll.user32.SetProcessDPIAware()
            except (AttributeError, OSError):
                pass


def resource_dir() -> Path:
    return Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))


def prepare_ui() -> None:
    """Register bundled fonts before creating Tk; never install system fonts."""
    enable_dpi_awareness()
    ctk.set_appearance_mode("light")
    ctk.set_default_color_theme("blue")
    # The stock grey segments have too little contrast to read from a distance.
    theme = ctk.ThemeManager.theme
    theme["CTkSegmentedButton"].update(fg_color="#dbe4f1", unselected_color="#dbe4f1", unselected_hover_color="#cbd8ea",
                                       selected_color="#a9c6fb", selected_hover_color="#9abcfa",
                                       text_color=TEXT, text_color_disabled="#7d8da6")
    theme["CTkProgressBar"].update(fg_color="#d5dfee", progress_color=ACCENT)
    theme["CTkSlider"].update(fg_color="#c5d1e3", progress_color="#7fa6f5", button_color=ACCENT,
                              button_hover_color="#1d4ed8")
    theme["CTkScrollableFrame"].update(label_fg_color="#dbe4f1")
    theme["CTkScrollbar"].update(button_color="#b4c1d4", button_hover_color="#8fa0b8")
    if _loaded_fonts:
        return
    for name in ("NanumGothic-Regular.ttf", "NanumGothic-Bold.ttf"):
        path = resource_dir() / "assets" / "fonts" / name
        if not path.is_file():
            raise RuntimeError(tr("동봉된 글꼴 파일을 찾을 수 없습니다: {path}", path=path))
        if sys.platform == "win32":
            add_font = ctypes.windll.gdi32.AddFontResourceExW
            add_font.argtypes = [ctypes.c_wchar_p, ctypes.c_uint, ctypes.c_void_p]
            add_font.restype = ctypes.c_int
            loaded = add_font(str(path), 0x10, None)  # FR_PRIVATE: this process only.
        else:
            loaded = ctk.FontManager.load_font(str(path))
        if not loaded:
            raise RuntimeError(tr("동봉된 글꼴을 불러올 수 없습니다: {path}", path=path))
        _loaded_fonts.append(path)


def configure_fonts(root) -> None:
    for name in ("TkDefaultFont", "TkTextFont", "TkMenuFont", "TkHeadingFont", "TkFixedFont"):
        tkfont.nametofont(name, root=root).configure(family=FONT_FAMILY, size=10)
    # CustomTkinter's widget defaults use pixel sizes.
    ctk.ThemeManager.theme["CTkFont"]["family"] = FONT_FAMILY


def fit_window(root, *, width: int, height: int, min_width: int, min_height: int) -> None:
    """Fit logical CTk dimensions inside the physical Windows work area."""
    left, top = 0, 0
    right, bottom = root.winfo_screenwidth(), root.winfo_screenheight()
    if sys.platform == "win32":
        from ctypes import wintypes
        area = wintypes.RECT()
        if ctypes.windll.user32.SystemParametersInfoW(0x0030, 0, ctypes.byref(area), 0):
            left, top, right, bottom = area.left, area.top, area.right, area.bottom
    scale = root._get_window_scaling()
    logical_width = max(320, int((right - left - 48) / scale))
    logical_height = max(320, int((bottom - top - 76) / scale))
    width, height = min(width, logical_width), min(height, logical_height)
    root.minsize(min(min_width, width), min(min_height, height))
    x = left + max(8, int((right - left - width * scale) / 2))
    y = top + max(8, int((bottom - top - height * scale - 38) / 2))
    root.geometry(f"{width}x{height}+{x}+{y}")


def font(size: int = 13, weight: str = "normal") -> ctk.CTkFont:
    return ctk.CTkFont(family=FONT_FAMILY, size=size, weight=weight)


def font_report(root) -> dict:
    regular = tkfont.Font(root=root, family=FONT_FAMILY, size=12)
    bold = tkfont.Font(root=root, family=FONT_FAMILY, size=12, weight="bold")
    if regular.actual("family").lower() != FONT_FAMILY.lower():
        raise RuntimeError(tr("동봉된 나눔고딕 글꼴이 적용되지 않았습니다."))
    return {"family": regular.actual("family"), "bold_family": bold.actual("family"),
            "files": [str(path) for path in _loaded_fonts],
            "korean_width": regular.measure("한글 음원 다운로드")}


def button(master, *, accent: bool = False, compact: bool = False, **kwargs) -> ctk.CTkButton:
    face = font(12 if compact else 13, "bold" if accent else "normal")
    # A button inside a hidden page can keep its first width, so ask for the whole text at once.
    width = max(kwargs.pop("width", 84 if compact else 100), face.measure(kwargs.get("text", "")) + 14)
    widget = ctk.CTkButton(
        master, height=kwargs.pop("height", 28 if compact else 36), width=width, font=face,
        fg_color=ACCENT if accent else "#e3eaf5",
        hover_color="#1d4ed8" if accent else "#d4deed",
        text_color="white" if accent else TEXT,
        text_color_disabled="#c3d4f8" if accent else "#7d8da6", **kwargs,
    )
    widget._canvas.configure(takefocus=True)
    def activate(_event):
        widget.invoke()
        return "break"
    widget.bind("<Return>", activate)
    widget.bind("<space>", activate)
    return widget


def short_path(path: Path | str, limit: int = 46) -> str:
    """Keep the end of a long folder path, which names the show."""
    path = Path(path)
    if len(str(path)) <= limit or len(path.parts) < 3:
        return str(path)
    return str(Path("…", *path.parts[-2:]))


class CategoryBadge(ctk.CTkButton):
    """A clickable BGM/SFX tag; ＋ invites the operator to tag an unknown cue."""

    def __init__(self, master, category=None, **kwargs) -> None:
        super().__init__(master, width=42, height=20, corner_radius=10, font=font(11, "bold"), **kwargs)
        self.set_category(category)

    def set_category(self, category: str | None) -> None:
        self.category = category
        color = CATEGORY_COLORS[category]
        self.configure(text=CATEGORY_LABELS[category], fg_color=color, hover_color=color,
                       text_color="white" if category else TEXT)


def ask_category(widget, x: int, y: int, choose) -> None:
    """Pop up the tag menu; ``choose(None)`` means automatic tagging."""
    menu = tk.Menu(widget, tearoff=False)
    menu.add_command(label=tr("BGM 딱지"), foreground=CATEGORY_COLORS["bgm"], command=lambda: choose("bgm"))
    menu.add_command(label=tr("SFX 딱지"), foreground=CATEGORY_COLORS["sfx"], command=lambda: choose("sfx"))
    menu.add_separator()
    menu.add_command(label=tr("자동 (파일명·폴더 기준)"), command=lambda: choose(None))
    try:
        menu.tk_popup(x, y)
    finally:
        menu.grab_release()


class CheckBox(ctk.CTkCheckBox):
    """Expose CTk's pointer-only checkbox to keyboard focus and activation."""

    def __init__(self, master, **kwargs):
        super().__init__(master, **kwargs)
        self._canvas.configure(takefocus=self.cget("state") == "normal")
        self._text_label.configure(highlightthickness=1,
                                   highlightbackground=self._text_label.cget("background"))
        self.bind("<space>", self._activate_from_keyboard)
        self.bind("<Return>", self._activate_from_keyboard)
        self.bind("<FocusIn>", lambda _event: self._text_label.configure(highlightbackground=ACCENT))
        self.bind("<FocusOut>", lambda _event: self._text_label.configure(
            highlightbackground=self._text_label.cget("background")))

    def _activate_from_keyboard(self, _event=None) -> str:
        self.toggle()  # CTkCheckBox.toggle respects the disabled state.
        return "break"

    def configure(self, **kwargs):
        super().configure(**kwargs)
        if "state" in kwargs and hasattr(self, "_canvas"):
            self._canvas.configure(takefocus=kwargs["state"] == "normal")


def label(master, *, muted: bool = False, size: int = 13, bold: bool = False, **kwargs) -> ctk.CTkLabel:
    return ctk.CTkLabel(master, font=font(size, "bold" if bold else "normal"),
                        text_color=MUTED if muted else TEXT, anchor="w", height=22, **kwargs)
