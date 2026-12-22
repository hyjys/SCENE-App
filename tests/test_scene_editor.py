"""Edit mode on a real Tk window with the bundled FFmpeg and a silent stand-in player."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import time
import unittest
from unittest.mock import patch

import customtkinter as ctk

from i18n import set_language
from backend import AppError
import scene_editor as editor
import scene_library as library
from ui_theme import prepare_ui

set_language("ko")
FFMPEG = Path(__file__).resolve().parents[1] / "ffmpeg.exe"


class FakePlayer:
    def __init__(self):
        self.path, self.commands, self.state = None, [], "stopped"

    def open(self, path):
        assert Path(path).is_file()
        self.path = path

    def seek(self, seconds):
        self.commands.append(("seek", seconds))

    def play(self, until=None):
        self.commands.append(("play", until))
        self.state = "playing"

    def position(self):
        return self.commands[0][1] + .1

    def mode(self):
        return self.state

    def close(self):
        self.path = None


class PositionTests(unittest.TestCase):
    def test_times_are_read_and_shown(self):
        for text, seconds in (("83.5", 83.5), ("1:23.5", 83.5), (" 1:02:03 ", 3723), (".5", .5)):
            self.assertEqual(editor.parse_position(text), seconds)
        for text in ("", "a", "1:", "-1", "1:2:3:4"):
            with self.subTest(text=text), self.assertRaises(AppError):
                editor.parse_position(text)
        self.assertEqual(editor.format_position(59.9996), "1:00.000")
        self.assertEqual(editor.format_position(83.5), "1:23.500")


@unittest.skipUnless(FFMPEG.is_file(), "Bundled FFmpeg required")
class EditWorkspaceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.source = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.source.cleanup)
        for name, gain in (("bgm1_오프닝.wav", 0), ("bgm2_왈츠.wav", -12), ("효과음/sfx1_종.wav", -6), ("입장.wav", -9)):
            path = Path(cls.source.name) / name
            path.parent.mkdir(exist_ok=True)
            subprocess.run([str(FFMPEG), "-loglevel", "error", "-f", "lavfi", "-i", "sine=frequency=330:duration=4:sample_rate=8000",
                            "-af", f"volume={gain}dB", str(path)], check=True,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.folder = Path(self.temporary.name).resolve() / "공연"
        shutil.copytree(self.source.name, self.folder)
        prepare_ui()
        self.errors, self.callback_errors = [], []
        self.root = ctk.CTk()
        self.root.report_callback_exception = lambda *error: self.callback_errors.append(error)
        self.root.geometry("1000x620")
        self.root.withdraw()  # Only tests of the mouse, keyboard and layout need a visible window.
        self.addCleanup(self.close)
        with patch.object(editor, "MciPlayer", FakePlayer):
            self.workspace = editor.EditWorkspace(self.root, on_error=self.errors.append, show_dialogs=False)
        self.workspace.pack(fill="both", expand=True)
        self.cut, self.level = self.workspace.cut, self.workspace.level
        self.workspace.activate(self.folder)
        self.root.update()

    def close(self):
        self.workspace.destroy()
        for timer in self.root.tk.call("after", "info"):
            self.root.tk.call("after", "cancel", timer)
        self.root.destroy()
        self.assertEqual(self.callback_errors, [])

    def wait(self, condition=None):
        condition = condition or (lambda: not self.workspace.working)
        deadline = time.monotonic() + 15
        while not condition() and time.monotonic() < deadline:
            self.root.update()
            time.sleep(.005)
        self.assertTrue(condition(), self.workspace.status_var.get())
        self.root.update()

    def show(self):
        self.root.deiconify()
        self.root.update()
        self.root.focus_force()

    def open(self, name="bgm1_오프닝.wav"):
        self.cut.open(self.folder / name)
        self.wait(lambda: self.cut.recording is not None)
        return self.cut

    def seconds(self, path):
        text = subprocess.run([str(FFMPEG), "-hide_banner", "-i", str(path)], capture_output=True, text=True, encoding="utf-8",
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stderr
        self.assertIn("Audio: mp3", text)
        hours, minutes, seconds = text.split("Duration: ")[1].split(",")[0].split(":")
        return int(hours) * 3600 + int(minutes) * 60 + float(seconds)

    def test_cut_is_saved_as_mp3_and_original_is_kept(self):
        cut = self.open()
        original = (self.folder / "bgm1_오프닝.wav").read_bytes()
        cut.view.set_selection(8000, 16000)
        cut.delete()
        self.assertTrue(self.workspace.has_unsaved)
        self.assertEqual((self.folder / "bgm1_오프닝.wav").read_bytes(), original)
        cut.save()
        self.assertTrue(self.workspace.busy)
        self.wait()
        self.assertEqual(self.errors, [])
        saved = self.folder / "bgm1_오프닝.mp3"
        self.assertAlmostEqual(self.seconds(saved), 3, delta=.1)
        self.assertFalse((self.folder / "bgm1_오프닝.wav").exists())
        backups = list((self.folder / library.BACKUP_FOLDER).iterdir())
        self.assertEqual([p.read_bytes() for p in backups], [original])
        self.assertFalse(self.workspace.has_unsaved)
        self.assertEqual(cut.recording.path, saved)
        self.assertIn(saved, self.workspace.tracks)
        # Going back and saving again still encodes from the decoded original.
        cut.undo()
        self.assertTrue(self.workspace.has_unsaved)
        cut.save()
        self.wait()
        self.assertAlmostEqual(self.seconds(saved), 4, delta=.1)

    def test_undo_redo_and_shortcuts(self):
        self.show()
        cut = self.open()
        cut.view.canvas.focus_force()
        self.root.update()
        cut.view.set_selection(8000, 16000)
        send = lambda keys: (cut.view.canvas.event_generate(keys), self.root.update())
        send("<Delete>")
        shorter = cut.view.frames
        self.assertAlmostEqual(shorter, 24000, delta=64)
        send("<Control-z>")
        self.assertEqual((cut.view.frames, cut.view.selection), (32000, (8000, 16000)))
        send("<Control-y>")
        self.assertEqual(cut.view.frames, shorter)
        send("<Control-a>")
        self.assertEqual(cut.view.selection, (0, shorter))
        send("<Delete>")  # Everything: refused.
        self.assertEqual(cut.view.frames, shorter)
        # A new edit discards what could have been redone.
        cut.undo()
        cut.fade(0, 1)
        self.assertEqual(cut.redo_button.cget("state"), "disabled")

    def test_typing_in_a_time_field_does_not_trigger_shortcuts(self):
        cut = self.open()
        cut.view.set_selection(8000, 16000)
        entry = cut._entries[0]._entry
        self.show()
        entry.focus_force()
        self.root.update()
        entry.event_generate("<Delete>")
        entry.event_generate("<space>")
        self.root.update()
        self.assertEqual(cut.view.frames, 32000)
        self.assertFalse(cut.playing)
        cut.start_var.set("0:00.5")
        cut.end_var.set("3")
        cut._typed_selection()
        self.assertEqual(cut.view.selection, (4000, 24000))
        cut.start_var.set("엉뚱")
        cut._typed_selection()
        self.assertEqual((cut.view.selection, cut.start_var.get()), ((4000, 24000), "0:00.500"))

    def test_playback_covers_the_selection_of_the_edited_sound(self):
        cut = self.open()
        cut.view.set_selection(8000, 16000)
        cut.play()
        self.assertEqual(cut._player.commands, [("seek", 1.0), ("play", 2.0)])
        self.wait(lambda: cut.view.playhead == 8800)
        self.assertEqual(cut.play_button.cget("text"), "■ 정지")
        cut.silence()  # Editing stops the sound that no longer matches.
        self.assertFalse(cut.playing)
        cut._player.commands.clear()
        cut.view.set_selection(0, 0)
        cut.play()
        self.wait(lambda: cut.playing)
        self.assertNotEqual(cut._player.path, cut.recording.pcm.path)
        self.assertEqual(cut._player.commands, [("seek", 0.0), ("play", None)])
        cut._player.state = "stopped"
        self.wait(lambda: not cut.playing)
        self.assertIsNone(cut.view.playhead)

    def test_mouse_selects_adjusts_and_zooms(self):
        self.show()
        cut = self.open()
        view, canvas = cut.view, cut.view.canvas
        width = canvas.winfo_width()
        frame = lambda x: round(x * view.frames_per_pixel)
        canvas.event_generate("<ButtonPress-1>", x=100, y=60)
        canvas.event_generate("<B1-Motion>", x=200, y=60)
        canvas.event_generate("<ButtonRelease-1>", x=200, y=60)
        self.assertEqual(view.selection, (frame(100), frame(200)))
        canvas.event_generate("<ButtonPress-1>", x=201, y=60)  # Grab the edge.
        canvas.event_generate("<B1-Motion>", x=300, y=60)
        canvas.event_generate("<ButtonRelease-1>", x=300, y=60)
        self.assertEqual(view.selection, (frame(100), frame(300)))
        under_pointer = view._frame(150)
        canvas.event_generate("<MouseWheel>", x=150, y=60, delta=240, state=0x4)
        self.root.update()
        self.assertLess(view.frames_per_pixel, 32000 / width)
        self.assertAlmostEqual(view._frame(150), under_pointer, delta=view.frames_per_pixel + 1)
        view.zoom(1e9)
        self.assertEqual(view.frames_per_pixel, view.CLOSEST)
        view.fit()
        self.root.update()
        self.assertEqual(view.start, 0)

    def test_changed_original_is_not_replaced_but_can_be_exported(self):
        cut = self.open()
        cut.view.set_selection(0, 8000)
        cut.trim()
        source = self.folder / "bgm1_오프닝.wav"
        shutil.copy(self.folder / "bgm2_왈츠.wav", source)
        os.utime(source, (1, 1))
        changed = source.read_bytes()
        cut.save()
        self.wait()
        self.assertIn("바뀌었습니다", self.errors.pop())
        self.assertEqual(source.read_bytes(), changed)
        self.assertFalse((self.folder / library.BACKUP_FOLDER).exists())
        with patch.object(editor.filedialog, "asksaveasfilename", return_value=str(self.folder / "bgm5_짧게")):
            cut.export()
        self.wait()
        self.assertAlmostEqual(self.seconds(self.folder / "bgm5_짧게.mp3"), 1, delta=.1)
        self.assertFalse(self.workspace.has_unsaved)

    def test_unsaved_cut_asks_before_opening_another_cue(self):
        cut = self.open()
        cut.view.set_selection(0, 8000)
        cut.delete()
        with patch.object(self.workspace, "confirm", return_value=False) as confirm:
            cut.open(self.folder / "bgm2_왈츠.wav")
        confirm.assert_called_once()
        self.assertEqual(cut.recording.path.name, "bgm1_오프닝.wav")
        self.workspace.suspend()
        self.assertTrue(self.workspace.has_unsaved)  # Another mode does not lose it.
        self.workspace.activate(self.folder)
        self.assertTrue(self.workspace.has_unsaved)
        self.open("bgm2_왈츠.wav")
        self.assertFalse(self.workspace.has_unsaved)

    def test_damaged_file_reports_and_the_next_one_opens(self):
        broken = self.folder / "bgm9_손상.mp3"
        broken.write_bytes(b"not audio")
        self.workspace.reload()
        self.cut.open(broken)
        self.wait()
        self.assertTrue(self.errors.pop())
        self.assertIsNone(self.cut.recording)
        self.open()

    def test_choosing_another_cue_while_one_is_decoded_opens_the_last(self):
        self.cut.open(self.folder / "bgm1_오프닝.wav")
        self.cut.open(self.folder / "bgm2_왈츠.wav")
        self.wait(lambda: self.cut.recording is not None)
        self.assertEqual(self.cut.recording.path.name, "bgm2_왈츠.wav")
        self.assertEqual(self.errors, [])

    def test_tag_changes_the_table_and_the_group(self):
        path = self.folder / "입장.wav"
        self.assertIsNone(self.workspace.categories[path])
        self.workspace.tag([path], "sfx")
        self.assertEqual(json.loads((self.folder / library.CUE_SETTINGS_FILE).read_text(encoding="utf-8")),
                         {"입장.wav": {"category": "sfx"}})
        self.assertEqual([row.category for row in self.cut.table.rows if row.path == path], ["sfx"])
        self.assertEqual({track.path.name for track in self.level.group("sfx")}, {"입장.wav", "sfx1_종.wav"})

    def test_matching_bgm_changes_only_bgm_and_can_be_undone(self):
        self.workspace._show_tool("음파 크기 맞추기")
        self.wait()
        self.assertEqual(len(self.level.group("bgm")), 2)
        others = [self.folder / "입장.wav", self.folder / "효과음" / "sfx1_종.wav"]
        before = [path.read_bytes() for path in others]
        self.level.match("bgm")
        self.assertTrue(self.workspace.busy)
        self.wait()
        self.assertEqual(self.errors, [])
        levels = [track.loudness.level for track in self.level.group("bgm")]
        self.assertLess(max(levels) - min(levels), 1.1)
        self.assertTrue(all(track.path.suffix == ".mp3" for track in self.level.group("bgm")))
        self.assertEqual([path.read_bytes() for path in others], before)
        self.assertEqual({self.level.status(track.path)[0] for track in self.level.group("bgm")}, {"✓ 맞음"})
        self.level.undo()
        self.wait()
        self.assertEqual({track.path.name for track in self.level.group("bgm")}, {"bgm1_오프닝.wav", "bgm2_왈츠.wav"})
        self.assertEqual(self.level.undo_button.cget("state"), "disabled")

    def test_matching_waits_for_an_unsaved_cut_of_the_same_file(self):
        cut = self.open()
        cut.view.set_selection(0, 8000)
        cut.delete()
        self.workspace._show_tool("음파 크기 맞추기")
        self.wait()
        self.level.match("bgm")
        self.assertIn("bgm1_오프닝.wav", self.errors.pop())
        self.assertFalse(self.workspace.working)

    def test_invalid_target_disables_matching_and_auto_restores_it(self):
        self.workspace._show_tool("음파 크기 맞추기")
        self.wait()
        group = self.level.groups["bgm"]
        suggested = group.target()
        self.assertEqual(group.match_button.cget("state"), "normal")
        group.target_var.set("시끄럽게")
        group._typed()
        self.assertEqual(group.match_button.cget("state"), "disabled")
        group.suggest()
        self.assertEqual(group.target(), suggested)
        self.assertEqual(group.match_button.cget("state"), "normal")

    def test_leaving_stops_measuring_and_sound(self):
        self.workspace._show_tool("음파 크기 맞추기")
        self.assertTrue(self.workspace.working)
        self.assertFalse(self.workspace.busy)
        self.workspace.suspend()
        self.assertFalse(self.workspace.working)
        self.workspace.activate(self.folder)
        self.wait()
        self.assertTrue(all(track.loudness for track in self.level.tracks.values()))

    def test_every_control_is_visible_in_the_smallest_window(self):
        for language in ("ko", "en"):
            set_language(language)
            self.addCleanup(set_language, "ko")
            root = ctk.CTkToplevel(self.root)
            root.geometry("1000x540")  # The app's header takes the rest of its 620 minimum.
            workspace = editor.EditWorkspace(root, on_error=self.errors.append, show_dialogs=False)
            workspace.pack(fill="both", expand=True)
            workspace.activate(self.folder)
            root.update()
            cut, level = workspace.cut, workspace.level
            pages = {"컷 편집": [cut.play_button, cut.save_button, cut.export_button, cut.undo_button, cut.redo_button,
                              *cut._range_buttons, *cut._zoom_buttons, *cut._entries],
                     "음파 크기 맞추기": [level.undo_button, level.measure_button,
                                   *(w for g in level.groups.values() for w in (g.match_button, g.auto_button, g.entry))]}
            for page, controls in pages.items():
                workspace._show_tool(page)
                root.update()
                for control in controls:
                    with self.subTest(language=language, page=page, control=str(control)):
                        self.assertTrue(control.winfo_ismapped())
                        self.assertGreaterEqual(control.winfo_width(), control.winfo_reqwidth())
                        self.assertLessEqual(control.winfo_rootx() + control.winfo_width(), root.winfo_rootx() + root.winfo_width())
                        self.assertLessEqual(control.winfo_rooty() + control.winfo_height(), root.winfo_rooty() + root.winfo_height())
            workspace.destroy()
            root.destroy()


if __name__ == "__main__":
    unittest.main()
