"""Document text fidelity, safe annotation persistence and explicit cue execution."""

import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from support import LEFT, QtCase
from PySide6.QtCore import QPoint
from PySide6.QtGui import QColor
from PySide6.QtTest import QTest

from i18n import set_language
from ui_theme import Button
from scene_script import (CueDialog, ScriptDocument, ScriptError, ScriptViewerFrame, annotation_path,
                          load_annotations, read_script, save_annotations, validate_annotation)

# Messages are asserted in Korean, whatever language the system displays.
set_language("ko")


class ScriptDocumentTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.folder = Path(self.temporary.name)

    def test_txt_decodes_utf8_bom_utf16_and_korean_windows_without_changing_source(self):
        for encoding in ("utf-8-sig", "utf-16", "cp949"):
            with self.subTest(encoding=encoding):
                path = self.folder / f"대본-{encoding}.txt"
                data = "음악 시작\r\n배우: 안녕하세요!".encode(encoding)
                path.write_bytes(data)
                document = read_script(path)
                self.assertEqual(document.text, "음악 시작\n배우: 안녕하세요!")
                self.assertEqual(document.digest, hashlib.sha256(data).hexdigest())
                self.assertEqual(path.read_bytes(), data)

    def test_docx_preserves_paragraph_table_order_run_color_and_highlight(self):
        try:
            from docx import Document
            from docx.enum.text import WD_COLOR_INDEX
            from docx.shared import RGBColor
        except ImportError:
            self.skipTest("python-docx is not installed")
        path = self.folder / "공연.docx"
        source = Document()
        run = source.add_paragraph().add_run("첫 장면")
        run.bold = True
        run.font.color.rgb = RGBColor.from_string("1234AB")
        run.font.highlight_color = WD_COLOR_INDEX.YELLOW
        source.add_table(rows=1, cols=1).cell(0, 0).text = "탁자 안 대사"
        source.add_paragraph("마지막 대사")
        source.save(path)
        before = path.read_bytes()
        document = read_script(path)
        self.assertLess(document.text.index("첫 장면"), document.text.index("탁자 안 대사"))
        self.assertLess(document.text.index("탁자 안 대사"), document.text.index("마지막 대사"))
        style = document.styles[0]
        self.assertEqual(style["foreground"], "#1234AB")
        self.assertEqual(style["background"], "#fff59d")
        self.assertTrue(style["bold"])
        self.assertEqual(document.text[style["start"]:style["end"]], "첫 장면")
        self.assertEqual(path.read_bytes(), before)

    def test_annotation_round_trip_and_cue_does_not_modify_original(self):
        path = self.folder / "대본.txt"
        path.write_text("시작\n대사와 음악\n끝", encoding="utf-8")
        before = path.read_bytes()
        document = read_script(path)
        items = [{"id": "cue1", "kind": "cue", "start": 3, "end": 8,
                  "target": "2.5", "action": "fade_in"},
                 {"id": "hl1", "kind": "highlight", "start": 0, "end": 2, "color": "#fff59d"}]
        save_annotations(document, items)
        self.assertEqual(load_annotations(document), items)
        self.assertEqual(path.read_bytes(), before)
        self.assertEqual(list(self.folder.glob(".scene-notes-*")), [])

    def test_edited_original_refuses_old_offsets_and_leaves_sidecar_intact(self):
        path = self.folder / "대본.txt"
        path.write_text("원본", encoding="utf-8")
        document = read_script(path)
        save_annotations(document, [{"id": "a", "kind": "color", "start": 0, "end": 2, "color": "#123456"}])
        before = annotation_path(document).read_bytes()
        path.write_text("추가된 대사와 원본", encoding="utf-8")
        with self.assertRaisesRegex(ScriptError, "원본이 변경"):
            load_annotations(read_script(path))
        self.assertEqual(annotation_path(document).read_bytes(), before)

    def test_invalid_persisted_cue_cannot_reach_callback(self):
        document = ScriptDocument(self.folder / "a.txt", "digest", "대사")
        base = {"id": "safe", "kind": "cue", "start": 0, "end": 1, "action": "play", "target": "1"}
        for invalid in ({"action": "exec"}, {"start": -1}, {"end": 999}, {"id": "evil;tag"}, {"target": []}):
            with self.subTest(invalid=invalid), self.assertRaises(ScriptError):
                validate_annotation({**base, **invalid}, document)
        cue = {**base, "target": "  3  "}
        self.assertEqual(validate_annotation(cue, document)["target"], "3")

    def test_pdf_rectangles_validate_normalized_page_coordinates(self):
        document = ScriptDocument(self.folder / "a.pdf", "digest")
        item = {"id": "pdf1", "kind": "highlight", "page": 2,
                "rect": [.1, .2, .8, .3], "color": "#abcdef"}
        self.assertEqual(validate_annotation(item, document), item)
        for invalid in ({"page": -1}, {"rect": [0, 0, float("nan"), 1]}, {"rect": [0, 0, 2, 1]}, {"rect": [.5, .5, .1, .9]}):
            with self.subTest(invalid=invalid), self.assertRaises(ScriptError):
                validate_annotation({**item, **invalid}, document)

    def test_volume_and_seek_cues_reject_nan_negative_and_out_of_range_values(self):
        document = ScriptDocument(self.folder / "a.txt", "digest", "대사")
        base = {"id": "value", "kind": "cue", "start": 0, "end": 1, "action": "volume", "target": "1", "value": 50}
        self.assertEqual(validate_annotation(base, document)["value"], 50)
        for value in (float("nan"), float("inf"), -1, 101, True, "50", None):
            with self.subTest(volume=value), self.assertRaises(ScriptError):
                validate_annotation({**base, "value": value}, document)
        for value in (float("nan"), float("inf"), -1, False, "20", None):
            with self.subTest(seek=value), self.assertRaises(ScriptError):
                validate_annotation({**base, "action": "seek", "value": value}, document)
        self.assertEqual(validate_annotation({**base, "action": "seek", "value": 123.5}, document)["value"], 123.5)

    def test_numeric_cue_passes_value_to_audio_callback(self):
        frame = Mock()
        frame.document = ScriptDocument(self.folder / "a.txt", "digest", "大本")
        cue = {"id": "v", "kind": "cue", "start": 0, "end": 1, "action": "volume", "target": "2", "value": 51}
        ScriptViewerFrame._execute_cue(frame, cue)
        frame.on_cue.assert_called_once_with("volume", "2", 51)

    def test_atomic_save_failure_preserves_previous_annotations(self):
        path = self.folder / "대본.txt"
        path.write_text("음향", encoding="utf-8")
        document = read_script(path)
        items = [{"id": "cue", "kind": "cue", "start": 0, "end": 2, "target": "1", "action": "stop"}]
        save_annotations(document, items)
        original = annotation_path(document).read_bytes()
        with patch("scene_settings.Path.replace", side_effect=OSError("disk failure")):
            with self.assertRaises(OSError):
                save_annotations(document, [])
        self.assertEqual(annotation_path(document).read_bytes(), original)
        self.assertEqual(list(self.folder.glob(".scene-notes-*")), [])

    def test_selection_only_marks_and_go_explicitly_calls_audio(self):
        frame = Mock()
        frame.annotations = [{"id": "a", "kind": "cue", "target": "13.5", "action": "fade_out"}]
        ScriptViewerFrame._select_cue(frame, "a")
        frame.on_cue.assert_not_called()
        self.assertEqual(frame._selected_cue, "a")
        ScriptViewerFrame._execute_cue(frame, frame.annotations[0])
        frame.on_cue.assert_called_once_with("fade_out", "13.5")


