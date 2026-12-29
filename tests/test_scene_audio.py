"""Cue selection, live transport safety, the stage's sound panel and real PCM playback."""

from array import array
from pathlib import Path
import hashlib
import json
import queue
import subprocess
import tempfile
import time
import unittest
from unittest.mock import Mock, patch
import wave

from support import FFMPEG, LEFT, NO_WINDOW, QtCase
from PySide6.QtCore import QPoint, QPointF
from PySide6.QtMultimedia import QMediaDevices
from PySide6.QtTest import QTest

from i18n import set_language
from backend import AppError
import scene_cache
from scene_audio import AudioPreparation, AudioTransport, CueDeck, Rendition, format_time
from scene_cue_panel import StageAudioFrame, TrackSettingsDialog
from scene_library import TrackSettings, cue_number, cue_sort_key, list_media
import scene_player
from scene_player import PcmPlayer
from scene_waveform import PcmFile
from ui_theme import CATEGORY_TINTS

# Messages are asserted in Korean, whatever language the system displays.
set_language("ko")


class Clock:
    """A scheduler and a clock that only move when a test says so."""

    def __init__(self):
        self.time = 0
        self.pending = {}
        self.counter = 0

    def after(self, ms, callback):
        self.counter += 1
        self.pending[self.counter] = (self.time + ms / 1000, callback)
        return self.counter

    def after_cancel(self, ident):
        self.pending.pop(ident, None)

    def advance(self, seconds):
        end = self.time + seconds
        while self.pending:
            ident, (due, callback) = min(self.pending.items(), key=lambda item: item[1][0])
            if due > end:
                break
            self.time = due
            del self.pending[ident]
            callback()
        self.time = end


class FakePlayer:
    duration = 120

    def __init__(self):
        self.path = None
        self.volume = 100
        self.point = 0
        self.state = "stopped"
        self.loop = False
        self.opened = []

    def open(self, path):
        self.path = path
        self.opened.append(path)
        self.point = 0

    def play(self, until=None):
        self.state = "playing"

    def pause(self):
        self.state = "paused"

    def stop(self):
        self.state = "stopped"
        self.point = 0

    def seek(self, seconds, playing=False):
        self.point = seconds
        self.state = "playing" if playing else "stopped"

    def set_volume(self, percent):
        self.volume = percent

    def position(self):
        return self.point

    def mode(self):
        return self.state

    def close(self):
        self.path = None
        self.state = "stopped"


def ready_preparation():
    """Every sound is prepared at once, as its own copy."""
    preparation = Mock()
    preparation.cached.side_effect = lambda path, rendition=None: path
    return preparation


