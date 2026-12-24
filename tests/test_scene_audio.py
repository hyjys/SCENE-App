"""Stage audio cue selection and live transport safety without a sound device."""

from array import array
from pathlib import Path
import gc
import hashlib
import json
import queue
import subprocess
import tempfile
import time
import unittest
from unittest.mock import Mock, patch
import wave

from i18n import set_language
import customtkinter as ctk

from backend import AppError
import scene_cache
from scene_audio import AudioPreparation, AudioTransport, MciPlayer, Rendition, StageAudioFrame, TrackSettings, cue_number, cue_sort_key, format_time, list_media, loop_passes
from ui_theme import prepare_ui
from support import FFMPEG

# Messages are asserted in Korean, whatever language Windows displays.
set_language("ko")


class Scheduler:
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


def scheduler_sleep(scheduler):
    def sleep(seconds):
        scheduler.time += seconds
    return sleep


class FakePlayer:
    duration = 120
    passes = 1
    loop = False

    def __init__(self):
        self.path = None
        self.volume = 100
        self.point = 0
        self.state = "stopped"
        self.opened = []
        self.prepared_paths = {}
        self.opened_path = None

    outdated = MciPlayer.outdated

    def open(self, path):
        self.path = path
        self.opened_path = self.prepared_paths.get(path, path)
        self.opened.append(path)
        self.point = 0

    def play(self):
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
        frame = object.__new__(StageAudioFrame)
        frame.tracks = [Path("bgm1_first.mp3"), Path("bgm1_video.mp4"), Path("bgm2.5_second.mp3")]
        self.assertEqual(frame._resolve_target("02.50"), frame.tracks[2])
        self.assertEqual(frame._resolve_target("BGM2.5"), frame.tracks[2])
        self.assertEqual(frame._resolve_target("bgm1_first"), frame.tracks[0])
        with self.assertRaisesRegex(AppError, "여러 개"):
            frame._resolve_target("1")
        with self.assertRaisesRegex(AppError, "찾을 수 없습니다"):
            frame._resolve_target("99")

    def test_sfx_targets_and_a_cue_converted_to_mp3_are_found(self):
        frame = object.__new__(StageAudioFrame)
        frame.folder = None
        frame.tracks = [Path("bgm3_a.mp3"), Path("sfx3_b.mp3"), Path("sfx7_c.mp3")]
        self.assertEqual(frame._resolve_target("3"), frame.tracks[0])
        self.assertEqual(frame._resolve_target("SFX 3"), frame.tracks[1])
        self.assertEqual(frame._resolve_target("7"), frame.tracks[2])
        # Scripts written before the conversion name the old WAV file.
        self.assertEqual(frame._resolve_target("sfx3_b.wav"), frame.tracks[1])
        with self.assertRaisesRegex(AppError, "찾을 수 없습니다"):
            frame._resolve_target("bgm7")

    def test_time_format_handles_long_cues(self):
        self.assertEqual(format_time(199.8), "3:19")
        self.assertEqual(format_time(3601), "60:01")


class TransportTests(unittest.TestCase):
    def setUp(self):
        self.scheduler = Scheduler()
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
        self.player.prepared_paths[self.path] = Path("cache_100.wav")
        self.transport.play(self.path)
        self.player.prepared_paths[self.path] = Path("cache_300.wav")
        self.transport.play(self.path)  # Never interrupts what the audience is hearing.
        self.assertEqual(self.player.opened_path, Path("cache_100.wav"))
        self.transport.stop()
        self.transport.play(self.path)
        self.assertEqual(self.player.opened_path, Path("cache_300.wav"))
        self.transport.stop()
        self.transport.play(self.path)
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

    def looping_player(self, passes=1):
        """A player whose position follows the scheduler's clock."""
        scheduler, clock = self.scheduler, lambda: self.scheduler.time

        class Player(FakePlayer):
            duration, started, made = 10, 0, []

            def __init__(self):
                super().__init__()
                Player.made.append(self)

            def play(self):
                if self.state != "playing":
                    self.started = clock() - self.point
                super().play()

            def seek(self, seconds, playing=False):
                super().seek(seconds, playing)
                self.started = clock() - seconds

            def position(self):
                elapsed = clock() - self.started
                if self.state != "playing":
                    return self.point
                return elapsed % self.duration if self.loop or self.passes > 1 else min(self.duration, elapsed)

            def mode(self):
                ended = self.state == "playing" and not self.loop and self.passes == 1 and clock() - self.started >= self.duration
                return "stopped" if ended else self.state

        player = Player()
        player.passes = passes
        self.sleep = patch("scene_audio.time.sleep", side_effect=scheduler_sleep(scheduler))
        self.sleep.start()
        self.addCleanup(self.sleep.stop)
        self.transport.player = player
        return player

    def test_turning_a_loop_off_finishes_the_pass_without_touching_the_sound(self):
        player = self.looping_player(passes=60)
        self.transport.play(self.path, 80, loop=True)
        self.scheduler.advance(34)
        self.assertEqual((self.transport.state, self.scheduler.pending), ("playing", {}))
        self.transport.set_loop(False)
        self.scheduler.advance(5.9)
        self.assertEqual(self.transport.state, "playing")
        self.scheduler.advance(.2)
        self.assertEqual((self.transport.state, player.state), ("stopped", "stopped"))
        self.assertFalse(self.scheduler.pending)

    def test_a_loop_turned_back_on_is_not_stopped_at_the_end_of_the_pass(self):
        self.looping_player(passes=60)
        self.transport.play(self.path, loop=True)
        self.scheduler.advance(3)
        self.transport.set_loop(False)
        self.scheduler.advance(3)
        self.transport.set_loop(True)
        self.scheduler.advance(50)
        self.assertEqual(self.transport.state, "playing")

    def test_looping_a_cue_already_sounding_continues_on_the_seamless_copy(self):
        first = self.looping_player()
        self.transport.play(self.path, 100, loop=False)
        self.scheduler.advance(4)
        self.transport.set_loop(True)
        self.assertTrue(self.transport.needs_seamless_copy)
        self.transport.hand_over(Path("copy.wav"))
        self.transport.hand_over(Path("copy.wav"))  # A second request changes nothing.
        self.transport.set_volume(35)
        self.scheduler.advance(5.9)
        self.assertIs(self.transport.player, first)
        self.scheduler.advance(.2)
        second = self.transport.player
        self.assertIsNot(second, first)
        self.assertEqual((first.path, second.opened_path, second.volume, second.loop), (None, Path("copy.wav"), 35, True))
        self.assertAlmostEqual(second.position(), .1, delta=.02)
        self.assertEqual(len(type(first).made), 2)
        self.assertFalse(self.scheduler.pending)

    def test_stopping_or_unlooping_releases_the_waiting_copy(self):
        for finish in (self.transport_stop, lambda: self.transport.set_loop(False), self.transport.close):
            first = self.looping_player()
            self.transport.play(self.path, loop=True)
            self.transport.hand_over(Path("copy.wav"))
            standby = type(first).made[-1]
            self.assertEqual(standby.path, self.path)
            finish()
            self.assertIsNone(standby.path)
            self.transport.close()

    def transport_stop(self):
        self.transport.stop()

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


