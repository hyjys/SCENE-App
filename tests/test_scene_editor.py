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
import scene_mixer as mixer_module
import scene_waveform as wave
from ui_theme import prepare_ui
from support import FFMPEG

set_language("ko")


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

    def closed(self, source):
        return source.pcm.samples is None

    def test_copied_part_is_pasted_into_another_cue_even_after_its_own_is_closed(self):
        cut = self.open()
        cut.view.set_selection(8000, 16000)
        cut.copy()
        origin = cut.recording.source
        cut.view.set_selection(0, 0)
        cut.paste()
        self.assertAlmostEqual(cut.view.frames, 40000, delta=64)
        cut.undo()
        self.open("bgm2_왈츠.wav")
        self.assertFalse(self.closed(origin))
        cut.view.set_selection(4000, 12000)  # Replaces the selection.
        cut.paste()
        self.assertAlmostEqual(cut.view.frames, 32000, delta=64)
        first, last = cut.view.selection
        pasted = wave.read(cut.recording.pcm, cut.timeline, first, last)
        self.assertGreater(max(pasted), 3 * max(wave.read(cut.recording.pcm, cut.timeline, 0, first)))
        # Something else on the clipboard, and no history, lets the first recording go.
        cut.view.set_selection(0, 1000)
        cut.copy()
        cut.unload()
        self.assertTrue(self.closed(origin))

    def test_part_of_another_format_is_converted_when_pasted(self):
        stereo = self.folder / "bgm3_스테레오.wav"
        subprocess.run([str(FFMPEG), "-loglevel", "error", "-f", "lavfi", "-i", "sine=duration=2:sample_rate=16000", "-ac", "2",
                        str(stereo)], check=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        self.workspace.reload()
        cut = self.open()
        cut.view.set_selection(0, 8000)
        cut.copy()
        self.open(stereo.name)
        cut.paste()
        self.wait()
        self.assertAlmostEqual(cut.view.frames, 48000, delta=64)

    def test_repeating_silence_and_smoothing(self):
        cut = self.open()
        cut.view.set_selection(8000, 16000)
        cut.repeat(3)
        self.assertAlmostEqual(cut.view.frames, 48000, delta=64)
        self.assertEqual(len(wave.joins(cut.timeline)), 2)
        cut.smooth(.1)
        self.wait()
        self.assertEqual(wave.joins(cut.timeline), [])
        self.assertAlmostEqual(cut.view.frames, 48000 - 2 * 800, delta=64)
        cut.undo()
        cut.undo()
        cut.view.set_selection(0, 0)
        cut.insert_silence(1.5)
        self.assertEqual(cut.view.frames, 44000)
        cut.trim_silence()
        self.assertAlmostEqual(cut.view.frames, 32000, delta=100)

    def test_effect_is_previewed_without_changing_the_edit_and_then_applied(self):
        cut = self.open()
        cut.view.set_selection(8000, 16000)
        cut.choose_effect("피치·속도")
        page = cut.effect_bar.page
        speed = [child for child in page.winfo_children() if isinstance(child, ctk.CTkEntry)][1]
        speed.delete(0, "end")
        speed.insert(0, "50")
        cut.choose_effect("음량")
        cut.choose_effect("피치·속도")  # What was typed before is still there.
        self.assertEqual(page.values(), {"pitch": 0, "speed": 50})
        page.submit(page.form.preview)
        self.wait(lambda: cut.playing)
        self.assertEqual((cut.view.frames, self.workspace.has_unsaved), (32000, False))
        self.wait(lambda: cut.view.playhead is not None)
        self.assertAlmostEqual(cut.view.playhead, 8000 + 400, delta=10)  # Half speed: .1 s heard is .05 s of the original.
        with patch.object(editor.effects, "apply", side_effect=AssertionError("computed twice")):
            page.submit(page.form.apply)
        self.assertAlmostEqual(cut.view.frames, 40000, delta=400)
        self.assertFalse(cut.playing)
        sources = set(cut._sources)
        self.assertEqual(len(sources), 2)
        cut.unload()
        self.assertTrue(all(self.closed(source) for source in sources))

    def test_an_effect_for_an_edit_that_changed_meanwhile_is_dropped(self):
        cut = self.open()
        cut.apply_effect(editor.effects.Gain(-6))
        cut.view.set_selection(0, 8000)
        cut.delete()
        self.wait()
        self.assertAlmostEqual(cut.view.frames, 24000, delta=64)
        self.assertEqual((len(cut._undo), cut._sources), (1, {cut.recording.source}))

    def test_invalid_effect_value_is_reported_and_changes_nothing(self):
        cut = self.open()
        cut.choose_effect("음량")
        page = cut.effect_bar.page
        page.readers["gain"] = lambda: "크게"
        page.submit(page.form.apply)
        self.assertIn("숫자", self.workspace.status_var.get())
        self.assertFalse(self.workspace.has_unsaved)
        cut.choose_effect("음량")
        self.assertFalse(cut.effect_bar.winfo_manager())

    def mix(self, *names):
        self.workspace._show_tool("트랙 합치기")
        mixer = self.workspace.mixer
        for name in names:
            mixer.add([self.folder / name])
            self.wait()
        return mixer

    def test_tracks_are_arranged_mixed_and_saved_without_touching_the_originals(self):
        before = {path: path.read_bytes() for path in self.workspace.tracks}
        mixer = self.mix("bgm1_오프닝.wav", "효과음/sfx1_종.wav")
        self.assertEqual([(track.name, track.category) for track in mixer.mix], [("bgm1_오프닝", "bgm"), ("sfx1_종", "sfx")])
        mixer._clip_vars["offset"].set("0:03.5")
        mixer._clip_typed()
        self.assertEqual(mixer.mix[1].clips[0].offset, round(3.5 * 44100))
        mixer.volume_var.set("50")
        mixer._volume_chosen()
        self.assertEqual(mixer.mix[1].volume, 50)
        self.assertTrue(self.workspace.has_unsaved)
        saved = self.folder / "bgm7_합본.mp3"
        with patch.object(mixer_module.filedialog, "asksaveasfilename", return_value=str(saved)):
            mixer.save()
        self.assertTrue(self.workspace.busy)
        self.wait()
        self.assertEqual(self.errors, [])
        self.assertAlmostEqual(self.seconds(saved), 7.5, delta=.1)
        self.assertFalse(self.workspace.has_unsaved)
        self.assertIn(saved, self.workspace.tracks)
        self.assertEqual({path: path.read_bytes() for path in before}, before)
        self.assertEqual([p.name for p in self.folder.iterdir() if p.name.startswith(".")], [])

    def test_mix_editing_can_be_undone_and_releases_audio(self):
        mixer = self.mix("bgm1_오프닝.wav")
        whole = mixer.mix
        mixer.view.set_cursor(44100)
        mixer.split()
        self.assertEqual([(c.offset, c.frames) for c in mixer.mix[0].clips], [(0, 44100), (44100, 3 * 44100)])
        mixer.duplicate()
        self.assertEqual([c.offset for c in mixer.mix[0].clips], [0, 44100, 4 * 44100])
        mixer.delete()
        self.assertEqual(len(mixer.mix[0].clips), 2)
        mixer.delete_track()
        self.assertEqual((mixer.mix, mixer.play_button.cget("state")), ((), "disabled"))
        for _ in range(4):
            mixer.undo()
        self.assertEqual(mixer.mix, whole)
        source = whole[0].clips[0].source
        mixer.undo()  # Adding the track.
        self.assertFalse(self.closed(source))
        self.mix("bgm2_왈츠.wav")  # What could have been redone is gone.
        self.assertTrue(self.closed(source))

    def test_mix_plays_from_the_cursor_and_keeps_its_render(self):
        mixer = self.mix("bgm1_오프닝.wav", "bgm2_왈츠.wav")
        mixer.view.set_cursor(2 * 44100)
        mixer.play()
        self.wait(lambda: mixer.playing)
        self.assertEqual(mixer._player.commands, [("seek", 2.0), ("play", None)])
        self.wait(lambda: mixer.view.playhead == round(2.1 * 44100))
        mixer.stop()
        with patch.object(mixer_module.mixing, "render", side_effect=AssertionError("mixed twice")):
            mixer.play()
        self.assertTrue(mixer.playing)
        self.workspace._show_tool("컷 편집")
        self.assertFalse(mixer.playing)
        self.workspace._show_tool("트랙 합치기")
        for index in range(2):
            mixer._apply(mixer_module.mixing.change_track(mixer.mix, index, muted=True), (index, None))
        mixer.play()
        self.wait()
        self.assertIn("음소거", self.errors.pop())

    def test_the_edited_selection_becomes_a_track_and_tracks_survive_another_folder(self):
        cut = self.open()
        cut.view.set_selection(0, 8000)
        cut.silence()
        cut.view.set_selection(0, 16000)
        self.workspace._show_tool("트랙 합치기")
        mixer = self.workspace.mixer
        mixer.add_cut()
        self.wait()
        clip = mixer.mix[0].clips[0]
        self.assertAlmostEqual(clip.frames, 2 * 44100, delta=50)
        self.assertEqual(max(wave.read(clip.source.pcm, clip.timeline, 0, 40000)), 0)
        self.workspace.load_folder(self.folder / "효과음")
        self.assertEqual(len(mixer.mix), 1)
        self.assertTrue(self.workspace.has_unsaved)

    def test_dragging_moves_snaps_trims_and_changes_track(self):
        self.show()
        mixer = self.mix("bgm1_오프닝.wav", "bgm2_왈츠.wav")
        view, canvas = mixer.view, mixer.view.canvas
        x = lambda seconds: round(view._x(seconds * 44100))
        y = lambda index: round(sum(view._lane(index)) / 2)

        def drag(start, end):
            canvas.event_generate("<ButtonPress-1>", x=start[0], y=start[1])
            canvas.event_generate("<B1-Motion>", x=end[0], y=end[1])
            canvas.event_generate("<ButtonRelease-1>", x=end[0], y=end[1])
            self.root.update()

        drag((x(1), y(1)), (x(5) + 3, y(1)))  # Near the end of the first track.
        self.assertEqual(mixer.mix[1].clips[0].offset, 4 * 44100)
        drag((x(4), y(0)), (x(3), y(0)))
        self.assertAlmostEqual(mixer.mix[0].clips[0].frames / 44100, 3, delta=.1)
        drag((x(5), y(1)), (x(5), y(0)))
        self.assertEqual([len(track.clips) for track in mixer.mix], [2, 0])
        self.assertEqual(view.selected, (0, 1))
        steps = len(mixer._undo)
        drag((x(1), y(0)), (x(1), y(0)))  # A click only marks the position.
        self.assertEqual((len(mixer._undo), view.selected), (steps, (0, 0)))
        self.assertAlmostEqual(view.cursor / 44100, 1, delta=.05)
        hidden = view.lanes_bar.cget("button_color")
        self.assertEqual(hidden, "white")
        for _ in range(8):
            mixer._apply(mixer.mix + (mixer_module.Track("빈 트랙", None, ()),), view.selected)
        self.root.update()
        self.assertNotEqual(view.lanes_bar.cget("button_color"), hidden)
        top, _bottom = view._lane(0)
        view.heads.event_generate("<Button-1>", x=view.px(50), y=round(top + view.px(50)))
        self.assertTrue(mixer.mix[0].solo)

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
            cut, mixer, level = workspace.cut, workspace.mixer, workspace.level
            pages = {"컷 편집": [cut.play_button, cut.save_button, cut.export_button, cut.undo_button, cut.redo_button,
                              cut.paste_button, *cut._range_buttons, *cut._whole_buttons, *cut._zoom_buttons, *cut._entries],
                     "트랙 합치기": [mixer.play_button, mixer.save_button, mixer.undo_button, mixer.redo_button, mixer.volume_entry,
                                mixer.add_button, mixer.cut_button, mixer.file_button, mixer.delete_track_button,
                                *mixer._mix_buttons, *mixer._clip_controls],
                     "음파 크기 맞추기": [level.undo_button, level.measure_button,
                                   *(w for g in level.groups.values() for w in (g.match_button, g.auto_button, g.entry))]}
            pages = [(page, "", controls) for page, controls in pages.items()]
            pages[1:1] = [("컷 편집", name, []) for name in editor.EFFECT_NAMES]
            for page, effect, controls in pages:
                workspace._show_tool(page)
                if page == "컷 편집":
                    cut.choose_effect(effect)
                root.update()
                if effect:
                    controls = [*cut.effect_bar.page.winfo_children(), cut.save_button]
                    self.assertGreater(cut.view.canvas.winfo_height(), 80)
                    rights = sorted((c.winfo_x(), c.winfo_x() + c.winfo_width()) for c in cut.effect_bar.page.winfo_children()
                                    if c.winfo_manager())
                    self.assertTrue(all(a[1] <= b[0] for a, b in zip(rights, rights[1:])), (language, effect))
                    controls = [control for control in controls if control.winfo_manager()]
                for control in controls:
                    with self.subTest(language=language, page=page, effect=effect, control=str(control)):
                        self.assertTrue(control.winfo_ismapped())
                        self.assertGreaterEqual(control.winfo_width(), control.winfo_reqwidth())
                        self.assertLessEqual(control.winfo_rootx() + control.winfo_width(), root.winfo_rootx() + root.winfo_width())
                        self.assertLessEqual(control.winfo_rooty() + control.winfo_height(), root.winfo_rooty() + root.winfo_height())
            workspace.destroy()
            root.destroy()


if __name__ == "__main__":
    unittest.main()
