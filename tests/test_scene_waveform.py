"""Sample-exact timeline edits and waveform outlines on a known recording."""

from array import array
from pathlib import Path
import tempfile
import unittest
import wave as wavefile

from i18n import set_language
from backend import AppError, Cancelled, ProcessRunner
import scene_waveform as wave

set_language("ko")


class WaveformTests(unittest.TestCase):
    FRAMES = 2000

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.folder = Path(self.temporary.name)
        # Left counts upward and right downward, so every frame is recognizable.
        self.left = list(range(1, self.FRAMES + 1))
        samples = array("h", [value for frame in self.left for value in (frame, -frame)])
        self.pcm = self.open(samples)
        self.whole = (wave.Segment(0, self.FRAMES),)
        self.runner = ProcessRunner(lambda *_event: None)

    def open(self, samples, channels=2, name="source.wav"):
        path = self.folder / name
        with wavefile.open(str(path), "wb") as output:
            output.setnchannels(channels)
            output.setsampwidth(2)
            output.setframerate(8000)
            output.writeframes(samples.tobytes())
        pcm = wave.PcmFile(path)
        self.addCleanup(pcm.close)
        return pcm

    def render(self, timeline, channel=0):
        path = self.folder / "render.wav"
        wave.write_wav(self.pcm, timeline, path, self.runner)
        with wavefile.open(str(path), "rb") as source:
            self.assertEqual((source.getnchannels(), source.getframerate()), (2, 8000))
            samples = array("h", source.readframes(source.getnframes()))
        return list(samples[channel::2])

    def test_cuts_are_sample_exact_in_both_channels(self):
        cut = wave.delete(self.whole, 100, 300)
        self.assertEqual(self.render(cut), self.left[:100] + self.left[300:])
        self.assertEqual(self.render(cut, 1), [-v for v in self.left[:100] + self.left[300:]])
        self.assertEqual(wave.joins(cut), [100])
        again = wave.delete(cut, 50, 150)
        self.assertEqual(self.render(again), self.left[:50] + self.left[350:])
        self.assertEqual(self.render(wave.crop(again, 10, 60)), self.left[10:50] + self.left[350:360])
        self.assertEqual(self.render(self.whole), self.left)

    def test_silence_keeps_the_length(self):
        muted = wave.silence(self.whole, 500, 700)
        self.assertEqual(self.render(muted), self.left[:500] + [0] * 200 + self.left[700:])

    def test_fades_are_continuous_across_cuts_and_survive_later_edits(self):
        faded = wave.fade(wave.delete(self.whole, 100, 300), 0, 200, 0, 1)
        result = self.render(faded)
        expected = [int(v * i / 200) for i, v in enumerate(self.left[:100] + self.left[300:400])]
        for got, want in zip(result, expected):
            self.assertAlmostEqual(got, want, delta=1)
        self.assertEqual(result[200:], self.left[400:])
        # Deleting inside a fade must keep the ramp of the remaining part.
        self.assertEqual(self.render(wave.delete(faded, 0, 50)), result[50:])

    def test_outline_matches_samples_at_every_zoom(self):
        peaks = wave.build_peaks(self.pcm, self.runner)
        timeline = wave.silence(wave.delete(self.whole, 100, 300), 1000, 1200)
        rendered = self.render(timeline)
        for per_pixel in (1, 7, 40):
            left, right = wave.outline(self.pcm, peaks, timeline, 60, per_pixel, 25)
            for column, (low, high, _rms) in enumerate(left):
                block = rendered[60 + column * per_pixel:60 + (column + 1) * per_pixel]
                self.assertAlmostEqual(low * 32768, min(block), delta=.01)
                self.assertAlmostEqual(high * 32768, max(block), delta=.01)
                self.assertAlmostEqual(right[column][0], -high, places=6)
        overview, _right = wave.outline(self.pcm, peaks, timeline, 0, 300, 100)
        self.assertEqual(len(overview), 6)  # 1800 edited frames; nothing after the end.
        self.assertAlmostEqual(max(high for _low, high, _rms in overview) * 32768, 2000, delta=.01)

    def test_quiet_point_moves_at_most_two_milliseconds(self):
        samples = array("h", [9000] * 1000)
        samples[505] = 0
        samples[700] = 0
        pcm = self.open(samples, 1, "mono.wav")
        whole = (wave.Segment(0, 1000),)
        self.assertEqual(wave.quiet_point(pcm, whole, 500), 505)
        self.assertEqual(wave.quiet_point(pcm, whole, 650), 650)  # Too far to move.
        self.assertEqual((wave.quiet_point(pcm, whole, 0), wave.quiet_point(pcm, whole, 5000)), (0, 1000))

    def test_silent_ends_are_found_through_fades_and_mutes(self):
        whole = wave.silence(wave.silence(self.whole, 0, 700), 1500, 2000)
        margin = 8000 // 200
        self.assertEqual(wave.sounding_range(self.pcm, whole), (700 - margin, 1500 + margin))
        faded = wave.fade(whole, 700, 1500, 0, 1)
        first, last = wave.sounding_range(self.pcm, faded)
        self.assertEqual(last, 1500 + margin)
        self.assertAlmostEqual(first + margin, 700 + 63, delta=2)  # 700 * 63 / 800 passes -55 dB.
        silent = (wave.Segment(0, 500, True),)
        self.assertEqual(wave.sounding_range(self.pcm, silent), (0, 500))
        self.assertEqual(wave.sounding_range(self.pcm, self.whole), (max(0, 57 - margin), 2000))

    def test_repeat_and_insert_keep_everything_else(self):
        self.assertEqual(self.render(wave.repeat(self.whole, 100, 200, 3)), self.left[:200] + self.left[100:200] * 2 + self.left[200:])
        self.assertEqual(self.render(wave.insert(self.whole, 50, (wave.Segment(0, 7, True),))), self.left[:50] + [0] * 7 + self.left[50:])

    def test_cancelled_render_and_unusable_files_report(self):
        self.runner.cancel()
        with self.assertRaises(Cancelled):
            self.render(self.whole)
        for name, data in (("empty.wav", b""), ("text.wav", b"not audio at all"), ("short.wav", b"RIFF\0\0\0\0WAVE")):
            (self.folder / name).write_bytes(data)
            with self.subTest(name=name), self.assertRaises(AppError):
                wave.PcmFile(self.folder / name)


if __name__ == "__main__":
    unittest.main()