class FrameCueTests(unittest.TestCase):
    def setUp(self):
        self.frame = object.__new__(StageAudioFrame)
        self.frame.defaults = TrackSettings()
        self.frame.overrides = {}
        self.frame.selected = None
        self.frame._video_active = False
        self.frame._video_path = None
        self.frame._pending = None
        self.frame._effects, self.frame._pending_effects = {}, {}
        self.frame._closed = False
        self.frame._error = Mock()
        self.frame.after = Mock()
        self.frame._select = Mock()
        self.frame._refresh_transport = Mock()
        self.frame.folder_var = Mock()
        self.frame.folder = Path("show")
        self.first = Path("bgm1_first.mp3").resolve()
        self.second = Path("bgm2_second.mp3").resolve()
        self.video = Path("bgm3_video.mp4").resolve()
        self.frame.tracks = [self.first, self.second, self.video]
        self.frame._preparation = Mock()
        self.frame._preparation.cached.side_effect = lambda path, amplification=100: path
        self.frame.on_video = Mock()
        self.frame.on_video_action = Mock()
        self.player = FakePlayer()
        self.scheduler = Scheduler()
        self.frame.transport = AudioTransport(self.scheduler, self.player, clock=lambda: self.scheduler.time)

    def test_pause_on_unrelated_row_does_not_pause_live_cue(self):
        self.frame.execute_cue("play", "1")
        with self.assertRaisesRegex(AppError, "현재 재생"):
            self.frame.execute_cue("pause", "2")
        self.assertEqual(self.player.state, "playing")
        self.assertEqual(self.player.path, self.first)

    def test_volume_and_seek_cues_validate_values_and_duration(self):
        self.frame.execute_cue("play", "1")
        self.frame.execute_cue("volume", "1", 42)
        self.frame.execute_cue("seek", "1", 25)
        self.assertEqual(self.player.volume, 42)
        self.assertEqual(self.player.point, 25)
        for action, value in (("volume", 101), ("seek", 121), ("seek", True), ("seek", float("nan"))):
            with self.subTest(action=action, value=value), self.assertRaises(AppError):
                self.frame.execute_cue(action, "1", value)

    def test_pending_play_is_canceled_by_stop_on_current_transport(self):
        self.frame.execute_cue("play", "1")
        self.frame._preparation.cached.side_effect = lambda path, amplification=100: None
        self.frame.execute_cue("play", "2")
        self.assertEqual(self.frame._pending[1], self.second)
        self.assertEqual(self.player.path, self.first)
        self.frame.execute_cue("stop")
        self.assertIsNone(self.frame._pending)
        self.assertEqual(self.player.state, "stopped")

    def test_new_go_replaces_pending_audio_and_video_controls_forward_value(self):
        self.frame._preparation.cached.side_effect = lambda path, amplification=100: None
        self.frame.execute_cue("play", "1")
        self.frame.execute_cue("play", "2")
        self.assertEqual(self.frame._pending[1], self.second)
        self.frame.execute_cue("play", "3")
        self.assertIsNone(self.frame._pending)
        self.frame.on_video.assert_called_once_with(self.video)
        self.frame.execute_cue("volume", "3", 40)
        self.frame.on_video_action.assert_called_with("volume", self.video, 40)
        self.frame.execute_cue("seek", "3", 20)
        self.frame.on_video_action.assert_called_with("seek", self.video, 20)

    def test_stop_all_is_safe_idle_and_cancels_pending_and_active_video(self):
        self.frame.stop_all()
        self.frame.execute_cue("play", "3")
        self.frame._pending = ("play", self.first, None)
        self.frame.stop_all()
        self.assertIsNone(self.frame._pending)
        self.assertFalse(self.frame._video_active)
        self.frame.on_video_action.assert_called_with("stop", self.video, None)

    def test_play_on_same_active_video_resumes_without_reopening(self):
        self.frame.execute_cue("play", "3")
        self.frame.execute_cue("pause", "3")
        self.frame.execute_cue("play", "3")
        self.frame.on_video.assert_called_once_with(self.video)
        self.frame.on_video_action.assert_called_with("play", self.video, None)


