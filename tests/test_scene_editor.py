"""Edit mode with the bundled FFmpeg and a silent stand-in player."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from support import FFMPEG, LEFT, NO_WINDOW, QtCase
from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtGui import QWheelEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from i18n import set_language
from backend import AppError
import scene_editor as editor
import scene_library as library
import scene_mixer as mixer_module
import scene_waveform as wave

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
class EditWorkspaceTests(QtCase):
    @classmethod
    def setUpClass(cls):
        cls.source = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.source.cleanup)
        for name, gain in (("bgm1_오프닝.wav", 0), ("bgm2_왈츠.wav", -12), ("효과음/sfx1_종.wav", -6), ("입장.wav", -9)):
            path = Path(cls.source.name) / name
            path.parent.mkdir(exist_ok=True)
            subprocess.run([str(FFMPEG), "-loglevel", "error", "-f", "lavfi", "-i", "sine=frequency=330:duration=4:sample_rate=8000",
                            "-af", f"volume={gain}dB", str(path)], check=True,
                           creationflags=NO_WINDOW)

    def setUp(self):
        super().setUp()
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.folder = Path(self.temporary.name).resolve() / "공연"
        shutil.copytree(self.source.name, self.folder)
        self.errors = []
        self.workspace = editor.EditWorkspace(on_error=self.errors.append, show_dialogs=False, player_factory=FakePlayer)
        self.workspace.resize(1000, 620)
        self.workspace.show()
        self.addCleanup(self.workspace.deleteLater)
        self.addCleanup(self.workspace.close_workspace)
        self.cut, self.level = self.workspace.cut, self.workspace.level
        self.workspace.activate(self.folder)
        self.settle()

    def wait(self, condition=None, seconds=15):
        super().wait(condition or (lambda: not self.workspace.working), seconds, self.workspace.status.text)

    def open(self, name="bgm1_오프닝.wav"):
        self.cut.open(self.folder / name)
        self.wait(lambda: self.cut.recording is not None)
        return self.cut

    def seconds(self, path):
        text = subprocess.run([str(FFMPEG), "-hide_banner", "-i", str(path)], capture_output=True, text=True, encoding="utf-8",
                              creationflags=NO_WINDOW).stderr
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
                        str(stereo)], check=True, creationflags=NO_WINDOW)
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
        page.fields["speed"].selectAll()
        QTest.keyClicks(page.fields["speed"], "50")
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
        page.fields["gain"].setText("크게")
        page.submit(page.form.apply)
        self.assertIn("숫자", self.workspace.status.text())
        self.assertFalse(self.workspace.has_unsaved)
        cut.choose_effect("음량")
        self.assertFalse(cut.effect_bar.isVisible())

    def mix(self, *names):
        self.workspace.show_tool("트랙 합치기")
        mixer = self.workspace.mixer
        for name in names:
            mixer.add([self.folder / name])
            self.wait()
        return mixer

    def test_tracks_are_arranged_mixed_and_saved_without_touching_the_originals(self):
        before = {path: path.read_bytes() for path in self.workspace.tracks}
        mixer = self.mix("bgm1_오프닝.wav", "효과음/sfx1_종.wav")
        self.assertEqual([(track.name, track.category) for track in mixer.mix], [("bgm1_오프닝", "bgm"), ("sfx1_종", "sfx")])
        mixer.fields["offset"].setText("0:03.5")
        mixer._clip_typed()
        self.assertEqual(mixer.mix[1].clips[0].offset, round(3.5 * 44100))
        mixer.volume_entry.setText("50")
        mixer._volume_chosen()
        self.assertEqual(mixer.mix[1].volume, 50)
        self.assertTrue(self.workspace.has_unsaved)
        saved = self.folder / "bgm7_합본.mp3"
        with patch.object(mixer_module, "pick_mp3", return_value=saved):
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
        self.assertEqual((mixer.mix, mixer.play_button.isEnabled()), ((), False))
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
        self.workspace.show_tool("컷 편집")
        self.assertFalse(mixer.playing)
        self.workspace.show_tool("트랙 합치기")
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
        self.workspace.show_tool("트랙 합치기")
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
        mixer = self.mix("bgm1_오프닝.wav", "bgm2_왈츠.wav")
        self.settle()
        view = mixer.view
        x = lambda seconds: round(view._x(seconds * 44100))
        y = lambda index: round(sum(view.lane(index)) / 2)
        drag = lambda start, end: (self.drag(view, start, end), self.settle())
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
        self.assertFalse(view.lanes_bar.isEnabled())  # Not drawn while everything fits.
        for _ in range(8):
            mixer._apply(mixer.mix + (mixer_module.Track("빈 트랙", None, ()),), view.selected)
        self.assertTrue(view.lanes_bar.isEnabled())
        view.grab()  # Lanes that are partly out of sight are drawn, too.
        QTest.mouseClick(view.heads, LEFT, pos=QPoint(50, round(view.lane(0)[0]) + 50))
        self.assertTrue(mixer.mix[0].solo)

    def test_double_click_on_a_cue_adds_a_track(self):
        self.workspace.show_tool("트랙 합치기")
        mixer = self.workspace.mixer
        table, path = mixer.table, self.folder / "bgm2_왈츠.wav"
        QTest.mouseDClick(table.viewport(), LEFT, pos=table.row_center(path))
        self.wait()
        self.assertEqual([track.name for track in mixer.mix], ["bgm2_왈츠"])

    def test_undo_redo_and_shortcuts_work_wherever_the_focus_is(self):
        cut = self.open()
        cut.view.setFocus()
        cut.view.set_selection(8000, 16000)
        control = Qt.KeyboardModifier.ControlModifier
        send = lambda key, *modifier: QTest.keyClick(QApplication.focusWidget(), key, *modifier)
        send(Qt.Key.Key_Delete)
        shorter = cut.view.frames
        self.assertAlmostEqual(shorter, 24000, delta=64)
        send(Qt.Key.Key_Z, control)
        self.assertEqual((cut.view.frames, cut.view.selection), (32000, (8000, 16000)))
        cut.table.setFocus()
        send(Qt.Key.Key_Y, control)
        self.assertEqual(cut.view.frames, shorter)
        send(Qt.Key.Key_A, control)
        self.assertEqual(cut.view.selection, (0, shorter))
        send(Qt.Key.Key_Delete)  # Everything: refused.
        self.assertEqual(cut.view.frames, shorter)
        # A click on a button leaves Space to playback.
        QTest.mouseClick(cut._zoom_buttons[1], LEFT)
        send(Qt.Key.Key_Home)
        send(Qt.Key.Key_Space)
        self.wait(lambda: cut.playing)
        cut.stop()
        # A new edit discards what could have been redone.
        cut.undo()
        cut.fade(0, 1)
        self.assertEqual(cut.redo_button.isEnabled(), False)

    def test_typing_in_a_time_field_does_not_trigger_shortcuts(self):
        cut = self.open()
        cut.view.set_selection(8000, 16000)
        field = cut.start_entry
        field.setFocus()
        for key in (Qt.Key.Key_End, Qt.Key.Key_Delete, Qt.Key.Key_Space):
            QTest.keyClick(field, key)
        self.assertEqual(cut.view.frames, 32000)
        self.assertFalse(cut.playing)
        field.setText("0:00.5")
        cut.end_entry.setText("3")
        QTest.keyClick(cut.end_entry, Qt.Key.Key_Return)
        self.assertEqual(cut.view.selection, (4000, 24000))
        field.setText("엉뚱")
        QTest.keyClick(field, Qt.Key.Key_Return)
        self.assertEqual((cut.view.selection, field.text()), ((4000, 24000), "0:00.500"))

    def test_playback_covers_the_selection_of_the_edited_sound(self):
        cut = self.open()
        cut.view.set_selection(8000, 16000)
        cut.play()
        self.assertEqual(cut._player.commands, [("seek", 1.0), ("play", 2.0)])
        self.wait(lambda: cut.view.playhead == 8800)
        self.assertEqual(cut.play_button.text(), "■ 정지")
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
        cut = self.open()
        self.settle()
        view = cut.view
        frame = lambda x: round(x * view.frames_per_pixel)
        self.drag(view, (100, 60), (200, 60))
        self.assertEqual(view.selection, (frame(100), frame(200)))
        self.drag(view, (201, 60), (300, 60))  # Grab the edge.
        self.assertEqual(view.selection, (frame(100), frame(300)))
        self.drag(view, (400, 60), (400, 60), modifier=Qt.KeyboardModifier.ShiftModifier)
        self.assertEqual(view.selection, (frame(100), frame(400)))
        under_pointer, widest = view._frame(150), view.frames_per_pixel
        at = QPointF(150, 60)
        QApplication.sendEvent(view, QWheelEvent(at, view.mapToGlobal(at), QPoint(), QPoint(0, 240), Qt.MouseButton.NoButton,
                                                 Qt.KeyboardModifier.ControlModifier, Qt.ScrollPhase.NoScrollPhase, False))
        self.assertLess(view.frames_per_pixel, widest)
        self.assertAlmostEqual(view._frame(150), under_pointer, delta=view.frames_per_pixel + 1)
        self.assertGreater(view.scrollbar.maximum(), 0)
        view.scrollbar.setValue(view.scrollbar.maximum())
        self.assertAlmostEqual(view.start + view.width() * view.frames_per_pixel, view.frames, delta=view.frames_per_pixel + 1)
        view.zoom(1e9)
        self.assertEqual(view.frames_per_pixel, view.CLOSEST)
        view.grab()
        view.fit()
        self.assertEqual(view.start, 0)
        QTest.mouseDClick(view, LEFT, pos=QPoint(150, 60))
        self.assertEqual(view.selection, (0, 32000))

    def test_a_moving_playhead_does_not_draw_the_waveform_again(self):
        cut = self.open()
        cut.view.grab()
        with patch.object(type(cut.view), "draw", side_effect=AssertionError("drawn again")):
            for frame in range(0, 32000, 1000):
                cut.view.set_playhead(frame)
                cut.view.grab()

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
        with patch.object(editor, "pick_mp3", return_value=self.folder / "bgm5_짧게.mp3"):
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
        self.workspace.show_tool("음파 크기 맞추기")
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
        self.assertEqual({self.level.status(track.path)[0] for track in self.level.group("bgm")}, {"맞음"})
        self.level.undo()
        self.wait()
        self.assertEqual({track.path.name for track in self.level.group("bgm")}, {"bgm1_오프닝.wav", "bgm2_왈츠.wav"})
        self.assertEqual(self.level.undo_button.isEnabled(), False)

    def test_matching_waits_for_an_unsaved_cut_of_the_same_file(self):
        cut = self.open()
        cut.view.set_selection(0, 8000)
        cut.delete()
        self.workspace.show_tool("음파 크기 맞추기")
        self.wait()
        self.level.match("bgm")
        self.assertIn("bgm1_오프닝.wav", self.errors.pop())
        self.assertFalse(self.workspace.working)

    def test_invalid_target_disables_matching_and_auto_restores_it(self):
        self.workspace.show_tool("음파 크기 맞추기")
        self.wait()
        group = self.level.groups["bgm"]
        suggested = group.target()
        self.assertTrue(group.match_button.isEnabled())
        group.entry.selectAll()
        QTest.keyClicks(group.entry, "loud")
        self.assertFalse(group.match_button.isEnabled())
        group.suggest()
        self.assertEqual(group.target(), suggested)
        self.assertTrue(group.match_button.isEnabled())

    def test_leaving_stops_measuring_and_sound(self):
        self.workspace.show_tool("음파 크기 맞추기")
        self.assertTrue(self.workspace.working)
        self.assertFalse(self.workspace.busy)
        self.workspace.suspend()
        self.assertFalse(self.workspace.working)
        self.workspace.activate(self.folder)
        self.wait()
        self.assertTrue(all(track.loudness for track in self.level.tracks.values()))


if __name__ == "__main__":
    unittest.main()
