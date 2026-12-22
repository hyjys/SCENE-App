"""Loudness matching with the bundled FFmpeg: results, rollback and cancellation."""

import json
import math
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from i18n import set_language
from backend import AppError, Cancelled
import scene_library as library
import scene_loudness as loudness
from scene_loudness import Loudness, Track

set_language("ko")
FFMPEG = Path(__file__).resolve().parents[1] / "ffmpeg.exe"


def track(level, peak=-6.0, amplification=100):
    return Track(Path("bgm1_a.mp3"), "bgm", amplification, Loudness(level, peak, 10))


class PlanTests(unittest.TestCase):
    def test_target_is_the_middle_of_measurable_tracks(self):
        tracks = [track(-30), track(-18), track(-16), track(-70, -math.inf), Track(Path("x.mp3"), "bgm")]
        self.assertEqual(loudness.suggested_target(tracks), -18)
        self.assertIsNone(loudness.suggested_target(tracks[3:]))

    def test_close_files_are_left_alone(self):
        self.assertTrue(loudness.plan(track(-18.5), -18).skip)
        self.assertFalse(loudness.plan(track(-18.6), -18).skip)
        self.assertIsNone(loudness.plan(track(-70, -math.inf), -18))

    def test_boost_beyond_the_peak_is_limited_and_bounded(self):
        self.assertFalse(loudness.plan(track(-20, -6), -16).limited)
        limited = loudness.plan(track(-26, -6), -16)
        self.assertTrue(limited.limited)
        self.assertEqual(limited.gain, 10)
        self.assertEqual(loudness.plan(track(-60, -6), -10).gain, 5 + loudness.MAX_LIMITING)