class EffectTests(FrameCueTests):
    """SFX sound over the main cue. Inherits the rules that must hold for BGM."""

    def setUp(self):
        super().setUp()
        self.door = Path("sfx1_문.mp3").resolve()
        self.thunder = Path("sfx2_천둥.mp3").resolve()
        self.frame.tracks += [self.door, self.thunder]
        self.players = []

        def new_effect():
            self.players.append(FakePlayer())
            return AudioTransport(self.scheduler, self.players[-1], clock=lambda: self.scheduler.time)

        self.frame._new_effect = new_effect

    def test_effects_overlap_each_other_and_leave_bgm_alone(self):
        self.frame.execute_cue("play", "1")
        self.frame.execute_cue("volume", "1", 60)
        self.frame.execute_cue("play", "sfx1")
        self.frame.execute_cue("play", "sfx2")
        self.assertEqual([p.state for p in (self.player, *self.players)], ["playing"] * 3)
        self.assertEqual((self.player.path, self.player.volume), (self.first, 60))
        self.frame.execute_cue("volume", "sfx2", 20)
        self.frame.execute_cue("stop", "sfx1")
        self.assertEqual(list(self.frame._effects), [self.thunder])
        self.assertIsNone(self.players[0].path)  # Its device and file are released.
        self.assertEqual((self.player.state, self.player.volume, self.players[1].volume), ("playing", 60, 20))
        # Changing the main cue does not cut an effect, and an untargeted stop means the main cue.
        self.frame.execute_cue("play", "2")
        self.frame.execute_cue("stop")
        self.assertEqual((self.player.state, self.players[1].state), ("stopped", "playing"))

    def test_an_effect_restarts_when_pressed_again_but_resumes_after_pause(self):
        self.frame.execute_cue("play", "sfx1")
        self.players[0].point = 7
        self.frame.execute_cue("play", "sfx1")
        self.assertEqual((len(self.players), self.players[0].point), (1, 0))
        self.players[0].point = 7
        self.frame.execute_cue("volume", "sfx1", 30)
        self.frame.execute_cue("pause", "sfx1")
        self.frame.execute_cue("play", "sfx1")
        self.assertEqual((self.players[0].point, self.players[0].volume, self.players[0].state), (7, 30, "playing"))

    def test_effect_fades_run_independently_and_end_by_releasing_the_device(self):
        self.frame.execute_cue("play", "1")
        self.frame.execute_cue("fade_out", "1")
        self.frame.execute_cue("play", "sfx1")
        self.frame.execute_cue("fade_out", "sfx1")
        self.scheduler.advance(1.5)
        self.assertAlmostEqual(self.player.volume, 50, delta=2)
        self.assertAlmostEqual(self.players[0].volume, 50, delta=2)
        self.scheduler.advance(2)
        self.frame._poll_effects()
        self.assertEqual(self.frame._effects, {})
        self.assertIsNone(self.players[0].path)

    def test_an_effect_that_ends_by_itself_is_dropped_and_a_broken_one_reports_once(self):
        self.frame.execute_cue("play", "sfx1")
        self.frame.execute_cue("play", "sfx2")
        self.players[0].state = "stopped"
        self.players[1].mode = Mock(side_effect=AppError("장치 오류"))
        self.frame._poll_effects()
        self.frame._poll_effects()
        self.assertEqual(self.frame._effects, {})
        self.frame._error.assert_called_once()

    def test_waiting_effects_and_waiting_bgm_do_not_cancel_each_other(self):
        self.frame._preparation.cached.side_effect = lambda path, amplification=100: None
        self.frame._preparation.events = queue.Queue()
        for target in ("1", "sfx1", "sfx2"):
            self.frame.execute_cue("play", target)
        self.assertEqual(self.frame._pending[1], self.first)
        self.assertEqual(set(self.frame._pending_effects), {self.door, self.thunder})
        self.frame.execute_cue("stop", "sfx2")
        self.assertEqual(set(self.frame._pending_effects), {self.door})
        self.frame._preparation.cached.side_effect = lambda path, amplification=100: path
        for path in (self.door, self.first, self.thunder):
            self.frame._preparation.events.put((path, Rendition(), path, ""))
        self.frame._drain_preparation()
        self.assertEqual((self.player.state, self.players[0].state, len(self.players)), ("playing", "playing", 1))

    def test_controls_of_a_silent_effect_are_refused_and_a_failed_open_leaves_nothing(self):
        with self.assertRaisesRegex(AppError, "현재 재생"):
            self.frame.execute_cue("fade_out", "sfx1")
        with patch.object(FakePlayer, "open", side_effect=AppError("열기 실패")), self.assertRaisesRegex(AppError, "열기 실패"):
            self.frame.execute_cue("play", "sfx1")
        self.assertEqual(self.frame._effects, {})
        with patch.object(FakePlayer, "set_volume", side_effect=AppError("볼륨 실패")), self.assertRaisesRegex(AppError, "볼륨 실패"):
            self.frame.execute_cue("play", "sfx1")
        self.assertEqual(self.frame._effects, {})
        self.assertIsNone(self.players[-1].path)  # Opened, then released again.

    def test_retagging_keeps_controls_on_the_sound_already_playing(self):
        self.frame.execute_cue("play", "1")
        self.frame.overrides = {self.first.name: {"category": "sfx"}}
        self.frame.folder = self.first.parent
        self.frame.execute_cue("pause", "1")
        self.assertEqual(self.player.state, "paused")
        self.frame.execute_cue("stop", "1")
        self.frame.execute_cue("play", "1")
        self.assertEqual(list(self.frame._effects), [self.first])

    def test_stop_all_silences_effects_and_video_does_not(self):
        self.frame.execute_cue("play", "sfx1")
        self.frame.execute_cue("play", "3")
        self.assertEqual(self.players[0].state, "playing")
        self.frame.stop_all()
        self.assertEqual(self.frame._effects, {})
        self.assertIsNone(self.players[0].path)


