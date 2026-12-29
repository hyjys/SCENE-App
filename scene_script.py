"""Local stage scripts, persistent visual notes and explicit audio cue triggers.

PDF pages are drawn one at a time by PyMuPDF. Notes are only drawn over them, so
neither a script nor its PDF is ever rewritten.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
import hashlib
import json
import math
from pathlib import Path
import re
import uuid

from PySide6.QtCore import QPoint, QPointF, QRect, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QImage, QPainter, QPen, QTextCharFormat, QTextCursor
from PySide6.QtWidgets import QColorDialog, QComboBox, QDialog, QGridLayout, QScrollArea, QTextEdit, QVBoxLayout, QWidget

from i18n import tr
from scene_settings import atomic_write_json
from scene_tasks import every
from ui_theme import (BACKGROUND, Button, Card, Entry, LineLabel, Rows, arrange, column, font, label, pick_file, row)


ACTIONS = {"play": "재생", "pause": "일시정지", "stop": "정지",
           "fade_in": "오토 페이드인", "fade_out": "오토 페이드아웃",
           "volume": "볼륨 변경", "seek": "재생 위치 이동"}
_COLORS = {"YELLOW": "#fff59d", "BRIGHT_GREEN": "#a5d6a7", "TURQUOISE": "#80deea",
           "PINK": "#f48fb1", "BLUE": "#90caf9", "RED": "#ef9a9a",
           "DARK_BLUE": "#7986cb", "TEAL": "#80cbc4", "GREEN": "#81c784",
           "VIOLET": "#ce93d8", "DARK_RED": "#e57373", "DARK_YELLOW": "#dce775",
           "GRAY_50": "#bdbdbd", "GRAY_25": "#e0e0e0", "BLACK": "#757575"}


class ScriptError(ValueError):
    """An actionable local-document or annotation error."""


@dataclass
class ScriptDocument:
    path: Path
    digest: str
    text: str = ""
    styles: list[dict] = field(default_factory=list)


def read_script(path: str | Path) -> ScriptDocument:
    """Read text without changing the original, retaining DOCX run styles/order."""
    path = Path(path).expanduser().resolve()
    if not path.is_file():
        raise ScriptError(tr("대본 파일을 찾을 수 없습니다."))
    data = path.read_bytes()
    document = ScriptDocument(path, hashlib.sha256(data).hexdigest())
    if path.suffix.lower() in {".txt", ".text"}:
        encodings = ("utf-16",) if data.startswith((b"\xff\xfe", b"\xfe\xff")) else ("utf-8-sig", "cp949")
        for encoding in encodings:
            try:
                document.text = data.decode(encoding)
                break
            except UnicodeError:
                continue
        else:
            raise ScriptError(tr("텍스트 인코딩을 읽을 수 없습니다. UTF-8로 저장해 주세요."))
        document.text = document.text.replace("\r\n", "\n").replace("\r", "\n")
    elif path.suffix.lower() == ".docx":
        try:
            from docx import Document
            from docx.table import Table
            from docx.text.paragraph import Paragraph
        except ImportError as exc:
            raise ScriptError(tr("DOCX 보기에 python-docx가 필요합니다.")) from exc
        try:
            source = Document(path)
            chunks: list[str] = []
            offset = 0

            def append(text: str, style: dict | None = None) -> None:
                nonlocal offset
                if style and text:
                    document.styles.append({"start": offset, "end": offset + len(text), **style})
                chunks.append(text)
                offset += len(text)

            def paragraph_text(paragraph) -> None:
                for item in paragraph.iter_inner_content():
                    runs = item.runs if hasattr(item, "runs") else [item]
                    for run in runs:
                        style = {}
                        if run.bold:
                            style["bold"] = True
                        if run.italic:
                            style["italic"] = True
                        if run.font.color.rgb is not None:
                            style["foreground"] = "#" + str(run.font.color.rgb)
                        if run.font.highlight_color is not None:
                            name = str(run.font.highlight_color).split(" ")[0]
                            if name in _COLORS:
                                style["background"] = _COLORS[name]
                        append(run.text, style)
                append("\n")

            def blocks(container) -> None:
                for block in container.iter_inner_content():
                    if isinstance(block, Paragraph):
                        paragraph_text(block)
                    elif isinstance(block, Table):
                        for row in block.rows:
                            seen = set()
                            for cell in row.cells:
                                if cell._tc in seen:
                                    continue
                                seen.add(cell._tc)
                                blocks(cell)
                                append("\t")
                            append("\n")

            blocks(source)
            document.text = "".join(chunks)
        except Exception as exc:
            raise ScriptError(tr("DOCX를 읽을 수 없습니다: {error}", error=exc)) from exc
    elif path.suffix.lower() != ".pdf":
        raise ScriptError(tr("TXT, DOCX, PDF 대본을 선택해 주세요."))
    return document


def annotation_path(document: ScriptDocument) -> Path:
    return document.path.with_name(document.path.name + ".scene.json")


def validate_annotation(item: dict, document: ScriptDocument) -> dict:
    """Validate persisted input before it reaches the viewer or cue callbacks."""
    if not isinstance(item, dict) or item.get("kind") not in {"highlight", "color", "cue"}:
        raise ScriptError(tr("지원하지 않는 대본 표시 형식입니다."))
    item = dict(item)
    if not isinstance(item.get("id"), str) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,80}", item["id"]):
        raise ScriptError(tr("대본 표시 ID가 잘못되었습니다."))
    if document.path.suffix.lower() == ".pdf":
        if type(item.get("page")) is not int or item["page"] < 0:
            raise ScriptError(tr("PDF 표시 페이지가 잘못되었습니다."))
        rect = item.get("rect")
        if (not isinstance(rect, list) or len(rect) != 4
                or any(type(v) not in (int, float) or not math.isfinite(v) or not 0 <= v <= 1 for v in rect)
                or rect[0] >= rect[2] or rect[1] >= rect[3]):
            raise ScriptError(tr("PDF 표시 범위가 잘못되었습니다."))
    elif (type(item.get("start")) is not int or type(item.get("end")) is not int
          or not 0 <= item["start"] < item["end"] <= len(document.text)):
        raise ScriptError(tr("대본 표시의 글자 범위가 잘못되었습니다."))
    if item["kind"] == "cue":
        if item.get("action") not in ACTIONS or not isinstance(item.get("target"), str):
            raise ScriptError(tr("오디오 큐의 동작 또는 대상이 잘못되었습니다."))
        item["target"] = item["target"].strip()
        if len(item["target"]) > 300:
            raise ScriptError(tr("오디오 큐 대상이 너무 깁니다."))
        if item["action"] in {"volume", "seek"}:
            value = item.get("value")
            if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
                raise ScriptError(tr("볼륨·재생 위치는 0 이상의 유한한 숫자여야 합니다."))
            if item["action"] == "volume" and value > 100:
                raise ScriptError(tr("볼륨은 0~100% 범위로 입력해 주세요."))
    elif not isinstance(item.get("color"), str) or not re.fullmatch(r"#[0-9a-fA-F]{6}", item["color"]):
        raise ScriptError(tr("표시 색상은 #RRGGBB 형식이어야 합니다."))
    return item


def load_annotations(document: ScriptDocument) -> list[dict]:
    path = annotation_path(document)
    if not path.exists():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or data.get("version") != 1:
            raise ScriptError(tr("지원하지 않는 대본 표시 파일 버전입니다."))
        if data.get("document_sha256") != document.digest:
            raise ScriptError(tr("대본 원본이 변경되어 이전 표시를 적용하지 않았습니다. 표시 파일을 확인해 주세요."))
        items = data.get("annotations")
        if not isinstance(items, list) or len(items) > 10000:
            raise ScriptError(tr("대본 표시 목록이 잘못되었습니다."))
        result = [validate_annotation(item, document) for item in items]
        if len({item["id"] for item in result}) != len(result):
            raise ScriptError(tr("대본 표시 ID가 중복되었습니다."))
        return result
    except (OSError, ValueError, TypeError) as exc:
        raise ScriptError(tr("대본 표시 파일을 읽을 수 없습니다: {error}", error=exc)) from exc


def save_annotations(document: ScriptDocument, annotations: list[dict]) -> None:
    """Atomically publish sidecar notes; never rewrite a script or its PDF."""
    items = [validate_annotation(item, document) for item in annotations]
    payload = {"version": 1, "document_sha256": document.digest, "annotations": items}
    atomic_write_json(annotation_path(document), payload)


class _PdfPage(QWidget):
    """The visible page, with notes and the rectangle being selected over it."""

    def __init__(self, viewer: PdfViewer) -> None:
        super().__init__()
        self.viewer = viewer
        self.picture: QImage | None = None
        self._from: QPointF | None = None

    def _point(self, event) -> QPointF:
        """The pointer in page coordinates from 0 to 1."""
        at = event.position()
        return QPointF(min(1, max(0, at.x() / self.width())), min(1, max(0, at.y() / self.height())))

    def area(self, rect: list[float]) -> QRectF:
        return QRectF(QPointF(rect[0] * self.width(), rect[1] * self.height()), QPointF(rect[2] * self.width(), rect[3] * self.height()))

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._from = self._point(event)
            for item in self.viewer.notes("cue"):
                if self.area(item["rect"]).contains(event.position()):
                    self.viewer.cue_clicked.emit(item["id"])

    def mouseMoveEvent(self, event) -> None:
        if self._from is not None:
            a, b = self._from, self._point(event)
            self.viewer.selection = [min(a.x(), b.x()), min(a.y(), b.y()), max(a.x(), b.x()), max(a.y(), b.y())]
            self.update()

    def mouseReleaseEvent(self, event) -> None:
        if self._from is not None:
            self.mouseMoveEvent(event)
            self._from = None
            x0, y0, x1, y1 = self.viewer.selection
            if x1 - x0 < .003 or y1 - y0 < .003:
                self.viewer.selection = None
                self.update()

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        if self.picture is not None:
            painter.drawImage(self.rect(), self.picture)
        for item in self.viewer.notes("cue"):
            box = self.area(item["rect"])
            painter.setPen(QPen(QColor("#2563eb"), 2))
            painter.drawRect(box)
            painter.setPen(QColor("#1d4ed8"))
            painter.setFont(font(12, True))
            painter.drawText(box.adjusted(4, 3, 400, 100), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop, "♪ " + item["target"])
        if self.viewer.selection is not None:
            painter.setPen(QPen(QColor("#f97316"), 2, Qt.PenStyle.DashLine))
            painter.drawRect(self.area(self.viewer.selection))


class PdfViewer(QWidget):
    """One page at a time, with rectangle selection; the original stays untouched."""

    cue_clicked = Signal(str)
    failed = Signal(str)

    def __init__(self, file: str | Path) -> None:
        super().__init__()
        import pymupdf
        self._pymupdf = pymupdf
        try:
            self.document = pymupdf.open(str(file))
        except Exception as exc:
            raise ScriptError(tr("PDF를 열 수 없습니다: {error}", error=exc)) from exc
        problem = (tr("암호가 설정된 PDF입니다. 암호를 해제한 사본을 선택해 주세요.") if self.document.needs_pass
                   else "" if len(self.document) else tr("PDF에 페이지가 없습니다."))
        if problem:
            self.document.close()
            raise ScriptError(problem)
        self.page, self.zoom = 0, 1.0
        self.annotations: list[dict] = []
        self.selection: list[float] | None = None
        self._closed = False
        self.page_label = label(muted=True)
        self.page_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.canvas = _PdfPage(self)
        self.scroll = QScrollArea()
        self.scroll.setAlignment(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop)
        self.scroll.setWidget(self.canvas)
        arrange(QVBoxLayout(self), row(Button(tr("◀ 이전"), lambda: self.show_page(self.page - 1), compact=True), (self.page_label, 1),
                                       Button(tr("다음 ▶"), lambda: self.show_page(self.page + 1), compact=True)),
                (Card("#dce3ed", layout=column(self.scroll, margins=(4, 4, 4, 4))), 1))
        # Resizing a window sends many sizes; the page is drawn for the last one.
        self._soon = every(self, 60, self.render_page)
        self._soon.setSingleShot(True)

    def notes(self, kind: str) -> list[dict]:
        return [item for item in self.annotations if item["page"] == self.page and item["kind"] == kind]

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._soon.start()

    def show_page(self, page: int) -> None:
        if 0 <= page < len(self.document):
            self.page, self.selection = page, None
            self.scroll.verticalScrollBar().setValue(0)
            self.render_page()

    def set_zoom(self, zoom: float) -> None:
        self.zoom = max(.5, min(3.0, zoom))
        self.render_page()

    def set_annotations(self, annotations: list[dict]) -> None:
        self.annotations = annotations
        self.render_page()

    def render_page(self) -> None:
        self._soon.stop()
        if self._closed:
            return
        try:
            page = self.document[self.page]
            room = max(240, self.scroll.viewport().width() - 2)
            scale = min(4.0, max(.2, room / page.rect.width * self.zoom))
            sharp = scale * self.devicePixelRatioF()
            pixels = page.get_pixmap(matrix=self._pymupdf.Matrix(sharp, sharp), alpha=False)
            picture = QImage(pixels.samples, pixels.width, pixels.height, pixels.stride, QImage.Format.Format_RGB888)
            self.canvas.picture = self._with_notes(picture.convertToFormat(QImage.Format.Format_RGB32))
            self.canvas.setFixedSize(round(page.rect.width * scale), round(page.rect.height * scale))
            self.canvas.update()
            self.page_label.setText(tr("{page} / {pages} 쪽 · {zoom}%", page=self.page + 1, pages=len(self.document), zoom=round(self.zoom * 100)))
        except Exception as exc:
            self.failed.emit(tr("PDF 페이지를 표시할 수 없습니다: {error}", error=exc))

    def _with_notes(self, picture: QImage) -> QImage:
        def box(item: dict) -> QRect:
            x0, y0, x1, y1 = item["rect"]
            corner = QPoint(round(x0 * picture.width()), round(y0 * picture.height()))
            return QRect(corner, QPoint(round(x1 * picture.width()) - 1, round(y1 * picture.height()) - 1))

        painter = QPainter(picture)
        for item in self.notes("color"):
            # Recolour the ink and keep its shape, also in scanned PDFs: black
            # becomes the colour, and white paper stays white.
            area = box(item)
            painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceOver)
            painter.drawImage(area, picture.copy(area).convertToFormat(QImage.Format.Format_Grayscale8))
            painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_Screen)
            painter.fillRect(area, QColor(item["color"]))
        painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceOver)
        for item in self.notes("highlight"):
            color = QColor(item["color"])
            color.setAlpha(0x66)
            painter.fillRect(box(item), color)
        painter.end()
        return picture

    def close_document(self) -> None:
        if not self._closed:
            self._closed = True
            self._soon.stop()
            self.document.close()


class ScriptText(QTextEdit):
    """The text of a TXT or DOCX script. Positions count characters, as notes store them."""

    clicked = Signal(int)

    def __init__(self) -> None:
        super().__init__()
        self.setReadOnly(True)
        self.setUndoRedoEnabled(False)
        self._wide: list[int] = []  # Characters such as emoji, which Qt counts twice.

    def show_script(self, document: ScriptDocument) -> None:
        self.setExtraSelections([])
        self.setCurrentCharFormat(QTextCharFormat())
        self.setPlainText(document.text)
        self._wide = [index for index, char in enumerate(document.text) if ord(char) > 0xFFFF]
        cursor = QTextCursor(self.document())
        cursor.beginEditBlock()
        for style in document.styles:
            look = QTextCharFormat()
            if style.get("bold"):
                look.setFontWeight(700)
            if style.get("italic"):
                look.setFontItalic(True)
            if "foreground" in style:
                look.setForeground(QColor(style["foreground"]))
            if "background" in style:
                look.setBackground(QColor(style["background"]))
            self._place(cursor, style["start"], style["end"])
            cursor.mergeCharFormat(look)
        cursor.endEditBlock()
        self.verticalScrollBar().setValue(0)

    def _to_qt(self, index: int) -> int:
        return index + sum(wide < index for wide in self._wide)

    def _from_qt(self, position: int) -> int:
        for wide in self._wide:
            if wide + 1 >= position:
                break
            position -= 1
        return position

    def _place(self, cursor: QTextCursor, start: int, end: int) -> None:
        cursor.setPosition(self._to_qt(start))
        cursor.setPosition(self._to_qt(end), QTextCursor.MoveMode.KeepAnchor)

    def selected_range(self) -> tuple[int, int]:
        cursor = self.textCursor()
        return self._from_qt(cursor.selectionStart()), self._from_qt(cursor.selectionEnd())

    def select_range(self, start: int, end: int) -> None:
        cursor = self.textCursor()
        self._place(cursor, start, end)
        self.setTextCursor(cursor)
        self.ensureCursorVisible()

    def show_notes(self, annotations: list[dict]) -> None:
        """Draw notes over the text without changing its document."""
        notes = []
        for item in annotations:
            note = QTextEdit.ExtraSelection()
            if item["kind"] == "cue":
                note.format.setBackground(QColor("#dbeafe"))
                note.format.setForeground(QColor("#1d4ed8"))
                note.format.setFontUnderline(True)
            elif item["kind"] == "highlight":
                note.format.setBackground(QColor(item["color"]))
            else:
                note.format.setForeground(QColor(item["color"]))
            note.cursor = QTextCursor(self.document())
            self._place(note.cursor, item["start"], item["end"])
            notes.append(note)
        self.setExtraSelections(notes)

    def mouseReleaseEvent(self, event) -> None:
        super().mouseReleaseEvent(event)
        if event.button() == Qt.MouseButton.LeftButton and not self.textCursor().hasSelection():
            self.clicked.emit(self._from_qt(self.cursorForPosition(event.position().toPoint()).position()))


class ScriptViewerFrame(QWidget):
    """Right-hand local script surface. Cue GO is the only playback trigger."""

    def __init__(self, on_cue: Callable[..., None], on_error: Callable[[str], None] | None = None) -> None:
        super().__init__()
        self.on_cue, self.on_error = on_cue, on_error
        self.document: ScriptDocument | None = None
        self.annotations: list[dict] = []
        self.pdf: PdfViewer | None = None
        self.font_size = 18
        self._selected_cue: str | None = None
        self._annotation_backup_needed = False
        self.name_label = LineLabel("TXT · DOCX · PDF", size=14, bold=True)
        tools = QGridLayout()
        for place, control in (((0, 0), Button("A－", lambda: self._resize_font(-2), compact=True)),
                               ((0, 1), Button("A＋", lambda: self._resize_font(2), compact=True)),
                               ((0, 2), Button(tr("형광펜"), lambda: self._add_style("highlight"), compact=True)),
                               ((0, 3), Button(tr("글자색"), lambda: self._add_style("color"), compact=True)),
                               ((1, 0, 1, 2), Button(tr("♪ 오디오 큐 추가"), self._add_cue, compact=True, accent=True)),
                               ((1, 2, 1, 2), Button(tr("선택 표시 지우기"), self._remove_selection, compact=True))):
            tools.addWidget(control, *place)
        arrange(tools, margins=(6, 6, 6, 6), spacing=5)
        self.text = ScriptText()
        self.text.setPlainText(tr("대본을 열어 주세요.\n\n글자를 드래그해 형광펜·글자색·오디오 큐를 추가할 수 있습니다.\nPDF는 페이지 위에서 사각형으로 범위를 선택합니다.\n\n오디오 큐는 아래 GO 버튼으로 실행합니다."))
        self.text.clicked.connect(self._text_clicked)
        self.body = QWidget()
        arrange(QVBoxLayout(self.body), self.text)
        self.body.setMinimumHeight(110)
        self.status_label = label(tr("표시는 원본 옆 .scene.json 파일에 자동 저장됩니다."), size=11, muted=True, wrap=True)
        self.cue_list = Rows(margins=(2, 2, 2, 2), spacing=4)
        self.cue_card = Card("#eff5ff", layout=column(label(tr("오디오 하이라이팅 · GO로 실행"), size=12, bold=True), self.cue_list,
                                                      margins=(10, 6, 6, 6), spacing=4))
        self.cue_card.setFixedHeight(108)
        arrange(QVBoxLayout(self), row((self.name_label, 1), Button(tr("대본 열기"), self.open_file, compact=True)),
                Card(BACKGROUND, 6, tools), (self.body, 1), self.status_label, self.cue_card, margins=(12, 4, 12, 12), spacing=6)
        self._apply_font()
        self._refresh_cues()

    def _error(self, message: object) -> None:
        self.status_label.setText(str(message))
        if self.on_error is not None:
            self.on_error(str(message))

    def open_file(self, path: str | Path | None = None) -> None:
        path = path or pick_file(self, tr("대본 선택"), [(tr("대본"), "*.txt *.docx *.pdf"), (tr("텍스트"), "*.txt"),
                                                     (tr("Word 문서"), "*.docx"), ("PDF", "*.pdf")])
        if not path:
            return
        try:
            document = read_script(path)
            # Validate a PDF before replacing an already-open usable document.
            pdf = PdfViewer(document.path) if document.path.suffix.lower() == ".pdf" else None
        except (OSError, ScriptError) as exc:
            self._error(exc)
            return
        self._drop_pdf()
        self.document, self.pdf = document, pdf
        self.annotations, self._selected_cue = [], None
        self._annotation_backup_needed = False
        problem = ""
        try:
            self.annotations = load_annotations(document)
            if pdf is not None:
                self.annotations = [a for a in self.annotations if a["page"] < len(pdf.document)]
        except ScriptError as exc:
            problem = str(exc)
            self._annotation_backup_needed = True
        self.name_label.setText(document.path.name)
        self.text.setVisible(pdf is None)
        if pdf is not None:
            pdf.failed.connect(self._error)
            pdf.cue_clicked.connect(self._select_cue)
            self.body.layout().addWidget(pdf)
        else:
            self.text.show_script(document)
        self._show_notes()
        self._refresh_cues()
        self.status_label.setText(problem or tr("범위 선택 → 표시 추가 · 오디오 큐는 GO로 실행합니다."))

    def _drop_pdf(self) -> None:
        if self.pdf is not None:
            self.pdf.close_document()
            self.pdf.hide()
            self.pdf.deleteLater()
            self.pdf = None

    def _resize_font(self, step: int) -> None:
        if self.pdf is not None:
            self.pdf.set_zoom(self.pdf.zoom + step / 10)
        else:
            self.font_size = max(10, min(48, self.font_size + step))
            self._apply_font()

    def _apply_font(self) -> None:
        self.text.setFont(font(self.font_size))

    def _show_notes(self) -> None:
        if self.pdf is not None:
            self.pdf.set_annotations(self.annotations)
        elif self.document is not None:
            self.text.show_notes(self.annotations)

    def _selection(self, *, allow_page: bool = False) -> dict:
        if self.document is None:
            raise ScriptError(tr("대본을 먼저 열어 주세요."))
        if self.pdf is not None:
            rect = self.pdf.selection or ([.02, .02, .98, .08] if allow_page else None)
            if rect is None:
                raise ScriptError(tr("PDF 위에서 드래그해 표시할 범위를 선택해 주세요."))
            return {"page": self.pdf.page, "rect": list(rect)}
        start, end = self.text.selected_range()
        end = min(len(self.document.text), end)
        if start >= end:
            raise ScriptError(tr("대본에서 표시할 글자를 드래그해 선택해 주세요."))
        return {"start": start, "end": end}

    def _persist(self) -> bool:
        try:
            backup = None
            if self._annotation_backup_needed:
                original = annotation_path(self.document)
                if original.exists():
                    backup = original.with_name(original.name + ".backup-" + uuid.uuid4().hex[:8])
                    with backup.open("xb") as stream:
                        stream.write(original.read_bytes())
                self._annotation_backup_needed = False
            save_annotations(self.document, self.annotations)
            self.status_label.setText(tr("대본 표시를 저장했습니다.") + (tr(" 이전 표시 백업: {name}", name=backup.name) if backup
                                                             else tr(" 원본 파일은 그대로 유지됩니다.")))
            return True
        except (OSError, ScriptError) as exc:
            self._error(tr("표시를 저장하지 못했습니다: {error}", error=exc))
            return False

    def _change_notes(self, annotations: list[dict]) -> None:
        self.annotations = annotations
        self._persist()
        self._show_notes()
        self._refresh_cues()

    def _add_style(self, kind: str) -> None:
        try:
            selected = self._selection()
        except ScriptError as exc:
            self._error(exc)
            return
        color = QColorDialog.getColor(QColor("#fff59d" if kind == "highlight" else "#dc2626"), self,
                                      tr("형광펜 색") if kind == "highlight" else tr("글자색"))
        if color.isValid():
            self._change_notes([*self.annotations, {"id": uuid.uuid4().hex, "kind": kind, "color": color.name(), **selected}])

    def _add_cue(self) -> None:
        try:
            selected = self._selection(allow_page=True)
        except ScriptError as exc:
            self._error(exc)
            return
        CueDialog(self, self.document, selected).open()

    def add_cue(self, cue: dict) -> None:
        self._change_notes([*self.annotations, cue])

    def _remove_selection(self) -> None:
        try:
            selected = self._selection()
        except ScriptError as exc:
            self._error(exc)
            return

        def overlaps(item: dict) -> bool:
            if self.pdf is not None:
                a, b = selected["rect"], item["rect"]
                return item["page"] == selected["page"] and a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]
            return item["start"] < selected["end"] and selected["start"] < item["end"]

        self._change_notes([item for item in self.annotations if not overlaps(item)])

    def _text_clicked(self, position: int) -> None:
        cue = next((item for item in self.annotations if item["kind"] == "cue" and item.get("start", -1) <= position <= item.get("end", -1)), None)
        if cue is not None:
            self._select_cue(cue["id"])

    def _select_cue(self, key: str) -> None:
        self._selected_cue = key
        cue = next((item for item in self.annotations if item["id"] == key), None)
        if cue is not None:
            self.status_label.setText(tr("선택한 큐: {target} · {action} · 아래 GO로 실행",
                                         target=cue["target"] or tr("현재 음원"), action=tr(ACTIONS[cue["action"]])))

    def _show_cue(self, item: dict) -> None:
        self._select_cue(item["id"])
        if self.pdf is not None:
            self.pdf.show_page(item["page"])
            self.pdf.selection = list(item["rect"])
            self.pdf.canvas.update()
        else:
            self.text.select_range(item["start"], item["end"])

    def _execute_cue(self, item: dict) -> None:
        try:
            if item["action"] in {"volume", "seek"}:
                item = validate_annotation(item, self.document)
                self.on_cue(item["action"], item["target"], item["value"])
            else:
                self.on_cue(item["action"], item["target"])
            self.status_label.setText(tr("실행: {target} · {action}", target=item["target"] or tr("현재 음원"),
                                         action=tr(ACTIONS[item["action"]])))
        except Exception as exc:
            self._error(tr("큐를 실행할 수 없습니다: {error}", error=exc))

    def _delete_cue(self, key: str) -> None:
        self._change_notes([item for item in self.annotations if item["id"] != key])

    def _refresh_cues(self) -> None:
        self.cue_list.clear()
        cues = [item for item in self.annotations if item["kind"] == "cue"]
        cues.sort(key=lambda item: (item.get("page", 0), item.get("start", item.get("rect", [0, 0])[1])))
        if not cues:
            self.cue_list.rows.addWidget(label(tr("대본 범위를 선택한 뒤 ♪ 오디오 큐 추가"), muted=True, size=12, wrap=True))
        for item in cues:
            location = (tr("{number}쪽", number=item["page"] + 1) if "page" in item
                        else tr("{number}행", number=self.document.text.count("\n", 0, item["start"]) + 1))
            title = f"{location} · {item['target'] or tr('현재 음원')} · {tr(ACTIONS[item['action']])}"
            if item["action"] in {"volume", "seek"}:
                title += f" {item['value']:g}{'%' if item['action'] == 'volume' else tr('초')}"
            shown = QWidget()
            shown.setLayout(row((LineLabel(title, size=12), 1), Button(tr("위치"), lambda cue=item: self._show_cue(cue), compact=True),
                                Button("GO", lambda cue=item: self._execute_cue(cue), compact=True, accent=True, width=44),
                                Button("×", lambda key=item["id"]: self._delete_cue(key), compact=True, narrow=True, width=28), spacing=4))
            self.cue_list.rows.addWidget(shown)

    def close_document(self) -> None:
        self._drop_pdf()


class CueDialog(QDialog):
    """What the selected part of the script does when GO is pressed."""

    def __init__(self, viewer: ScriptViewerFrame, document: ScriptDocument, selected: dict) -> None:
        super().__init__(viewer)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.viewer, self.document, self.selected = viewer, document, selected
        self.setWindowTitle(tr("오디오 하이라이팅 추가"))
        self.setFixedWidth(400)
        self.target = Entry(height=34, size=13, hint=tr("예: 2, bgm2_song.mp3"))
        self.action = QComboBox()
        self.action.setFixedHeight(34)
        for key, name in ACTIONS.items():
            self.action.addItem(tr(name), key)
        self.value = Entry(height=34, size=13, hint=tr("예: 50 (%) 또는 12.5 (초)"))
        self.action.currentIndexChanged.connect(self._action_changed)
        self.message = label(tr("대상을 비우면 현재 음원에 적용합니다.\n큐는 추가 후 GO 버튼으로 실행합니다."), muted=True, wrap=True)
        arrange(QVBoxLayout(self), label(tr("BGM 번호 또는 목록의 파일명"), bold=True), self.target, self.action,
                label(tr("수치 입력 (볼륨 % / 재생 위치 초)"), muted=True), self.value, self.message,
                Button(tr("큐 추가"), self.add, accent=True), margins=(20, 16, 20, 16), spacing=9)
        self._action_changed()

    def _action_changed(self) -> None:
        self.value.setEnabled(self.action.currentData() in {"volume", "seek"})

    def add(self) -> None:
        if self.viewer.document is not self.document:
            self.close()  # Another script was opened meanwhile.
            return
        cue = {"id": uuid.uuid4().hex, "kind": "cue", "action": self.action.currentData(), "target": self.target.text().strip(),
               **self.selected}
        try:
            if cue["action"] in {"volume", "seek"}:
                cue["value"] = float(self.value.text())
            cue = validate_annotation(cue, self.document)
        except ValueError as exc:  # Also a ScriptError.
            self.message.setText(tr("큐 수치를 확인해 주세요: {error}", error=exc))
            self.value.setFocus()
            return
        self.viewer.add_cue(cue)
        self.close()
