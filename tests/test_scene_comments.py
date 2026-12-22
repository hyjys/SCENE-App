"""Running order from Word comments: script order, name matching and review."""

from pathlib import Path
import gc
import json
import tempfile
import unittest
from unittest.mock import Mock, patch
import unicodedata

import customtkinter as ctk
from docx import Document
from docx.oxml import OxmlElement
from docx.oxml.ns import qn

from i18n import set_language
from backend import AppError
from scene_audio import StageAudioFrame
from scene_comments import CueMatcher, find_mentions, read_comments
from scene_library import category_of
from ui_theme import prepare_ui

# Messages are asserted in Korean, whatever language Windows displays.
set_language("ko")

SHOW = Path("C:/show")
TRACKS = [SHOW / name for name in (
    "bgm1_오프닝.mp3", "bgm2_비 오는 날.mp3", "bgm2.5_긴장.mp3", "bgm10_엔딩.mp3", "bgm3.mp3",
    "sfx1_문.mp3", "sfx2_천둥.wav", "오프닝/bgm7_행진.mp3", "커튼콜/bgm7_인사.mp3", "효과음/bgm4_유리.mp3", "Stop Motion.mp3")]


def names(text, tracks=TRACKS):
    found = CueMatcher(SHOW, tracks, lambda path: category_of(path, None)).find(unicodedata.normalize("NFKC", text).casefold())
    return [sorted(path.name for path in item.tracks) for item in found]


def write_script(path, paragraphs):
    """Each paragraph is a list of (text, [comments]) runs; comments share the run's range."""
    document = Document()
    for runs in paragraphs:
        paragraph = document.add_paragraph()
        for text, comments in runs:
            run = paragraph.add_run(text)
            for comment in comments:
                document.add_comment(run, comment, author="연출")
    document.save(str(path))
    return path


class CueMatcherTests(unittest.TestCase):
    def test_numbers_names_and_file_names_in_common_spellings(self):
        cases = {
            "BGM 1": "bgm1_오프닝.mp3", "브금1 시작": "bgm1_오프닝.mp3", "1번 브금": "bgm1_오프닝.mp3", "bgm#10": "bgm10_엔딩.mp3",
            "배경 음악 2.5": "bgm2.5_긴장.mp3", "ＢＧＭ０１": "bgm1_오프닝.mp3", "BGM 3번 재생": "bgm3.mp3", "bgm3.mp3": "bgm3.mp3",
            "비오는날 깔아주세요": "bgm2_비 오는 날.mp3", "BGM2_비 오는 날.mp3": "bgm2_비 오는 날.mp3", "천둥이 칠 때": "sfx2_천둥.wav",
            "효과음 2": "sfx2_천둥.wav", "SFX 4": "bgm4_유리.mp3", "BGM 1 오프닝": "bgm1_오프닝.mp3", "오프닝 (BGM 1)": "bgm1_오프닝.mp3",
            "BGM 1번: 오프닝": "bgm1_오프닝.mp3", "문": "sfx1_문.mp3", "커튼콜/bgm7_인사": "bgm7_인사.mp3", "BGM 7 행진": "bgm7_행진.mp3",
            "BGM 99 엔딩": "bgm10_엔딩.mp3", "stop motion": "Stop Motion.mp3"}
        for text, expected in cases.items():
            with self.subTest(text=text):
                self.assertEqual(names(text), [[expected]])
        self.assertEqual(names(unicodedata.normalize("NFD", "천둥")), [["sfx2_천둥.wav"]])

    def test_similar_text_is_not_a_cue(self):
        for text in ("BGM 3초 뒤 등장", "문장을 천천히", "질문처럼", "2막 시작", "pause 1", "행동을 크게"):
            with self.subTest(text=text):
                self.assertEqual(names(text), [])

    def test_several_cues_and_uncertain_ones(self):
        self.assertEqual(names("BGM 1 끄고 SFX 2, 문"), [["bgm1_오프닝.mp3"], ["sfx2_천둥.wav"], ["sfx1_문.mp3"]])
        self.assertEqual(names("BGM 7"), [["bgm7_인사.mp3", "bgm7_행진.mp3"]])
        self.assertEqual(names("BGM 1 엔딩"), [["bgm10_엔딩.mp3", "bgm1_오프닝.mp3"]])  # Number and title disagree.
        self.assertEqual(names("BGM 1 천둥"), [["bgm1_오프닝.mp3"], ["sfx2_천둥.wav"]])
        self.assertEqual(names("SFX 55"), [[]])


class ReadCommentsTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name) / "대본.docx"
        self.matcher = CueMatcher(SHOW, TRACKS, lambda path: category_of(path, None))

    def mentions(self):
        found, unrelated = find_mentions(read_comments(self.path), self.matcher)
        return [([path.name for path in item.tracks], item.stops) for item in found], unrelated

    def test_script_position_decides_the_order_and_not_when_a_comment_was_written(self):
        document = Document()
        first, second = document.add_paragraph().add_run("막이 오른다."), document.add_paragraph().add_run("천둥이 친다.")
        table = document.add_table(rows=1, cols=1)
        cell = table.cell(0, 0).paragraphs[0].add_run("표 안의 대사")
        document.add_comment(cell, "BGM 10", author="음향")
        document.add_comment(second, "SFX 2", author="음향")
        document.add_comment(first, "BGM 1", author="음향")
        document.save(str(self.path))
        original = self.path.read_bytes()
        self.assertEqual([(comment.text, comment.quote) for comment in read_comments(self.path)],
                         [("BGM 1", "막이 오른다."), ("SFX 2", "천둥이 친다."), ("BGM 10", "표 안의 대사")])
        self.assertEqual(self.path.read_bytes(), original)

    def test_repeats_stay_but_replies_stops_and_acting_notes_do_not_add_cues(self):
        write_script(self.path, [
            [("막이 오른다.", ["BGM 1 재생", "BGM 1 맞나요?", "네"])],
            [("비가 온다. ", ["조금 더 크게 연기"]), ("쾅!", ["SFX 2"])],
            [("비가 그친다.", ["BGM 1 페이드아웃"]), ("다시 쾅!", ["SFX 2", "문 효과음"])],
            [("퇴장.", ["BGM 1 끄고 BGM 10"]), ("인사.", ["음악 뭐로 하죠"])]])
        found, unrelated = self.mentions()
        self.assertEqual(found, [
            (["bgm1_오프닝.mp3"], False), (["sfx2_천둥.wav"], False), (["bgm1_오프닝.mp3"], True), (["sfx2_천둥.wav"], False),
            (["sfx1_문.mp3"], False), (["bgm1_오프닝.mp3"], True), (["bgm10_엔딩.mp3"], False), ([], False)])
        self.assertEqual(unrelated, 2)

    def test_a_point_comment_without_a_range_shows_its_paragraph(self):
        write_script(self.path, [[("앞 문장.", ["BGM 1"])], [("뒤 문장.", ["BGM 10"])]])
        document = Document(str(self.path))
        for tag in ("w:commentRangeStart", "w:commentRangeEnd"):
            for node in list(document.element.body.iter(qn(tag))):
                node.getparent().remove(node)
        document.save(str(self.path))
        self.assertEqual([(c.text, c.quote) for c in read_comments(self.path)], [("BGM 1", "앞 문장."), ("BGM 10", "뒤 문장.")])

    def test_duplicated_text_box_content_counts_once(self):
        write_script(self.path, [[("글상자", ["SFX 2"])]])
        document = Document(str(self.path))
        paragraph = document.element.body.find(qn("w:p"))
        wrapper = OxmlElement("w:p")
        wrapper.extend([child.__copy__() for child in paragraph])
        paragraph.addnext(wrapper)
        document.save(str(self.path))
        self.assertEqual(self.mentions()[0], [(["sfx2_천둥.wav"], False)])

    def test_other_files_and_scripts_without_comments(self):
        with self.assertRaisesRegex(AppError, "Word"):
            read_comments(self.path.with_suffix(".pdf"))
        self.path.write_bytes(b"not a document")
        with self.assertRaisesRegex(AppError, "DOCX"):
            read_comments(self.path)
        write_script(self.path, [[("대사뿐", [])]])
        self.assertEqual(read_comments(self.path), [])


class CommentOrderDialogTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.folder = Path(temporary.name).resolve()
        for name in ("bgm1_오프닝.wav", "bgm2_엔딩.wav", "sfx1_문.wav", "A/bgm7_x.wav", "B/bgm7_y.wav"):
            (self.folder / name).parent.mkdir(exist_ok=True)
            (self.folder / name).touch()
        self.script = write_script(self.folder / "대본.docx", [
            [("시작", ["BGM 1"]), ("문", ["SFX 1"])], [("행진", ["BGM 7"])], [("다시", ["오프닝"]), ("멈춤", ["BGM 1 정지"])]])
        prepare_ui()
        self.root = ctk.CTk()
        self.root.withdraw()
        self.errors = []
        self.root.report_callback_exception = lambda *error: self.errors.append(error)
        preparation = patch("scene_audio.AudioPreparation", return_value=Mock())
        preparation.start()
        self.addCleanup(preparation.stop)
        self.frame = StageAudioFrame(self.root, {}, on_error=Mock())
        self.frame._drain_preparation = Mock()
        self.addCleanup(self._cleanup)
        self.frame.load_folder(self.folder)
        self.frame.show_order(True)
        self.frame.script_path = lambda: self.script

    def _cleanup(self):
        self.frame.destroy()
        for timer in self.root.tk.call("after", "info"):
            self.root.tk.call("after", "cancel", timer)
        self.root.destroy()
        del self.frame, self.root
        gc.collect()
        self.assertEqual(self.errors, [])

    def saved(self):
        return json.loads((self.folder / ".scene-order.json").read_text(encoding="utf-8"))["cues"]

    def test_certain_cues_are_ticked_and_uncertain_ones_wait_for_a_choice(self):
        order = self.frame.order
        order.open_comments()
        dialog = order.dialog
        self.assertEqual([bool(tick.get()) for tick, _paths, _chosen in dialog.rows], [True, True, False, True, False])
        self.assertIn("1건은 음원을 정할 수 없어", dialog.summary_var.get())
        tick, paths, chosen = dialog.rows[2]
        self.assertEqual(list(paths), ["A/bgm7_x.wav", "B/bgm7_y.wav"])
        tick.toggle()  # Nothing to tick before a cue is chosen.
        self.assertEqual(len(dialog._picked()), 3)
        menu = next(w for w in tick.master.winfo_children() if isinstance(w, ctk.CTkOptionMenu))
        menu._dropdown_callback("B/bgm7_y.wav")
        dialog.apply_button.invoke()
        self.assertEqual(self.saved(), ["bgm1_오프닝.wav", "sfx1_문.wav", "B/bgm7_y.wav", "bgm1_오프닝.wav"])
        self.assertEqual([entry.path.name for entry in order.entries], ["bgm1_오프닝.wav", "sfx1_문.wav", "bgm7_y.wav", "bgm1_오프닝.wav"])
        self.assertFalse(dialog.winfo_exists())

    def test_an_arranged_order_is_only_replaced_after_confirmation(self):
        order = self.frame.order
        order.move(order.entries[1], 0)
        before = self.saved()
        order.open_comments()
        with patch("scene_order.messagebox.askyesno", return_value=False) as ask:
            order.dialog.apply_button.invoke()
        ask.assert_called_once()
        self.assertEqual(self.saved(), before)
        self.assertTrue(order.dialog.winfo_exists())
        with patch("scene_order.messagebox.askyesno", return_value=True):
            order.dialog.apply_button.invoke()
        self.assertEqual(self.saved(), ["bgm1_오프닝.wav", "sfx1_문.wav", "bgm1_오프닝.wav"])

    def test_an_unreadable_script_leaves_no_window_and_no_change(self):
        self.script = self.folder / "망가짐.docx"
        self.script.write_bytes(b"broken")
        self.frame.order.open_comments()
        self.assertIn("DOCX", self.frame.on_error.call_args.args[0])
        self.assertFalse([w for w in self.frame.order.winfo_children() if isinstance(w, ctk.CTkToplevel)])
        self.assertFalse((self.folder / ".scene-order.json").exists())


if __name__ == "__main__":
    unittest.main()