class FolderFrameTests(unittest.TestCase):
    """Exercise real Tk group controls without opening audio devices or workers."""

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.folder = Path(self.temporary.name).resolve()
        self.addCleanup(self.temporary.cleanup)
        prepare_ui()
        self.root = ctk.CTk()
        self.root.withdraw()
        self.errors = []
        self.root.report_callback_exception = lambda *error: self.errors.append(error)
        preparation = Mock(events=queue.Queue())
        preparation.cached.side_effect = lambda path, amplification=100: path
        self.preparation_patch = patch("scene_audio.AudioPreparation", return_value=preparation)
        self.preparation_patch.start()
        self.addCleanup(self.preparation_patch.stop)
        self.frame = StageAudioFrame(self.root, {})
        self.frame.pack(fill="both", expand=True)
        self.frame.transport = AudioTransport(self.frame, FakePlayer(), on_change=self.frame._refresh_transport)
        self.frame._new_effect = lambda: AudioTransport(self.frame, FakePlayer(), on_change=self.frame._refresh_effects)
        self.addCleanup(self._cleanup)

    def _cleanup(self):
        self.frame.destroy()
        for timer in self.root.tk.call("after", "info"):
            self.root.tk.call("after", "cancel", timer)
        self.root.destroy()
        del self.frame, self.root
        # Tk font finalizers must run on the thread that owns the interpreter.
        gc.collect()
        self.assertEqual(self.errors, [])

    def make_file(self, name):
        path = self.folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()
        return path

    def test_root_rows_precede_sorted_collapsible_folders_with_nested_only_groups(self):
        root_cue = self.make_file("bgm10_main.wav")
        nested = self.make_file("오프닝/효과음/bgm1_nested.wav")
        curtain = self.make_file("커튼콜/bgm0_end.wav")
        english = self.make_file("alpha/bgm0_first.wav")
        (self.folder / "empty").mkdir()
        self.frame.load_folder(self.folder)
        self.assertEqual(self.frame.tracks, [root_cue, english, nested, curtain])
        groups = self.frame._folder_groups
        self.assertEqual([path.relative_to(self.folder).as_posix() for path in groups],
                         ["alpha", "오프닝", "오프닝/효과음", "커튼콜"])
        root_row = int(self.frame._rows[root_cue].grid_info()["row"])
        headers = [groups[self.folder / name][0] for name in ("alpha", "오프닝", "커튼콜")]
        self.assertTrue(all(int(header.grid_info()["row"]) > root_row for header in headers))
        self.assertEqual([int(header.grid_info()["row"]) for header in headers], [1, 3, 5])
        header, body = groups[self.folder / "오프닝"]
        self.assertFalse(body.grid_info())
        self.assertTrue(header.cget("text").startswith("▶"))
        header.invoke()
        self.assertTrue(body.grid_info())
        self.assertTrue(header.cget("text").startswith("▼"))
        header.invoke()
        self.assertFalse(body.grid_info())

    def test_tags_color_rows_and_survive_volume_settings(self):
        path, plain = self.make_file("bgm1_오프닝.wav"), self.make_file("관객 입장.wav")
        effect = self.make_file("효과음/bgm2_문.wav")
        self.frame.load_folder(self.folder)
        categories = lambda: [self.frame._badges[p].category for p in (path, plain, effect)]
        self.assertEqual(categories(), ["bgm", None, "sfx"])
        rows = dict(self.frame._rows)
        self.frame._tag([plain], "sfx")
        self.frame._tag_folder(effect.parent, "bgm")
        self.assertEqual(categories(), ["bgm", "sfx", "bgm"])
        self.assertNotEqual(self.frame._rows[plain].cget("fg_color"), self.frame._rows[path].cget("fg_color"))
        self.frame._save_track_settings(plain, {"default_volume": 30})
        self.frame._save_track_settings(plain, None)
        self.assertEqual(json.loads((self.folder / ".scene-audio.json").read_text(encoding="utf-8")),
                         {plain.name: {"category": "sfx"}})
        self.frame._reload()
        self.assertEqual(categories(), ["bgm", "sfx", "bgm"])
        self.assertEqual(self.frame._rows, rows)  # An unchanged list is not rebuilt.
        self.frame._tag([plain], None)
        self.assertEqual(categories()[1], None)

    def test_dragging_a_video_position_seeks_once(self):
        """Every seek restarts the projector's decoder, so a drag must not queue dozens."""
        video = self.make_file("bgm1_영상.mp4")
        self.frame.load_folder(self.folder)
        self.frame.on_video, self.frame.on_video_action = Mock(), Mock()
        self.frame._run("play", video)
        self.frame.VIDEO_SEEK_DELAY = 20
        for value in range(1, 30):
            self.frame._seek(value)
        self.assertEqual(self.frame.on_video_action.call_count, 0)
        deadline = time.monotonic() + 2
        while not self.frame.on_video_action.call_count and time.monotonic() < deadline:
            self.root.update()
        self.frame.on_video_action.assert_called_once_with("seek", video, 29)

    def test_playing_a_hidden_nested_cue_reveals_it_and_collapse_does_not_stop_it(self):
        nested = self.make_file("오프닝/효과음/bgm1_start.wav")
        self.frame.load_folder(self.folder)
        self.frame._tag([nested], "bgm")
        self.frame.execute_cue("play", "오프닝/효과음/bgm1_start.wav")
        self.assertEqual(self.frame.transport.player.path, nested)
        self.assertEqual(self.frame.selected, nested)
        for directory in (nested.parent.parent, nested.parent):
            self.assertTrue(self.frame._folder_groups[directory][1].grid_info())
        self.frame._folder_groups[nested.parent.parent][0].invoke()
        self.assertFalse(self.frame._folder_groups[nested.parent.parent][1].grid_info())
        self.assertEqual(self.frame.transport.state, "playing")
        self.frame._reload()
        self.assertEqual(self.frame.transport.state, "playing")
        self.assertNotIn(nested.parent.parent, self.frame._expanded_folders)
        self.assertIn(nested.parent, self.frame._expanded_folders)

    def test_relative_targets_disambiguate_duplicate_names_and_bgm_numbers(self):
        main = self.make_file("bgm1_same.wav")
        opening = self.make_file("오프닝/bgm1_same.wav")
        self.frame.load_folder(self.folder)
        for target in ("1", "bgm1_same", "bgm1_same.wav"):
            with self.subTest(target=target), self.assertRaisesRegex(AppError, "여러 개"):
                self.frame._resolve_target(target)
        self.assertEqual(self.frame._resolve_target("오프닝\\bgm1_same.wav"), opening)
        self.assertEqual(self.frame._resolve_target("오프닝/bgm1_same"), opening)
        self.assertEqual(self.frame._resolve_target("./bgm1_same.wav"), main)

    def test_loop_is_remembered_beside_other_settings_and_shown_in_both_lists(self):
        path, video = self.make_file("bgm1_a.wav"), self.make_file("bgm2_b.mp4")
        self.frame.load_folder(self.folder)
        self.frame.show_order(True)
        self.assertNotIn(video, self.frame._loop_buttons)
        self.assertEqual(len(self.frame._loop_buttons[path]), 2)
        saved = lambda: json.loads((self.folder / ".scene-audio.json").read_text(encoding="utf-8"))
        colors = lambda: {control.cget("fg_color") for control in self.frame._loop_buttons[path]}
        off = colors()
        self.frame._toggle_loop(path)
        self.assertEqual(saved(), {path.name: {"loop": True}})
        self.assertEqual(len(colors()), 1)
        self.assertNotEqual(colors(), off)
        self.frame._save_track_settings(path, {"default_volume": 30})
        self.assertTrue(saved()[path.name]["loop"])
        self.frame._save_track_settings(path, None)  # Volume defaults are a separate choice.
        self.assertEqual(saved(), {path.name: {"loop": True}})
        self.frame._run("play", path)
        self.assertTrue(self.frame.transport.loop)
        self.frame._toggle_current_loop()  # Applies to the cue that is sounding.
        self.assertFalse(self.frame.transport.loop)
        self.assertEqual((saved(), colors(), self.frame.transport.state), ({}, off, "playing"))

    def test_silence_skipping_follows_the_app_until_a_cue_has_its_own_choice(self):
        first, second = self.make_file("bgm1_a.mp3"), self.make_file("bgm2_b.mp3")
        self.frame.load_folder(self.folder)
        self.frame._save_track_settings(first, {"default_volume": 40})
        self.frame._save_track_settings(second, {"skip_silence": False})
        self.frame._preparation.request.reset_mock()
        self.frame.update_settings({"skip_silence": True})
        self.assertEqual([self.frame._rendition(path).skip_silence for path in (first, second)], [True, False])
        self.assertEqual([call.args[1].skip_silence for call in self.frame._preparation.request.call_args_list], [True, False])
        self.frame._save_track_settings(second, None)
        self.assertTrue(self.frame.track_settings(second).skip_silence)

    def test_same_named_tracks_retain_and_save_their_own_directory_settings(self):
        main = self.make_file("bgm1_same.wav")
        opening = self.make_file("오프닝/bgm1_same.wav")
        curtain = self.make_file("커튼콜/bgm1_same.wav")
        for path, volume in ((main, 20), (opening, 40), (curtain, 60)):
            (path.parent / ".scene-audio.json").write_text(
                json.dumps({path.name: {"default_volume": volume}}), encoding="utf-8")
        self.frame.load_folder(self.folder)
        self.assertEqual([self.frame.track_settings(path).default_volume for path in (main, opening, curtain)],
                         [20, 40, 60])
        self.frame._save_track_settings(opening, {"default_volume": 45})
        self.assertEqual(self.frame.track_settings(opening).default_volume, 45)
        saved = json.loads((opening.parent / ".scene-audio.json").read_text(encoding="utf-8"))
        self.assertEqual(set(saved), {opening.name})
        self.assertEqual(saved[opening.name]["default_volume"], 45)
        self.frame.load_folder(self.folder)
        self.assertEqual([self.frame.track_settings(path).default_volume for path in (main, opening, curtain)],
                         [20, 45, 60])
        self.frame._save_track_settings(opening, None)
        self.frame.load_folder(self.folder)
        self.assertEqual([self.frame.track_settings(path).default_volume for path in (main, opening, curtain)],
                         [20, 100, 60])

    def order_names(self):
        return [entry.key for entry in self.frame.order.entries]

    def saved_order(self):
        return json.loads((self.folder / ".scene-order.json").read_text(encoding="utf-8"))["cues"]

    def test_script_order_follows_numbers_until_changed_and_then_survives_reopening(self):
        for name in ("bgm1_a.wav", "bgm2_b.wav", "커튼콜/sfx1_c.wav"):
            self.make_file(name)
        self.frame.load_folder(self.folder)
        order = self.frame.order
        self.assertFalse(order.active)
        self.frame.show_order(True)
        self.assertFalse(self.frame.list_frame.grid_info())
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
        self.assertEqual([entry.handle.cget("text") for entry in order.entries], ["≡ 1", "≡ 2", "≡ 3", "≡ 4"])
        self.assertEqual([int(entry.row.grid_info()["row"]) for entry in order.entries], [0, 1, 2, 3])
        self.assertEqual([p.name for p in self.frame.tracks], ["bgm1_a.wav", "bgm2_b.wav", "sfx1_c.wav"])
        rows = [entry.row for entry in order.entries]
        self.make_file("bgm9_new.wav")
        self.frame._reload()
        self.assertEqual([entry.row for entry in order.entries], rows)  # Reloading keeps rows and view.
        self.assertTrue(order.active)
        other = self.folder / "커튼콜"
        self.frame.load_folder(other)
        self.assertFalse(order.active)
        self.frame.load_folder(self.folder)
        self.assertTrue(order.active)
        self.assertEqual(self.order_names(), expected)

    def test_removing_and_refilling_the_order_never_touches_files(self):
        files = [self.make_file("bgm1_a.wav"), self.make_file("bgm2_b.wav")]
        self.frame.load_folder(self.folder)
        self.frame.show_order(True)
        order = self.frame.order
        for _ in range(2):
            order.select(order.entries[0])
            order.remove()
        self.assertEqual((self.saved_order(), order.selected), ([], None))
        self.assertEqual(self.frame._entry_tools[0].cget("state"), "disabled")
        self.frame._reload()
        self.assertEqual(order.entries, [])  # An emptied list stays empty.
        order.insert(files[1:])
        self.assertEqual(self.saved_order(), ["bgm2_b.wav"])
        with patch("scene_order.messagebox.askyesno", return_value=False):
            order.replace_all(fill=True)
        self.assertEqual(self.saved_order(), ["bgm2_b.wav"])
        with patch("scene_order.messagebox.askyesno", return_value=True):
            order.replace_all(fill=True)
        self.assertEqual(self.saved_order(), ["bgm1_a.wav", "bgm2_b.wav"])
        self.assertTrue(all(path.is_file() for path in files))

    def test_repeated_entries_select_the_next_use_and_share_tags(self):
        a, b = self.make_file("bgm1_a.wav"), self.make_file("bgm2_b.wav")
        self.frame.load_folder(self.folder)
        self.frame.show_order(True)
        order = self.frame.order
        order.insert([a])  # a, b, a
        order.select(None)
        self.frame.execute_cue("play", "1")
        self.assertIs(order.selected, order.entries[0])
        self.frame.execute_cue("play", "2")
        self.frame.execute_cue("play", "1")
        self.assertIs(order.selected, order.entries[2])
        self.frame._run("play", a, order.entries[0])
        self.assertIs(order.selected, order.entries[0])
        self.frame._tag([a], "sfx")
        self.assertEqual([entry.badge.category for entry in order.entries], ["sfx", "bgm", "sfx"])
        self.frame.show_order(False)
        self.assertEqual(self.frame._badges[a].category, "sfx")

    def test_order_follows_a_converted_file_and_keeps_the_place_of_a_missing_one(self):
        a, b = self.make_file("bgm1_a.wav"), self.make_file("bgm2_b.mp3")
        self.frame.load_folder(self.folder)
        self.frame.show_order(True)
        self.frame.order.insert([a])
        a.rename(a.with_suffix(".mp3"))
        b.rename(self.folder / "보관.txt")
        self.frame._reload()
        self.assertEqual([entry.path and entry.path.name for entry in self.frame.order.entries],
                         ["bgm1_a.mp3", None, "bgm1_a.mp3"])
        self.frame.order.move(self.frame.order.entries[2], 1)
        self.assertEqual(self.saved_order(), ["bgm1_a.mp3", "bgm1_a.mp3", "bgm2_b.mp3"])
        (self.folder / "보관.txt").rename(b)
        self.frame._reload()
        self.assertEqual(self.frame.order.entries[2].path, b)

    def test_damaged_order_file_is_reported_and_backed_up_before_saving(self):
        self.make_file("bgm1_a.wav")
        damaged = self.folder / ".scene-order.json"
        damaged.write_text('{"version": 9}', encoding="utf-8")
        self.frame.on_error = Mock()
        self.frame.load_folder(self.folder)
        self.assertIn("대본순 목록을 읽을 수 없어", self.frame.on_error.call_args.args[0])
        self.assertEqual(self.order_names(), ["bgm1_a.wav"])
        self.frame.show_order(True)
        self.frame.order.select(self.frame.order.entries[0])
        self.frame.order.duplicate()
        self.assertEqual(self.saved_order(), ["bgm1_a.wav"] * 2)
        backups = list(self.folder.glob(".scene-order.json.backup-*"))
        self.assertEqual([path.read_text(encoding="utf-8") for path in backups], ['{"version": 9}'])

    def test_dragging_a_number_moves_its_row(self):
        for name in ("bgm1_a.wav", "bgm2_b.wav", "bgm3_c.wav"):
            self.make_file(name)
        self.root.geometry("620x700")
        self.root.deiconify()
        self.frame.load_folder(self.folder)
        self.frame.show_order(True)
        self.root.update()
        order = self.frame.order
        at = lambda entry, part: Mock(y_root=round(entry.row.winfo_rooty() + entry.row.winfo_height() * part))
        first, _second, third = order.entries
        order._drag_start(at(first, .5), first)
        order._drag_end(at(first, .5))
        self.assertFalse(order.customized)  # A click on the number only selects.
        order._drag_start(at(first, .5), first)
        order._drag_move(at(third, .8))
        self.assertTrue(order._marker.winfo_manager())
        order._drag_end(at(third, .8))
        self.assertEqual(self.order_names(), ["bgm2_b.wav", "bgm3_c.wav", "bgm1_a.wav"])
        self.assertFalse(order._marker.winfo_manager())
        self.root.update()
        order._drag_start(at(first, .5), first)
        order._drag_move(at(third, .2))
        order._drag_end(at(third, .2))
        self.assertEqual(self.order_names(), ["bgm2_b.wav", "bgm1_a.wav", "bgm3_c.wav"])

    def test_invalid_subfolder_settings_leave_the_loaded_show_unchanged(self):
        main = self.make_file("bgm1_main.wav")
        self.frame.load_folder(self.folder)
        opening = self.make_file("오프닝/bgm2_start.wav")
        (opening.parent / ".scene-audio.json").write_text('{"bgm2_start.wav": {"default_volume": 101}}', encoding="utf-8")
        with self.assertRaisesRegex(AppError, "음원별 설정 파일"):
            self.frame.load_folder(self.folder)
        self.assertEqual(self.frame.tracks, [main])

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
        self.frame.load_folder(playing.parent)
        self.frame.execute_cue("play", playing.name)
        self.frame.load_folder(same_b.parent)
        self.assertIsNone(self.frame.selected)
        self.assertEqual(self.frame.transport.path, playing)
        self.assertEqual(self.frame.track_settings(playing).default_volume, 23)
        self.assertEqual(self.frame.track_settings(same_b).default_volume, 61)
        with patch.object(self.frame, "_settings_dialog") as dialog:
            self.frame._settings_selected()
        dialog.assert_called_once_with(playing)
        current_bytes = current_file.read_bytes()
        current_overrides = dict(self.frame.overrides)

        self.frame._save_track_settings(playing, {"default_volume": 45})
        saved_source = json.loads(source_file.read_text(encoding="utf-8"))
        self.assertEqual(set(saved_source), {playing.name, other_a.name})
        self.assertEqual(saved_source[other_a.name], source_settings[other_a.name])
        self.assertEqual(saved_source[playing.name]["default_volume"], 45)
        self.assertEqual(self.frame.track_settings(playing).default_volume, 45)
        self.assertEqual(current_file.read_bytes(), current_bytes)
        self.assertEqual(self.frame.overrides, current_overrides)

        self.frame._save_track_settings(playing, None)
        self.assertEqual(json.loads(source_file.read_text(encoding="utf-8")), {other_a.name: source_settings[other_a.name]})
        self.assertEqual(self.frame.track_settings(playing).default_volume, self.frame.defaults.default_volume)
        self.assertEqual(current_file.read_bytes(), current_bytes)
        self.assertEqual(self.frame.overrides, current_overrides)
        self.assertEqual(self.frame.track_settings(same_b).default_volume, 61)
        self.assertEqual(self.frame.transport.state, "playing")

    def test_saving_track_settings_merges_with_new_entries_on_disk(self):
        main = self.make_file("bgm1_main.wav")
        other = self.make_file("bgm2_other.wav")
        self.frame.load_folder(self.folder)
        destination = self.folder / ".scene-audio.json"
        destination.write_text(json.dumps({other.name: {"default_volume": 39}}), encoding="utf-8")
        self.frame._save_track_settings(main, {"default_volume": 17})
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
            with patch.object(scene_cache, "_process_running", side_effect=lambda pid: pid == 4):
                scene_cache.clear_abandoned(parent)
            self.assertEqual([p.name for p in kept.parent.iterdir()], [kept.name])
            self.assertTrue((parent / "sceneapp-audio-4-running" / wav).exists())
            self.assertTrue((parent / "other-999999-old" / wav).exists())

    def test_vbr_mp3_decodes_to_exact_pcm_timeline_preserving_source_and_cleans_cache(self):
        with tempfile.TemporaryDirectory(prefix="scene-audio-test-") as directory:
            folder = Path(directory)
            source_wav, source_mp3 = folder / "original.wav", folder / "bgm1_VBR.mp3"
            with wave.open(str(source_wav), "wb") as output:
                output.setnchannels(1)
                output.setsampwidth(2)
                output.setframerate(44100)
                output.writeframes(b"\0\0" * 44100 * 2)
            subprocess.run([str(FFMPEG), "-hide_banner", "-loglevel", "error", "-i", str(source_wav),
                            "-c:a", "libmp3lame", "-q:a", "2", str(source_mp3)],
                           check=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            original_hash = hashlib.sha256(source_mp3.read_bytes()).digest()
            preparation = AudioPreparation()
            cache_directory = preparation._directory
            try:
                preparation.request(source_mp3, urgent=True)
                path, rendition, decoded, error = preparation.events.get(timeout=5)
                self.assertEqual(rendition, Rendition())
                self.assertEqual(path, source_mp3.resolve())
                self.assertEqual(error, "")
                self.assertEqual(preparation.cached(source_mp3), decoded)
                with wave.open(str(decoded), "rb") as pcm:
                    self.assertEqual(pcm.getnframes() / pcm.getframerate(), 2)
                self.assertEqual(hashlib.sha256(source_mp3.read_bytes()).digest(), original_hash)
                source_mp3.write_bytes(source_mp3.read_bytes() + b"\0")
                self.assertIsNone(preparation.cached(source_mp3), "Changing the source must invalidate cached audio")
            finally:
                preparation.close()
                preparation._worker.join(timeout=3)
            self.assertFalse(cache_directory.exists())

    def test_skipping_silence_and_looping_prepare_exact_pcm(self):
        with tempfile.TemporaryDirectory(prefix="scene-audio-test-") as directory:
            source = Path(directory) / "bgm1_짧은 음악.wav"
            sound = array("h", [value for frame in range(44100) for value in (5000 + frame % 100, -5000)])
            with wave.open(str(source), "wb") as output:
                output.setnchannels(2)
                output.setsampwidth(2)
                output.setframerate(44100)
                output.writeframes(bytes(44100 * 4) + sound.tobytes() + bytes(22050 * 4))
            preparation = AudioPreparation()
            try:
                margin = 220
                trimmed = bytes(margin * 4) + sound.tobytes() + bytes(margin * 4)
                for rendition in (Rendition(skip_silence=True), Rendition(skip_silence=True, loop=True)):
                    preparation.request(source, rendition)
                    _path, _rendition, prepared, error = preparation.events.get(timeout=20)
                    self.assertEqual(error, "")
                    passes = loop_passes(prepared)
                    with wave.open(str(prepared), "rb") as pcm:
                        self.assertEqual(pcm.getnframes(), passes * len(trimmed) // 4)
                        self.assertEqual(pcm.readframes(len(trimmed) // 4), trimmed)
                        if rendition.loop:  # The next pass follows without a single frame between.
                            self.assertGreaterEqual(pcm.getnframes(), 600 * 44100)
                            self.assertEqual(pcm.readframes(len(trimmed) // 4), trimmed)
                    self.assertEqual(rendition.loop, passes > 1)
                self.assertEqual(preparation.cached(source), source.resolve())
            finally:
                preparation.close()
                preparation._worker.join(timeout=5)
            self.assertFalse(preparation._directory.exists())


if __name__ == "__main__":
    unittest.main()