class CueListTests(unittest.TestCase):
    def test_cue_order_preserves_decimal_order_and_places_non_numbered_media_last(self):
        names = ["bgm10_song.mp3", "bgm2.5_scene.mp4", "bgm2_opening.wav", "bgm013.50_end.mp3",
                 "misc10.mp3", "misc2.mp3", "BGM02.05_gun.mp3", "bgm1_intro.mp3"]
        self.assertEqual(sorted(names, key=cue_sort_key), ["bgm1_intro.mp3", "bgm2_opening.wav", "BGM02.05_gun.mp3",
                                                         "bgm2.5_scene.mp4", "bgm10_song.mp3", "bgm013.50_end.mp3",
                                                         "misc2.mp3", "misc10.mp3"])
        self.assertIsNone(cue_number("bgm2abc.mp3"))

    def test_folder_includes_videos_and_supported_audio_only(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            for name in ("bgm2_video.MP4", "bgm1_audio.mp3", ".scene-audio.json", "script.docx"):
                (folder / name).touch()
            (folder / "bgm0_fake.mp3").mkdir()
            self.assertEqual([p.name for p in list_media(folder)], ["bgm1_audio.mp3", "bgm2_video.MP4"])

    def test_recursive_scan_keeps_root_cues_first_and_orders_each_folder_by_name(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            names = ["커튼콜/bgm1_last.mp3", "오프닝/효과음/bgm0_nested.wav", "오프닝/bgm10_end.mp3",
                     "오프닝/bgm2_start.mp3", "Zulu/bgm0_z.mp4", "alpha/bgm0_a.MP3",
                     "bgm10_main.mp3", "bgm2_main.wav", "bgm0_empty/script.txt"]
            for name in names:
                path = folder / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.touch()
            self.assertEqual([p.relative_to(folder).as_posix() for p in list_media(folder)], [
                "bgm2_main.wav", "bgm10_main.mp3", "alpha/bgm0_a.MP3", "Zulu/bgm0_z.mp4",
                "오프닝/bgm2_start.mp3", "오프닝/bgm10_end.mp3", "오프닝/효과음/bgm0_nested.wav",
                "커튼콜/bgm1_last.mp3"])

    def test_recursive_scan_does_not_follow_linked_directories(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            (folder / "linked").mkdir()
            (folder / "linked" / "bgm1_duplicated.mp3").touch()
            (folder / "bgm2_main.wav").touch()
            with patch.object(Path, "is_symlink", lambda path: path.name == "linked"):
                self.assertEqual([p.name for p in list_media(folder)], ["bgm2_main.wav"])

    def test_missing_folder_reports_the_folder_instead_of_an_empty_list(self):
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaisesRegex(AppError, "음원 폴더를 읽을 수 없습니다"):
                list_media(Path(directory) / "missing")

    def test_global_defaults_and_per_track_overrides_combine(self):
        global_defaults = TrackSettings.from_dict({"default_volume": 55, "fade_out_seconds": 8})
        cue = TrackSettings.from_dict({"fade_in_to": 65}, global_defaults)
        self.assertEqual(cue.default_volume, 55)
        self.assertEqual(cue.fade_out_seconds, 8)
        self.assertEqual(cue.fade_in_to, 65)
        self.assertEqual(cue.fade_in_seconds, 3)

    def test_non_finite_and_out_of_range_settings_rejected(self):
        for value in ("nan", "inf", -1, 101, "invalid", True):
            with self.subTest(value=value), self.assertRaises(AppError):
                TrackSettings.from_dict({"default_volume": value})
        with self.assertRaises(AppError):
            TrackSettings.from_dict({"fade_in_seconds": 601})

    def test_target_resolution_accepts_number_and_exact_name_and_rejects_duplicate_cues(self):
        frame = CueDeck(Clock(), Mock(), player_factory=FakePlayer)
        frame.tracks = [Path("bgm1_first.mp3"), Path("bgm1_video.mp4"), Path("bgm2.5_second.mp3")]
        self.assertEqual(frame.resolve("02.50"), frame.tracks[2])
        self.assertEqual(frame.resolve("BGM2.5"), frame.tracks[2])
        self.assertEqual(frame.resolve("bgm1_first"), frame.tracks[0])
        with self.assertRaisesRegex(AppError, "여러 개"):
            frame.resolve("1")
        with self.assertRaisesRegex(AppError, "찾을 수 없습니다"):
            frame.resolve("99")

    def test_sfx_targets_and_a_cue_converted_to_mp3_are_found(self):
        frame = CueDeck(Clock(), Mock(), player_factory=FakePlayer)
        frame.tracks = [Path("bgm3_a.mp3"), Path("sfx3_b.mp3"), Path("sfx7_c.mp3")]
        self.assertEqual(frame.resolve("3"), frame.tracks[0])
        self.assertEqual(frame.resolve("SFX 3"), frame.tracks[1])
        self.assertEqual(frame.resolve("7"), frame.tracks[2])
        # Scripts written before the conversion name the old WAV file.
        self.assertEqual(frame.resolve("sfx3_b.wav"), frame.tracks[1])
        with self.assertRaisesRegex(AppError, "찾을 수 없습니다"):
            frame.resolve("bgm7")

    def test_time_format_handles_long_cues(self):
        self.assertEqual(format_time(199.8), "3:19")
        self.assertEqual(format_time(3601), "60:01")


class TransportTests(unittest.TestCase):
    def setUp(self):
        self.scheduler = Clock()
        self.player = FakePlayer()
        self.changed = Mock()
        self.transport = AudioTransport(self.scheduler, self.player, clock=lambda: self.scheduler.time, on_change=self.changed)
        self.path = Path("bgm1_test.mp3").resolve()

    def test_play_pause_seek_and_resume_preserve_position_and_volume(self):
        self.transport.play(self.path, 55)
        self.transport.seek(35)
        self.transport.pause()
        self.transport.play(self.path)
        self.assertEqual(self.player.point, 35)
        self.assertEqual(self.player.volume, 55)
        self.assertEqual(self.transport.state, "playing")
        self.assertEqual(self.player.opened, [self.path])
        self.transport.stop()
        self.assertEqual(self.player.point, 0)

    def test_replaying_a_stopped_cue_uses_its_newly_prepared_sound(self):
        """v0.8 kept playing the old amplification until another cue was opened."""
        old, new = Path("cache_100.wav"), Path("cache_300.wav")
        self.transport.play(self.path, sound=old)
        self.transport.play(self.path, sound=new)  # Never interrupts what the audience is hearing.
        self.assertEqual(self.player.opened, [old])
        self.transport.stop()
        self.transport.play(self.path, sound=new)
        self.assertEqual(self.player.opened, [old, new])
        self.transport.stop()
        self.transport.play(self.path, sound=new)
        self.assertEqual(len(self.player.opened), 2)

    def test_fade_interpolates_and_finishes_at_custom_end_volume(self):
        self.transport.play(self.path, 0)
        self.transport.fade(10, 70, 3)
        self.scheduler.advance(1.5)
        self.assertAlmostEqual(self.player.volume, 40, delta=1)
        self.scheduler.advance(1.6)
        self.assertEqual(self.player.volume, 70)
        self.assertEqual(self.transport.state, "playing")
        self.assertFalse(self.scheduler.pending)

    def test_fade_out_stops_at_zero_and_clears_timers(self):
        self.transport.play(self.path)
        self.transport.fade(100, 0, 1, stop_at_zero=True)
        self.scheduler.advance(1.1)
        self.assertEqual(self.player.volume, 0)
        self.assertEqual(self.transport.state, "stopped")
        self.assertFalse(self.scheduler.pending)

    def test_zero_duration_fade_completes_synchronously(self):
        self.transport.play(self.path)
        self.transport.fade(100, 35, 0, stop_at_zero=True)
        self.assertEqual(self.player.volume, 35)
        self.assertEqual(self.transport.state, "playing")
        self.assertFalse(self.scheduler.pending)

    def test_operator_volume_cancels_pending_fade_including_stale_callbacks(self):
        self.transport.play(self.path)
        self.transport.fade(0, 100, 3)
        stale_callback = next(iter(self.scheduler.pending.values()))[1]
        self.scheduler.advance(1)
        self.transport.set_volume(42)
        stale_callback()
        self.scheduler.advance(5)
        self.assertEqual(self.player.volume, 42)
        self.assertFalse(self.scheduler.pending)

    def test_switching_track_cancels_previous_fade(self):
        self.transport.play(self.path)
        self.transport.fade(100, 0, 3, stop_at_zero=True)
        second = Path("bgm2_test.mp3").resolve()
        self.transport.play(second, 60)
        self.scheduler.advance(4)
        self.assertEqual(self.player.path, second)
        self.assertEqual(self.player.volume, 60)
        self.assertEqual(self.transport.state, "playing")

    def test_loop_changes_reach_the_player_without_restarting_it(self):
        self.transport.play(self.path, 80, loop=True)
        self.player.point = 34
        self.assertTrue(self.player.loop)
        self.transport.set_loop(False)
        self.assertEqual((self.player.loop, self.player.point, self.player.state), (False, 34, "playing"))
        self.player.state = "stopped"  # The pass ran out.
        self.assertTrue(self.transport.ended)
        self.transport.finish()
        self.assertEqual((self.transport.state, self.transport.ended), ("stopped", False))

    def test_close_and_pause_cancel_fades(self):
        self.transport.play(self.path)
        self.transport.fade(0, 100, 3)
        self.transport.pause()
        self.assertFalse(self.scheduler.pending)
        self.transport.play(self.path)
        self.transport.fade(0, 100, 3)
        self.transport.close()
        self.assertIsNone(self.player.path)
        self.assertFalse(self.scheduler.pending)


class DeckTests(unittest.TestCase):
    def setUp(self):
        self.scheduler = Clock()
        self.players = []

        def make_player():
            self.players.append(FakePlayer())
            return self.players[-1]

        self.deck = CueDeck(self.scheduler, ready_preparation(), player_factory=make_player, clock=lambda: self.scheduler.time)
        self.player = self.players.pop()
        self.deck.on_error, self.deck.on_note = Mock(), Mock()
        self.first = Path("bgm1_first.mp3").resolve()
        self.second = Path("bgm2_second.mp3").resolve()
        self.video = Path("bgm3_video.mp4").resolve()
        self.deck.tracks = [self.first, self.second, self.video]
        self.deck.on_video = Mock()
        self.deck.on_video_action = Mock()

    def nothing_ready(self):
        self.deck.preparation.cached.side_effect = lambda path, rendition=None: None

    def test_pause_on_unrelated_row_does_not_pause_live_cue(self):
        self.deck.execute("play", "1")
        with self.assertRaisesRegex(AppError, "현재 재생"):
            self.deck.execute("pause", "2")
        self.assertEqual(self.player.state, "playing")
        self.assertEqual(self.player.path, self.first)

    def test_volume_and_seek_cues_validate_values_and_duration(self):
        self.deck.execute("play", "1")
        self.deck.execute("volume", "1", 42)
        self.deck.execute("seek", "1", 25)
        self.assertEqual(self.player.volume, 42)
        self.assertEqual(self.player.point, 25)
        for action, value in (("volume", 101), ("seek", 121), ("seek", True), ("seek", float("nan"))):
            with self.subTest(action=action, value=value), self.assertRaises(AppError):
                self.deck.execute(action, "1", value)

    def test_pending_play_is_canceled_by_stop_on_current_transport(self):
        self.deck.execute("play", "1")
        self.nothing_ready()
        self.deck.execute("play", "2")
        self.assertEqual(self.deck._waiting.path, self.second)
        self.assertEqual(self.player.path, self.first)
        self.deck.execute("stop")
        self.assertIsNone(self.deck._waiting)
        self.assertEqual(self.player.state, "stopped")

    def test_new_go_replaces_pending_audio_and_video_controls_forward_value(self):
        self.nothing_ready()
        self.deck.execute("play", "1")
        self.deck.execute("play", "2")
        self.assertEqual(self.deck._waiting.path, self.second)
        self.deck.execute("play", "3")
        self.assertIsNone(self.deck._waiting)
        self.deck.on_video.assert_called_once_with(self.video)
        self.deck.execute("volume", "3", 40)
        self.deck.on_video_action.assert_called_with("volume", self.video, 40)
        self.deck.execute("seek", "3", 20)
        self.deck.on_video_action.assert_called_with("seek", self.video, 20)

    def test_stop_all_is_safe_idle_and_cancels_pending_and_active_video(self):
        self.deck.stop_all()
        self.deck.execute("play", "3")
        self.nothing_ready()
        self.deck._waiting = Mock()
        self.deck.stop_all()
        self.assertIsNone(self.deck._waiting)
        self.assertIsNone(self.deck.video)
        self.deck.on_video_action.assert_called_with("stop", self.video, None)

    def test_play_on_same_active_video_resumes_without_reopening(self):
        self.deck.execute("play", "3")
        self.deck.execute("pause", "3")
        self.deck.execute("play", "3")
        self.deck.on_video.assert_called_once_with(self.video)
        self.deck.on_video_action.assert_called_with("play", self.video, None)


class EffectTests(DeckTests):
    """SFX sound over the main cue. Inherits the rules that must hold for BGM."""

    def setUp(self):
        super().setUp()
        self.door = Path("sfx1_문.mp3").resolve()
        self.thunder = Path("sfx2_천둥.mp3").resolve()
        self.deck.tracks += [self.door, self.thunder]

    def test_effects_overlap_each_other_and_leave_bgm_alone(self):
        self.deck.execute("play", "1")
        self.deck.execute("volume", "1", 60)
        self.deck.execute("play", "sfx1")
        self.deck.execute("play", "sfx2")
        self.assertEqual([p.state for p in (self.player, *self.players)], ["playing"] * 3)
        self.assertEqual((self.player.path, self.player.volume), (self.first, 60))
        self.deck.execute("volume", "sfx2", 20)
        self.deck.execute("stop", "sfx1")
        self.assertEqual(list(self.deck.effects), [self.thunder])
        self.assertIsNone(self.players[0].path)  # Its device and file are released.
        self.assertEqual((self.player.state, self.player.volume, self.players[1].volume), ("playing", 60, 20))
        # Changing the main cue does not cut an effect, and an untargeted stop means the main cue.
        self.deck.execute("play", "2")
        self.deck.execute("stop")
        self.assertEqual((self.player.state, self.players[1].state), ("stopped", "playing"))

    def test_an_effect_restarts_when_pressed_again_but_resumes_after_pause(self):
        self.deck.execute("play", "sfx1")
        self.players[0].point = 7
        self.deck.execute("play", "sfx1")
        self.assertEqual((len(self.players), self.players[0].point), (1, 0))
        self.players[0].point = 7
        self.deck.execute("volume", "sfx1", 30)
        self.deck.execute("pause", "sfx1")
        self.deck.execute("play", "sfx1")
        self.assertEqual((self.players[0].point, self.players[0].volume, self.players[0].state), (7, 30, "playing"))

    def test_effect_fades_run_independently_and_end_by_releasing_the_device(self):
        self.deck.execute("play", "1")
        self.deck.execute("fade_out", "1")
        self.deck.execute("play", "sfx1")
        self.deck.execute("fade_out", "sfx1")
        self.scheduler.advance(1.5)
        self.assertAlmostEqual(self.player.volume, 50, delta=2)
        self.assertAlmostEqual(self.players[0].volume, 50, delta=2)
        self.scheduler.advance(2)
        self.deck.poll()
        self.assertEqual(self.deck.effects, {})
        self.assertIsNone(self.players[0].path)

    def test_an_effect_that_ends_by_itself_is_dropped_and_a_broken_one_reports_once(self):
        self.deck.execute("play", "sfx1")
        self.deck.execute("play", "sfx2")
        self.players[0].state = "stopped"
        self.players[1].mode = Mock(side_effect=AppError("장치 오류"))
        self.deck.poll()
        self.deck.poll()
        self.assertEqual(self.deck.effects, {})
        self.deck.on_error.assert_called_once()

    def test_waiting_effects_and_waiting_bgm_do_not_cancel_each_other(self):
        self.nothing_ready()
        for target in ("1", "sfx1", "sfx2"):
            self.deck.execute("play", target)
        self.assertEqual(self.deck._waiting.path, self.first)
        self.assertEqual(set(self.deck._waiting_effects), {self.door, self.thunder})
        self.deck.execute("stop", "sfx2")
        self.assertEqual(set(self.deck._waiting_effects), {self.door})
        self.deck.preparation.cached.side_effect = lambda path, rendition=None: path
        for path in (self.door, self.first, self.thunder):
            self.deck.prepared(path, Rendition(), path, "")
        self.assertEqual((self.player.state, self.players[0].state, len(self.players)), ("playing", "playing", 1))

    def test_controls_of_a_silent_effect_are_refused_and_a_failed_open_leaves_nothing(self):
        with self.assertRaisesRegex(AppError, "현재 재생"):
            self.deck.execute("fade_out", "sfx1")
        with patch.object(FakePlayer, "open", side_effect=AppError("열기 실패")), self.assertRaisesRegex(AppError, "열기 실패"):
            self.deck.execute("play", "sfx1")
        self.assertEqual(self.deck.effects, {})
        with patch.object(FakePlayer, "set_volume", side_effect=AppError("볼륨 실패")), self.assertRaisesRegex(AppError, "볼륨 실패"):
            self.deck.execute("play", "sfx1")
        self.assertEqual(self.deck.effects, {})
        self.assertIsNone(self.players[-1].path)  # Opened, then released again.

    def test_retagging_keeps_controls_on_the_sound_already_playing(self):
        self.deck.execute("play", "1")
        self.deck.overrides = {self.first.name: {"category": "sfx"}}
        self.deck.folder = self.first.parent
        self.deck.execute("pause", "1")
        self.assertEqual(self.player.state, "paused")
        self.deck.execute("stop", "1")
        self.deck.execute("play", "1")
        self.assertEqual(list(self.deck.effects), [self.first])

    def test_stop_all_silences_effects_and_video_does_not(self):
        self.deck.execute("play", "sfx1")
        self.deck.execute("play", "3")
        self.assertEqual(self.players[0].state, "playing")
        self.deck.stop_all()
        self.assertEqual(self.deck.effects, {})
        self.assertIsNone(self.players[0].path)


    def test_a_sound_that_cannot_be_prepared_is_reported_once_and_a_failed_device_is_released(self):
        self.nothing_ready()
        self.deck.execute("play", "1")
        self.deck.prepared(self.first, Rendition(), None, "디코딩 실패")
        self.assertEqual(str(self.deck.on_error.call_args.args[0]), "디코딩 실패")
        self.assertIsNone(self.deck._waiting)
        self.deck.preparation.cached.side_effect = lambda path, rendition=None: path
        self.deck.execute("play", "1")
        self.player.mode = Mock(side_effect=AppError("장치 오류"))
        self.deck.poll()
        self.deck.poll()
        self.assertEqual(self.deck.on_error.call_count, 2)
        self.assertEqual((self.deck.transport.state, self.player.path), ("stopped", None))


class FolderPanelTests(QtCase):
    """Exercise the real panel without opening audio devices or workers."""

    def setUp(self):
        super().setUp()
        self.temporary = tempfile.TemporaryDirectory()
        self.folder = Path(self.temporary.name).resolve()
        self.addCleanup(self.temporary.cleanup)
        self.errors = Mock()
        self.panel = StageAudioFrame({}, on_error=self.errors, preparation=ready_preparation(), player_factory=FakePlayer)
        self.deck = self.panel.deck
        self.panel.resize(620, 700)
        self.panel.show()
        self.addCleanup(self.panel.deleteLater)
        self.addCleanup(self.panel.close_deck)

    def make_file(self, name):
        path = self.folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()
        return path

    def shown_order(self, layout):
        return [layout.itemAt(index).widget() for index in range(layout.count())]

    def test_root_rows_precede_sorted_collapsible_folders_with_nested_only_groups(self):
        root_cue = self.make_file("bgm10_main.wav")
        nested = self.make_file("오프닝/효과음/bgm1_nested.wav")
        curtain = self.make_file("커튼콜/bgm0_end.wav")
        english = self.make_file("alpha/bgm0_first.wav")
        (self.folder / "empty").mkdir()
        self.panel.load_folder(self.folder)
        self.assertEqual(self.deck.tracks, [root_cue, english, nested, curtain])
        groups = self.panel._folder_groups
        self.assertEqual([path.name for path in groups], ["alpha", "오프닝", "커튼콜"])
        expected = [self.panel._rows[root_cue]] + [widget for group in groups.values() for widget in group]
        self.assertEqual(self.shown_order(self.panel.list.rows), expected)
        header, body = groups[self.folder / "오프닝"]
        self.assertTrue(body.isHidden())
        self.assertTrue(header.text().startswith("▶"))
        self.assertNotIn(nested, self.panel._rows)  # Made when first seen.
        header.click()
        self.assertFalse(body.isHidden())
        self.assertTrue(header.text().startswith("▼"))
        groups[self.folder / "오프닝" / "효과음"][0].click()
        self.assertIn(nested, self.panel._rows)
        header.click()
        self.assertTrue(body.isHidden())

    def test_tags_color_rows_and_survive_volume_settings(self):
        path, plain = self.make_file("bgm1_오프닝.wav"), self.make_file("관객 입장.wav")
        effect = self.make_file("효과음/bgm2_문.wav")
        self.panel.load_folder(self.folder)
        self.panel.toggle_folder(effect.parent)
        categories = lambda: [self.panel._rows[p].badge.category for p in (path, plain, effect)]
        self.assertEqual(categories(), ["bgm", None, "sfx"])
        rows = dict(self.panel._rows)
        self.panel.tag([plain], "sfx")
        self.panel.tag_folder(effect.parent, "bgm")
        self.assertEqual(categories(), ["bgm", "sfx", "bgm"])
        self.assertEqual(self.panel._rows[plain].color, CATEGORY_TINTS["sfx"])
        self.deck.save_settings(plain, {"default_volume": 30})
        self.deck.save_settings(plain, None)
        self.assertEqual(json.loads((self.folder / ".scene-audio.json").read_text(encoding="utf-8")),
                         {plain.name: {"category": "sfx"}})
        self.panel.reload()
        self.assertEqual(categories(), ["bgm", "sfx", "bgm"])
        self.assertEqual(self.panel._rows, rows)  # An unchanged list is not rebuilt.
        self.panel.tag([plain], None)
        self.assertEqual(categories()[1], None)

    def test_dragging_a_position_seeks_once(self):
        """Every seek restarts a device or a decoder, so a drag must not queue dozens."""
        video = self.make_file("bgm1_영상.mp4")
        self.panel.load_folder(self.folder)
        self.deck.on_video, self.deck.on_video_action = Mock(), Mock()
        self.panel.video_status = lambda: {"state": "playing", "position": 0, "duration": 60, "volume": 100}
        self.panel.run("play", video)
        slider = self.panel.seek_slider
        self.panel._tick()
        self.assertEqual(slider.maximum(), 6000)
        QTest.mousePress(slider, LEFT, pos=QPoint(30, 8))
        for x in range(40, 200, 5):
            QTest.mouseMove(slider, QPoint(x, 8))
        self.panel._tick()  # Playback must not pull the slider away.
        self.assertEqual(self.deck.on_video_action.call_count, 0)
        chosen = slider.get()
        QTest.mouseRelease(slider, LEFT, pos=QPoint(195, 8))
        self.deck.on_video_action.assert_called_once_with("seek", video, chosen)
        self.assertGreater(chosen, 5)

    def test_playing_a_hidden_nested_cue_reveals_it_and_collapse_does_not_stop_it(self):
        nested = self.make_file("오프닝/효과음/bgm1_start.wav")
        self.panel.load_folder(self.folder)
        self.panel.tag([nested], "bgm")
        self.deck.execute("play", "오프닝/효과음/bgm1_start.wav")
        self.assertEqual(self.deck.transport.player.path, nested)
        self.assertEqual(self.deck.selected, nested)
        self.assertTrue(self.panel._rows[nested].isVisible())
        self.assertTrue(self.panel._rows[nested].selected)
        self.panel._folder_groups[nested.parent.parent][0].click()
        self.assertFalse(self.panel._rows[nested].isVisible())
        self.assertEqual(self.deck.transport.state, "playing")
        self.panel.reload()
        self.assertEqual(self.deck.transport.state, "playing")
        self.assertNotIn(nested.parent.parent, self.panel._expanded_folders)
        self.assertIn(nested.parent, self.panel._expanded_folders)

    def test_a_long_name_makes_its_row_higher_instead_of_being_cut_off(self):
        short, long = self.make_file("bgm1_a.wav"), self.make_file("bgm2_" + "VeryLongTitle" * 9 + ".wav")
        self.panel.resize(500, 600)
        self.panel.load_folder(self.folder)
        self.settle()
        title = self.panel._rows[long].title
        self.assertGreater(len(title.lines(title.width())), 2)
        self.assertGreaterEqual(title.height(), title.heightForWidth(title.width()))
        self.assertGreater(self.panel._rows[long].height(), self.panel._rows[short].height())

    def test_a_cue_that_ran_out_stops_the_clock_of_the_panel(self):
        cue = self.make_file("bgm1_a.wav")
        self.panel.load_folder(self.folder)
        self.assertFalse(self.panel._timer.isActive())
        QTest.mouseDClick(self.panel._rows[cue], LEFT)
        self.assertTrue(self.panel._timer.isActive())
        self.assertIn("재생 중", self.panel.current_label.text())
        self.deck.transport.player.state = "stopped"
        self.wait(lambda: not self.panel._timer.isActive())
        self.assertIn("정지", self.panel.current_label.text())

    def test_relative_targets_disambiguate_duplicate_names_and_bgm_numbers(self):
        main = self.make_file("bgm1_same.wav")
        opening = self.make_file("오프닝/bgm1_same.wav")
        self.panel.load_folder(self.folder)
        for target in ("1", "bgm1_same", "bgm1_same.wav"):
            with self.subTest(target=target), self.assertRaisesRegex(AppError, "여러 개"):
                self.deck.resolve(target)
        self.assertEqual(self.deck.resolve("오프닝\\bgm1_same.wav"), opening)
        self.assertEqual(self.deck.resolve("오프닝/bgm1_same"), opening)
        self.assertEqual(self.deck.resolve("./bgm1_same.wav"), main)

    def test_loop_is_remembered_beside_other_settings_and_shown_in_both_lists(self):
        path, video = self.make_file("bgm1_a.wav"), self.make_file("bgm2_b.mp4")
        self.panel.load_folder(self.folder)
        self.assertIsNone(self.panel._rows[video].loop_button)
        self.panel.show_order(True)
        saved = lambda: json.loads((self.folder / ".scene-audio.json").read_text(encoding="utf-8"))
        shown = lambda: [row.loop_button.isChecked() for row in (self.panel._rows[path], self.panel.order.entries[0].row)]
        self.assertEqual(shown(), [False, False])
        self.panel.order.entries[0].row.loop_button.click()
        self.assertEqual((saved(), shown()), ({path.name: {"loop": True}}, [True, True]))
        self.deck.save_settings(path, {"default_volume": 30})
        self.assertTrue(saved()[path.name]["loop"])
        self.deck.save_settings(path, None)  # Volume defaults are a separate choice.
        self.assertEqual(saved(), {path.name: {"loop": True}})
        self.panel.run("play", path)
        self.assertTrue(self.deck.transport.loop)
        self.panel.loop_button.click()  # Applies to the cue that is sounding.
        self.assertFalse(self.deck.transport.loop)
        self.assertEqual((saved(), shown(), self.deck.transport.state), ({}, [False, False], "playing"))

    def test_settings_window_saves_checks_and_resets_a_cue(self):
        path = self.make_file("bgm1_a.wav")
        self.panel.load_folder(self.folder)
        dialog = TrackSettingsDialog(self.panel, path)
        dialog.fields["fade_in_seconds"].setText("601")
        dialog.save()
        self.assertIn("0~600", dialog.message.text())
        self.assertFalse((self.folder / ".scene-audio.json").exists())
        dialog.fields["fade_in_seconds"].setText("4.5")
        dialog.fields["amplification"].setText("250")
        dialog.loop.setChecked(True)
        dialog.skip.choose(True)
        dialog.save()
        settings = self.deck.settings(path)
        self.assertEqual((settings.fade_in_seconds, settings.amplification, settings.loop, settings.skip_silence), (4.5, 250, True, True))
        self.assertTrue(self.panel._rows[path].loop_button.isChecked())
        self.assertEqual(self.deck.preparation.request.call_args.args, (path, Rendition(250, True)))
        dialog = TrackSettingsDialog(self.panel, path)
        self.assertTrue(dialog.skip.value())
        dialog.save(reset=True)
        self.assertEqual(self.deck.settings(path), TrackSettings(loop=True))

    def test_silence_skipping_follows_the_app_until_a_cue_has_its_own_choice(self):
        first, second = self.make_file("bgm1_a.mp3"), self.make_file("bgm2_b.mp3")
        self.panel.load_folder(self.folder)
        self.deck.save_settings(first, {"default_volume": 40})
        self.deck.save_settings(second, {"skip_silence": False})
        self.deck.preparation.request.reset_mock()
        self.panel.update_settings({"skip_silence": True})
        self.assertEqual([self.deck.rendition(path).skip_silence for path in (first, second)], [True, False])
        self.assertEqual([call.args[1].skip_silence for call in self.deck.preparation.request.call_args_list], [True, False])
        self.deck.save_settings(second, None)
        self.assertTrue(self.deck.settings(second).skip_silence)

    def test_same_named_tracks_retain_and_save_their_own_directory_settings(self):
        main = self.make_file("bgm1_same.wav")
        opening = self.make_file("오프닝/bgm1_same.wav")
        curtain = self.make_file("커튼콜/bgm1_same.wav")
        for path, volume in ((main, 20), (opening, 40), (curtain, 60)):
            (path.parent / ".scene-audio.json").write_text(
                json.dumps({path.name: {"default_volume": volume}}), encoding="utf-8")
        self.panel.load_folder(self.folder)
        self.assertEqual([self.deck.settings(path).default_volume for path in (main, opening, curtain)],
                         [20, 40, 60])
        self.deck.save_settings(opening, {"default_volume": 45})
        self.assertEqual(self.deck.settings(opening).default_volume, 45)
        saved = json.loads((opening.parent / ".scene-audio.json").read_text(encoding="utf-8"))
        self.assertEqual(set(saved), {opening.name})
        self.assertEqual(saved[opening.name]["default_volume"], 45)
        self.panel.load_folder(self.folder)
        self.assertEqual([self.deck.settings(path).default_volume for path in (main, opening, curtain)],
                         [20, 45, 60])
        self.deck.save_settings(opening, None)
        self.panel.load_folder(self.folder)
        self.assertEqual([self.deck.settings(path).default_volume for path in (main, opening, curtain)],
                         [20, 100, 60])

    def order_names(self):
        return [entry.key for entry in self.panel.order.entries]

    def saved_order(self):
        return json.loads((self.folder / ".scene-order.json").read_text(encoding="utf-8"))["cues"]

    def test_script_order_follows_numbers_until_changed_and_then_survives_reopening(self):
        for name in ("bgm1_a.wav", "bgm2_b.wav", "커튼콜/sfx1_c.wav"):
            self.make_file(name)
        self.panel.load_folder(self.folder)
        order = self.panel.order
        self.assertFalse(order.active)
        self.panel.show_order(True)
        self.assertFalse(self.panel.list_card.isVisible())
        self.assertEqual(self.order_names(), ["bgm1_a.wav", "bgm2_b.wav", "커튼콜/sfx1_c.wav"])
        self.assertFalse((self.folder / ".scene-order.json").exists())  # Looking changes nothing.
        order.move(order.entries[2], 0)
        order.select(order.entries[1])
        order.duplicate()
        self.assertIs(order.selected, order.entries[2])
        order.step(1)
        expected = ["커튼콜/sfx1_c.wav", "bgm1_a.wav", "bgm2_b.wav", "bgm1_a.wav"]
        self.assertEqual(self.order_names(), expected)
        self.assertEqual(self.saved_order(), expected)
        self.assertEqual([entry.handle.text() for entry in order.entries], ["≡ 1", "≡ 2", "≡ 3", "≡ 4"])
        self.assertEqual(self.shown_order(order.rows), [entry.row for entry in order.entries])
        self.assertEqual([p.name for p in self.deck.tracks], ["bgm1_a.wav", "bgm2_b.wav", "sfx1_c.wav"])
        rows = [entry.row for entry in order.entries]
        self.make_file("bgm9_new.wav")
        self.panel.reload()
        self.assertEqual([entry.row for entry in order.entries], rows)  # Reloading keeps rows and view.
        self.assertTrue(order.active)
        other = self.folder / "커튼콜"
        self.panel.load_folder(other)
        self.assertFalse(order.active)
        self.panel.load_folder(self.folder)
        self.assertTrue(order.active)
        self.assertEqual(self.order_names(), expected)

    def test_removing_and_refilling_the_order_never_touches_files(self):
        files = [self.make_file("bgm1_a.wav"), self.make_file("bgm2_b.wav")]
        self.panel.load_folder(self.folder)
        self.panel.show_order(True)
        order = self.panel.order
        for _ in range(2):
            order.select(order.entries[0])
            order.remove()
        self.assertEqual((self.saved_order(), order.selected), ([], None))
        self.assertEqual(self.panel._entry_tools[0].isEnabled(), False)
        self.panel.reload()
        self.assertEqual(order.entries, [])  # An emptied list stays empty.
        order.insert(files[1:])
        self.assertEqual(self.saved_order(), ["bgm2_b.wav"])
        with patch("scene_order.ask", return_value=False):
            order.replace_all(fill=True)
        self.assertEqual(self.saved_order(), ["bgm2_b.wav"])
        with patch("scene_order.ask", return_value=True):
            order.replace_all(fill=True)
        self.assertEqual(self.saved_order(), ["bgm1_a.wav", "bgm2_b.wav"])
        self.assertTrue(all(path.is_file() for path in files))

    def test_repeated_entries_select_the_next_use_and_share_tags(self):
        a, b = self.make_file("bgm1_a.wav"), self.make_file("bgm2_b.wav")
        self.panel.load_folder(self.folder)
        self.panel.show_order(True)
        order = self.panel.order
        order.insert([a])  # a, b, a
        order.select(None)
        self.deck.execute("play", "1")
        self.assertIs(order.selected, order.entries[0])
        self.deck.execute("play", "2")
        self.deck.execute("play", "1")
        self.assertIs(order.selected, order.entries[2])
        self.panel.run("play", a, order.entries[0])
        self.assertIs(order.selected, order.entries[0])
        self.panel.tag([a], "sfx")
        self.assertEqual([entry.row.badge.category for entry in order.entries], ["sfx", "bgm", "sfx"])
        self.panel.show_order(False)
        self.assertEqual(self.panel._rows[a].badge.category, "sfx")

    def test_order_follows_a_converted_file_and_keeps_the_place_of_a_missing_one(self):
        a, b = self.make_file("bgm1_a.wav"), self.make_file("bgm2_b.mp3")
        self.panel.load_folder(self.folder)
        self.panel.show_order(True)
        self.panel.order.insert([a])
        a.rename(a.with_suffix(".mp3"))
        b.rename(self.folder / "보관.txt")
        self.panel.reload()
        self.assertEqual([entry.path and entry.path.name for entry in self.panel.order.entries],
                         ["bgm1_a.mp3", None, "bgm1_a.mp3"])
        self.panel.order.move(self.panel.order.entries[2], 1)
        self.assertEqual(self.saved_order(), ["bgm1_a.mp3", "bgm1_a.mp3", "bgm2_b.mp3"])
        (self.folder / "보관.txt").rename(b)
        self.panel.reload()
        self.assertEqual(self.panel.order.entries[2].path, b)

    def test_damaged_order_file_is_reported_and_backed_up_before_saving(self):
        self.make_file("bgm1_a.wav")
        damaged = self.folder / ".scene-order.json"
        damaged.write_text('{"version": 9}', encoding="utf-8")
        self.panel.load_folder(self.folder)
        self.assertIn("대본순 목록을 읽을 수 없어", self.errors.call_args.args[0])
        self.assertEqual(self.order_names(), ["bgm1_a.wav"])
        self.panel.show_order(True)
        self.panel.order.select(self.panel.order.entries[0])
        self.panel.order.duplicate()
        self.assertEqual(self.saved_order(), ["bgm1_a.wav"] * 2)
        backups = list(self.folder.glob(".scene-order.json.backup-*"))
        self.assertEqual([path.read_text(encoding="utf-8") for path in backups], ['{"version": 9}'])

    def test_dragging_a_number_moves_its_row(self):
        for name in ("bgm1_a.wav", "bgm2_b.wav", "bgm3_c.wav"):
            self.make_file(name)
        self.panel.load_folder(self.folder)
        self.panel.show_order(True)
        order = self.panel.order
        self.settle()
        at = lambda entry, part: QPointF(entry.row.mapToGlobal(QPoint(5, round(entry.row.height() * part))))
        first, _second, third = order.entries
        order.drag_start(first, at(first, .5))
        order.drag_end(at(first, .5))
        self.assertFalse(order.customized)  # A click on the number only selects.
        order.drag_start(first, at(first, .5))
        order.drag_move(at(third, .8))
        self.assertTrue(order._marker.isVisible())
        order.drag_end(at(third, .8))
        self.assertEqual(self.order_names(), ["bgm2_b.wav", "bgm3_c.wav", "bgm1_a.wav"])
        self.assertFalse(order._marker.isVisible())
        self.settle()
        order.drag_start(first, at(first, .5))
        order.drag_move(at(third, .2))
        order.drag_end(at(third, .2))
        self.assertEqual(self.order_names(), ["bgm2_b.wav", "bgm1_a.wav", "bgm3_c.wav"])

    def test_adding_cues_from_the_window_keeps_it_open_and_counts_uses(self):
        a, _b = self.make_file("bgm1_a.wav"), self.make_file("bgm2_b.wav")
        self.panel.load_folder(self.folder)
        self.panel.show_order(True)
        self.panel.order.open_dialog()
        dialog = self.panel.order.dialog
        self.panel.order.select(self.panel.order.entries[0])
        dialog.choices.item(0).setSelected(True)
        dialog.add()
        self.assertEqual(self.order_names(), ["bgm1_a.wav", "bgm1_a.wav", "bgm2_b.wav"])
        self.assertIn("2번", dialog.choices.item(0).text())
        self.assertTrue(dialog.choices.item(0).isSelected())
        self.panel.load_folder(self.make_file("다른/bgm3_c.wav").parent)
        dialog.add()  # The window belongs to the previous show.
        self.settle()
        self.assertIsNone(self.panel.order.dialog)

    def test_invalid_subfolder_settings_leave_the_loaded_show_unchanged(self):
        main = self.make_file("bgm1_main.wav")
        self.panel.load_folder(self.folder)
        opening = self.make_file("오프닝/bgm2_start.wav")
        (opening.parent / ".scene-audio.json").write_text('{"bgm2_start.wav": {"default_volume": 101}}', encoding="utf-8")
        with self.assertRaisesRegex(AppError, "음원별 설정 파일"):
            self.panel.load_folder(self.folder)
        self.assertEqual(self.deck.tracks, [main])

    def test_settings_for_audio_still_playing_after_folder_switch_preserve_both_shows(self):
        playing = self.make_file("A/bgm1_same.wav")
        other_a = self.make_file("A/bgm2_other.wav")
        same_b = self.make_file("B/bgm1_same.wav")
        other_b = self.make_file("B/bgm3_other.wav")
        source_settings = {playing.name: {"default_volume": 23}, other_a.name: {"default_volume": 37}}
        current_settings = {same_b.name: {"default_volume": 61}, other_b.name: {"default_volume": 79}}
        source_file = playing.parent / ".scene-audio.json"
        current_file = same_b.parent / ".scene-audio.json"
        source_file.write_text(json.dumps(source_settings), encoding="utf-8")
        current_file.write_text(json.dumps(current_settings), encoding="utf-8")
        self.panel.load_folder(playing.parent)
        self.deck.execute("play", playing.name)
        self.panel.load_folder(same_b.parent)
        self.assertIsNone(self.deck.selected)
        self.assertEqual(self.deck.transport.path, playing)
        self.assertEqual(self.deck.settings(playing).default_volume, 23)
        self.assertEqual(self.deck.settings(same_b).default_volume, 61)
        with patch.object(self.panel, "open_settings") as dialog:
            self.panel._settings_selected()
        dialog.assert_called_once_with(playing)
        current_bytes = current_file.read_bytes()
        current_overrides = dict(self.deck.overrides)

        self.deck.save_settings(playing, {"default_volume": 45})
        saved_source = json.loads(source_file.read_text(encoding="utf-8"))
        self.assertEqual(set(saved_source), {playing.name, other_a.name})
        self.assertEqual(saved_source[other_a.name], source_settings[other_a.name])
        self.assertEqual(saved_source[playing.name]["default_volume"], 45)
        self.assertEqual(self.deck.settings(playing).default_volume, 45)
        self.assertEqual(current_file.read_bytes(), current_bytes)
        self.assertEqual(self.deck.overrides, current_overrides)

        self.deck.save_settings(playing, None)
        self.assertEqual(json.loads(source_file.read_text(encoding="utf-8")), {other_a.name: source_settings[other_a.name]})
        self.assertEqual(self.deck.settings(playing).default_volume, self.deck.defaults.default_volume)
        self.assertEqual(current_file.read_bytes(), current_bytes)
        self.assertEqual(self.deck.overrides, current_overrides)
        self.assertEqual(self.deck.settings(same_b).default_volume, 61)
        self.assertEqual(self.deck.transport.state, "playing")

    def test_saving_track_settings_merges_with_new_entries_on_disk(self):
        main = self.make_file("bgm1_main.wav")
        other = self.make_file("bgm2_other.wav")
        self.panel.load_folder(self.folder)
        destination = self.folder / ".scene-audio.json"
        destination.write_text(json.dumps({other.name: {"default_volume": 39}}), encoding="utf-8")
        self.deck.save_settings(main, {"default_volume": 17})
        saved = json.loads(destination.read_text(encoding="utf-8"))
        self.assertEqual(saved[other.name], {"default_volume": 39})
        self.assertEqual(saved[main.name]["default_volume"], 17)


@unittest.skipUnless(FFMPEG.is_file(), "Bundled FFmpeg required")
class PreparationTests(unittest.TestCase):
    def test_only_folders_of_ended_processes_are_reclaimed(self):
        with tempfile.TemporaryDirectory() as directory:
            parent, wav = Path(directory), "0" * 64 + ".wav"
            for name in ("sceneapp-audio-999999-old", "sceneapp-audio-4-running", "other-999999-old"):
                (parent / name).mkdir()
                (parent / name / wav).write_bytes(b"pcm")
            kept = parent / "sceneapp-audio-999999-old" / "사용자 파일.wav"
            kept.write_bytes(b"not ours")
            with patch.object(scene_cache, "process_running", side_effect=lambda pid: pid == 4):
                scene_cache.clear_abandoned(parent)
            self.assertEqual([p.name for p in kept.parent.iterdir()], [kept.name])
            self.assertTrue((parent / "sceneapp-audio-4-running" / wav).exists())
            self.assertTrue((parent / "other-999999-old" / wav).exists())

    def prepare(self, preparation, results, *request):
        preparation.request(*request, urgent=True)
        return results.get(timeout=20)

    def test_vbr_mp3_decodes_to_exact_pcm_timeline_preserving_source_and_cleans_cache(self):
        with tempfile.TemporaryDirectory(prefix="scene-audio-test-") as directory:
            folder = Path(directory).resolve()
            source_wav, source_mp3 = folder / "original.wav", folder / "bgm1_VBR.mp3"
            write_wav(source_wav, b"\0\0" * 44100 * 2, channels=1)
            subprocess.run([str(FFMPEG), "-hide_banner", "-loglevel", "error", "-i", str(source_wav),
                            "-c:a", "libmp3lame", "-q:a", "2", str(source_mp3)], check=True, creationflags=NO_WINDOW)
            original_hash = hashlib.sha256(source_mp3.read_bytes()).digest()
            results = queue.Queue()
            preparation = AudioPreparation(lambda *result: results.put(result))
            cache_directory = preparation._directory
            try:
                path, rendition, decoded, error = self.prepare(preparation, results, source_mp3)
                self.assertEqual((path, rendition, error), (source_mp3, Rendition(), ""))
                self.assertEqual(preparation.cached(source_mp3), decoded)
                with wave.open(str(decoded), "rb") as pcm:
                    self.assertEqual(pcm.getnframes() / pcm.getframerate(), 2)
                self.assertEqual(hashlib.sha256(source_mp3.read_bytes()).digest(), original_hash)
                source_mp3.write_bytes(source_mp3.read_bytes() + b"\0")
                self.assertIsNone(preparation.cached(source_mp3), "Changing the source must invalidate cached audio")
                damaged = folder / "bgm2_손상.mp3"
                damaged.write_bytes(b"not audio")
                _path, _rendition, decoded, error = self.prepare(preparation, results, damaged)
                self.assertIsNone(decoded)
                self.assertIn(damaged.name, error)
            finally:
                preparation.close()
                preparation._worker.join(timeout=3)
            self.assertFalse(cache_directory.exists())

    def test_only_plain_16_bit_wav_is_played_as_it_is_and_silence_is_skipped_exactly(self):
        with tempfile.TemporaryDirectory(prefix="scene-audio-test-") as directory:
            source = Path(directory).resolve() / "bgm1_짧은 음악.wav"
            sound = array("h", [value for frame in range(44100) for value in (5000 + frame % 100, -5000)])
            write_wav(source, bytes(44100 * 4) + sound.tobytes() + bytes(22050 * 4))
            deep = source.with_name("bgm2_24비트.wav")
            subprocess.run([str(FFMPEG), "-loglevel", "error", "-i", str(source), "-c:a", "pcm_s24le", str(deep)],
                           check=True, creationflags=NO_WINDOW)
            results = queue.Queue()
            preparation = AudioPreparation(lambda *result: results.put(result))
            try:
                self.assertEqual(self.prepare(preparation, results, source)[2], source)
                converted = self.prepare(preparation, results, deep)[2]
                self.assertNotEqual(converted, deep)
                with wave.open(str(converted), "rb") as pcm:
                    self.assertEqual((pcm.getsampwidth(), pcm.getnframes()), (2, 44100 * 5 // 2))
                margin = bytes(220 * 4)
                _path, _rendition, prepared, error = self.prepare(preparation, results, source, Rendition(skip_silence=True))
                self.assertEqual(error, "")
                with wave.open(str(prepared), "rb") as pcm:
                    self.assertEqual(pcm.readframes(pcm.getnframes()), margin + sound.tobytes() + margin)
            finally:
                preparation.close()
                preparation._worker.join(timeout=5)
            self.assertFalse(preparation._directory.exists())
            self.assertTrue(source.is_file())


def write_wav(path, data, channels=2, rate=44100):
    with wave.open(str(path), "wb") as output:
        output.setnchannels(channels)
        output.setsampwidth(2)
        output.setframerate(rate)
        output.writeframes(data)


class StreamTests(QtCase):
    """What reaches the device, without one."""

    def stream(self, frames, **options):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        path = Path(temporary.name) / "cue.wav"
        write_wav(path, array("h", range(frames)).tobytes(), channels=1)
        pcm = PcmFile(path)
        self.addCleanup(pcm.close)
        return scene_player._Stream(pcm, options.get("start", 0), options.get("end", frames), options.get("loop", False))

    def test_a_loop_continues_without_a_single_frame_between_and_reports_one_pass(self):
        stream = self.stream(100, start=90, loop=True)
        heard = array("h", stream.readData(2 * 230))
        self.assertEqual(heard.tolist(), [*range(90, 100), *range(100), *range(100), *range(20)])
        self.assertEqual([stream.source_frame(n) for n in (0, 9, 10, 109, 110, 229)], [90, 99, 0, 99, 0, 19])
        stream.loop = False
        self.assertEqual(len(stream.readData(2 * 500)), 2 * 80)  # Finishes the pass that is sounding.
        self.assertEqual((stream.readData(100), stream.bytesAvailable()), (b"", 0))

    def test_a_part_ends_exactly(self):
        stream = self.stream(100, start=10, end=25)
        self.assertEqual(array("h", stream.readData(2 * 90)).tolist(), list(range(10, 25)))
        self.assertEqual(stream.source_frame(999), 25)


@unittest.skipIf(QMediaDevices.defaultAudioOutput().isNull(), "A sound output is required")
class DeviceTests(QtCase):
    """The real player with silent sound."""

    def setUp(self):
        super().setUp()
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name) / "조용한 음원.wav"
        write_wav(self.path, bytes(44100 * 4 * 3 // 5))
        self.player = PcmPlayer()
        self.addCleanup(self.player.close)

    def test_playback_pauses_loops_ends_and_releases_its_file(self):
        player = self.player
        player.open(self.path)
        self.assertAlmostEqual(player.duration, .6)
        player.play()
        self.wait(lambda: player.position() > .1)
        player.pause()
        self.wait(lambda: True)
        time.sleep(.1)
        paused = player.position()
        time.sleep(.15)
        self.assertEqual((player.position(), player.mode()), (paused, "paused"))
        player.loop = True
        player.play()
        self.wait(lambda: player.position() > paused + .1)
        self.wait(lambda: player.position() < paused)  # Around the end, still playing.
        self.assertEqual(player.mode(), "playing")
        player.loop = False
        self.wait(lambda: player.mode() == "stopped")
        self.assertAlmostEqual(player.position(), .6, places=3)
        player.seek(.1)
        player.play(until=.3)
        self.wait(lambda: player.mode() == "stopped")
        self.assertAlmostEqual(player.position(), .3, places=3)
        player.seek(0, playing=True)
        player.close()
        self.path.unlink()  # Windows refuses this while anything holds the file.
        self.assertEqual((player.position(), player.mode()), (0, "stopped"))


class NoDeviceTests(unittest.TestCase):
    def test_missing_output_is_explained(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(scene_player, "QMediaDevices") as devices:
            devices.defaultAudioOutput.return_value.isNull.return_value = True
            path = Path(directory) / "a.wav"
            write_wav(path, bytes(400))
            player = PcmPlayer()
            player.open(path)
            with self.assertRaisesRegex(AppError, "출력 장치"):
                player.play()
            player.close()
            with self.assertRaisesRegex(AppError, "찾을 수 없습니다"):
                player.open(path.with_name("missing.wav"))


if __name__ == "__main__":
    unittest.main()
