"""Draw the icon files in installer/ again after changing ui_theme.draw_icon.

    uv run --with pillow tools/make_icons.py
"""

import io
import os
from pathlib import Path
import sys

os.environ["QT_QPA_PLATFORM"] = "offscreen"
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from PIL import Image  # noqa: E402
from PySide6.QtCore import QBuffer  # noqa: E402

from ui_theme import draw_icon, prepare_ui  # noqa: E402


def draw(size: int, **options) -> Image.Image:
    buffer = QBuffer()
    buffer.open(QBuffer.OpenModeFlag.WriteOnly)
    draw_icon(size, **options).save(buffer, "PNG")
    return Image.open(io.BytesIO(buffer.data().data())).convert("RGBA")


if __name__ == "__main__":
    prepare_ui()
    folder = ROOT / "installer"
    draw(256).save(folder / "scene-app.png")
    # Every size is drawn for itself, which keeps the small ones sharp.
    sizes = [256, 128, 64, 48, 40, 32, 24, 20, 16]
    images = [draw(size) for size in sizes]
    images[0].save(folder / "scene-app.ico", sizes=[(size, size) for size in sizes], append_images=images[1:])
    # macOS leaves a margin around the shape.
    images = [draw(size, inset=.1) for size in (1024, 512, 256, 128, 64, 32, 16)]
    images[0].save(folder / "scene-app.icns", append_images=images[1:])