class ScriptViewerGuiTests(QtCase):
    def setUp(self):
        super().setUp()
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.folder = Path(self.temporary.name)
        self.errors = []
        self.callback = Mock()
        self.viewer = ScriptViewerFrame(self.callback, self.errors.append)
        self.viewer.resize(520, 640)
        self.viewer.show()
        self.addCleanup(self.viewer.deleteLater)
        self.addCleanup(self.viewer.close_document)

    def test_text_highlight_cue_and_reopen_persist_without_playback(self):
        path = self.folder / "대본.txt"
        path.write_text("첫 대사\n음악 시작\n마지막 대사", encoding="utf-8")
        self.viewer.open_file(path)
        self.viewer.text.select_range(5, 10)
        self.assertEqual(self.viewer.text.selected_range(), (5, 10))
        with patch("scene_script.QColorDialog.getColor", return_value=QColor("#ffff00")):
            self.viewer._add_style("highlight")
        self.assertEqual({key: self.viewer.annotations[0][key] for key in ("start", "end", "color")}, {"start": 5, "end": 10, "color": "#ffff00"})
        cue = {"id": "cue", "kind": "cue", "start": 5, "end": 10, "target": "3", "action": "play"}
        self.viewer.add_cue(cue)
        self.viewer._show_cue(cue)
        self.callback.assert_not_called()
        self.viewer.open_file(path)
        self.assertEqual(len(self.viewer.annotations), 2)
        self.callback.assert_not_called()
        self.viewer._execute_cue(cue)
        self.callback.assert_called_once_with("play", "3")
        self.assertEqual(self.errors, [])

    def test_positions_count_characters_even_after_an_emoji(self):
        """Files written by earlier versions store character positions; Qt counts UTF-16 units."""
        path = self.folder / "이모지.txt"
        path.write_text("😀 웃음 😀 음악 시작", encoding="utf-8")
        self.viewer.open_file(path)
        self.viewer.text.select_range(7, 9)
        self.assertEqual(self.viewer.text.textCursor().selectedText(), "음악")
        self.assertEqual(self.viewer.text.selected_range(), (7, 9))
        self.viewer.text.selectAll()
        self.assertEqual(self.viewer.text.selected_range(), (0, len(self.viewer.document.text)))

    def test_clicking_a_marked_line_selects_its_cue_and_only_go_plays(self):
        path = self.folder / "대본.txt"
        path.write_text("음악 시작 부분", encoding="utf-8")
        self.viewer.open_file(path)
        self.viewer.add_cue({"id": "cue", "kind": "cue", "start": 0, "end": 5, "target": "3", "action": "stop"})
        QTest.mouseClick(self.viewer.text.viewport(), LEFT, pos=QPoint(20, 15))
        self.assertEqual(self.viewer._selected_cue, "cue")
        self.callback.assert_not_called()
        self.settle()
        go = next(child for child in self.viewer.cue_list.findChildren(Button) if child.text() == "GO")
        go.click()
        self.callback.assert_called_once_with("stop", "3")

    def test_cue_window_checks_its_value_before_adding(self):
        path = self.folder / "대본.txt"
        path.write_text("음악 시작", encoding="utf-8")
        self.viewer.open_file(path)
        self.viewer._add_cue()
        self.assertIn("선택해 주세요", self.errors.pop())
        dialog = CueDialog(self.viewer, self.viewer.document, {"start": 0, "end": 2})
        self.assertFalse(dialog.value.isEnabled())
        dialog.action.setCurrentIndex(dialog.action.findData("volume"))
        dialog.target.setText(" 2 ")
        for wrong in ("", "101", "크게"):
            dialog.value.setText(wrong)
            dialog.add()
            self.assertIn("수치를 확인", dialog.message.text())
        dialog.value.setText("35")
        dialog.add()
        cue = self.viewer.annotations[0]
        self.assertEqual((cue["action"], cue["target"], cue["value"], cue["start"], cue["end"]), ("volume", "2", 35, 0, 2))
        self.assertEqual(load_annotations(self.viewer.document), self.viewer.annotations)

    def test_a_changed_script_keeps_its_old_marks_as_a_backup(self):
        path = self.folder / "대본.txt"
        path.write_text("원본 대사", encoding="utf-8")
        self.viewer.open_file(path)
        self.viewer.add_cue({"id": "cue", "kind": "cue", "start": 0, "end": 2, "target": "1", "action": "play"})
        old = annotation_path(self.viewer.document).read_bytes()
        path.write_text("바뀐 원본 대사", encoding="utf-8")
        self.viewer.open_file(path)
        self.assertEqual(self.viewer.annotations, [])
        self.assertIn("변경", self.viewer.status_label.text())
        self.viewer.add_cue({"id": "new", "kind": "cue", "start": 0, "end": 2, "target": "1", "action": "play"})
        backups = list(self.folder.glob("*.scene.json.backup-*"))
        self.assertEqual([backup.read_bytes() for backup in backups], [old])

    def test_docx_colours_are_shown(self):
        from docx import Document
        from docx.shared import RGBColor
        path = self.folder / "공연.docx"
        source = Document()
        run = source.add_paragraph("보통 ").add_run("강조")
        run.bold = True
        run.font.color.rgb = RGBColor.from_string("1234AB")
        source.save(path)
        self.viewer.open_file(path)
        self.viewer.text.select_range(3, 5)
        shown = self.viewer.text.textCursor().charFormat()
        self.assertEqual((shown.foreground().color().name(), shown.fontWeight()), ("#1234ab", 700))

    def test_pdf_renders_real_page_styles_and_closes_without_touching_source(self):
        import pymupdf as fitz
        path = self.folder / "대본.pdf"
        with fitz.open() as source:
            page = source.new_page(width=300, height=400)
            page.draw_rect(fitz.Rect(30, 100, 270, 110), color=(0, 0, 0), fill=(0, 0, 0))
            source.new_page(width=400, height=300).insert_text((30, 40), "Scene 2.")
            source.save(path)
        original = path.read_bytes()
        self.viewer.open_file(path)
        self.settle()
        pdf = self.viewer.pdf
        self.viewer.annotations = [
            {"id": "hl", "kind": "highlight", "page": 0, "rect": [.05, .05, .95, .2], "color": "#ffff00"},
            {"id": "color", "kind": "color", "page": 0, "rect": [.05, .22, .95, .3], "color": "#ff0000"},
            {"id": "cue", "kind": "cue", "page": 0, "rect": [.05, .5, .95, .6], "target": "1", "action": "fade_in"},
        ]
        self.viewer._show_notes()
        picture = pdf.canvas.picture
        self.assertAlmostEqual(pdf.canvas.width() / pdf.canvas.height(), .75, places=2)
        pixel = lambda x, y: picture.pixelColor(round(picture.width() * x), round(picture.height() * y)).getRgb()[:3]
        self.assertEqual(pixel(.5, .1), (255, 255, 153))      # Marked paper.
        self.assertEqual(pixel(.5, 105 / 400), (255, 0, 0))   # Black ink in the note's colour.
        self.assertEqual(pixel(.5, .23), (255, 255, 255))     # Paper beside it stays white.
        QTest.mouseClick(pdf.canvas, LEFT, pos=QPoint(pdf.canvas.width() // 2, round(pdf.canvas.height() * .55)))
        self.assertEqual(self.viewer._selected_cue, "cue")
        self.assertIsNone(pdf.selection)
        w, h = pdf.canvas.width(), pdf.canvas.height()
        self.drag(pdf.canvas, (w * .2, h * .7), (w * .6, h * .8))
        for value, expected in zip(self.viewer._selection()["rect"], (.2, .7, .6, .8)):
            self.assertAlmostEqual(value, expected, delta=.01)
        pdf.show_page(1)
        self.assertAlmostEqual(pdf.canvas.width() / pdf.canvas.height(), 4 / 3, places=2)
        self.callback.assert_not_called()
        self.assertEqual(path.read_bytes(), original)
        self.viewer.close_document()
        self.viewer.close_document()
        self.assertEqual(self.errors, [])


if __name__ == "__main__":
    unittest.main()