@unittest.skipUnless(FFMPEG.is_file(), "Bundled FFmpeg required")
class MatchingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.source = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.source.cleanup)
        root = Path(cls.source.name)
        tone = "0.5*sin(2*PI*440*t)*(0.4+0.6*exp(-6*mod(t,0.5)))"
        for name, seconds, gain in (("bgm1_큰.mp3", 5, 0), ("bgm2_작은.wav", 5, -16), ("효과음/bgm3_짧은.mp3", .3, -8)):
            (root / name).parent.mkdir(exist_ok=True)
            subprocess.run([str(FFMPEG), "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i",
                            f"aevalsrc='{tone}|{tone}':s=44100:d={seconds}", "-af", f"volume={gain}dB", str(root / name)],
                           check=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.folder = Path(self.temporary.name).resolve() / "공연"
        shutil.copytree(self.source.name, self.folder)
        self.events = []
        self.batch = loudness.BatchRunner(lambda *event: self.events.append(event))
        self.before = self.contents()

    def contents(self):
        return {p.relative_to(self.folder).as_posix(): p.read_bytes() for p in self.folder.rglob("*") if p.is_file()}

    def tracks(self):
        return loudness.analyze([Track(path, "bgm") for path in library.list_media(self.folder)], self.batch)

    def plans(self, target=-20):
        return [loudness.plan(item, target) for item in self.tracks()]

    def test_group_is_matched_in_place_as_vbr2_mp3_and_undone(self):
        settings = self.folder / library.CUE_SETTINGS_FILE
        library.write_track_entry(self.folder / "bgm2_작은.wav", {"amplification": 300, "default_volume": 80})
        self.before = self.contents()
        with patch.object(loudness.backend, "mp3_command", wraps=loudness.backend.mp3_command) as command:
            finished = loudness.match_loudness(self.plans(), -20, self.batch)
        self.assertGreaterEqual(command.call_count, 3)
        self.assertEqual([p.name for p in library.list_media(self.folder)], ["bgm1_큰.mp3", "bgm2_작은.mp3", "bgm3_짧은.mp3"])
        for change, result in finished:
            with self.subTest(name=change.output.name):
                self.assertAlmostEqual(result.loudness.level, -20, delta=loudness.TOLERANCE + .1)
                self.assertLess(result.loudness.peak, 0)
                info = subprocess.run([str(FFMPEG), "-hide_banner", "-i", str(change.output)], capture_output=True,
                                      text=True, encoding="utf-8", creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stderr
                self.assertRegex(info, r"Audio: mp3.*44100 Hz, stereo")
        # The boost is in the file now; other values move to the new name.
        self.assertEqual(json.loads(settings.read_text(encoding="utf-8")), {"bgm2_작은.mp3": {"default_volume": 80}})
        measured = {item.path.name: item.loudness.level for item in self.tracks()}
        self.assertLess(max(measured.values()) - min(measured.values()), 1.2)
        self.assertEqual(loudness.undo([change for change, _track in finished]), [])
        self.assertEqual(self.contents(), self.before)

    def test_short_effect_and_silence_are_measured_sensibly(self):
        measured = {item.path.name: item.loudness for item in self.tracks()}
        self.assertGreater(measured["bgm3_짧은.mp3"].level, -40)  # A single pass reads -70.
        self.assertGreater(len(measured["bgm1_큰.mp3"].shape), 200)
        silent = self.folder / "무음.wav"
        subprocess.run([str(FFMPEG), "-loglevel", "error", "-f", "lavfi", "-i", "anullsrc=d=1", str(silent)], check=True,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        result = loudness.analyze([Track(silent, "sfx")], self.batch)[0]
        self.assertTrue(result.loudness.silent)
        self.assertFalse(result.measurable)

    def test_one_damaged_file_does_not_stop_the_analysis(self):
        (self.folder / "bgm9_손상.mp3").write_bytes(b"not audio")
        results = {item.path.name: item for item in self.tracks()}
        self.assertTrue(results["bgm9_손상.mp3"].error)
        self.assertTrue(results["bgm1_큰.mp3"].measurable)

    def test_failed_encode_leaves_the_folder_untouched(self):
        plans, convert, calls = self.plans(), loudness._convert, []

        def fail_second(item, *args):
            calls.append(item)
            if "작은" in item.track.path.name:
                raise AppError("인코더 오류")
            return convert(item, *args)

        with patch.object(loudness, "_convert", side_effect=fail_second), self.assertRaisesRegex(AppError, "인코더"):
            loudness.match_loudness(plans, -20, self.batch)
        self.assertEqual(self.contents(), self.before)
        self.assertFalse((self.folder / library.BACKUP_FOLDER).exists())

    def test_failure_while_swapping_restores_every_file(self):
        plans, replace, calls = self.plans(), loudness.replace_media, []

        def fail_third(*args, **options):
            calls.append(args)
            if len(calls) == 3:
                raise PermissionError("locked")
            return replace(*args, **options)

        with patch.object(loudness, "replace_media", side_effect=fail_third), self.assertRaisesRegex(AppError, "원래대로"):
            loudness.match_loudness(plans, -20, self.batch)
        self.assertEqual(len(calls), 3)
        self.assertEqual(self.contents(), self.before)

    def test_cancel_stops_encoding_without_changes(self):
        plans = self.plans()

        def cancel(_item, _target, _output, runner):
            self.batch.cancel()
            runner.check_cancelled()

        with patch.object(loudness, "_convert", side_effect=cancel), self.assertRaises(Cancelled):
            loudness.match_loudness(plans, -20, self.batch)
        self.assertEqual(self.contents(), self.before)

    def test_two_files_that_would_share_a_name_are_refused_first(self):
        shutil.copy(self.folder / "bgm1_큰.mp3", self.folder / "bgm2_작은.mp3")
        self.before = self.contents()
        with self.assertRaisesRegex(AppError, "같은 이름"):
            loudness.match_loudness(self.plans(), -20, self.batch)
        self.assertEqual(self.contents(), self.before)


if __name__ == "__main__":
    unittest.main()
