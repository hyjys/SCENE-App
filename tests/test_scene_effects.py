"""Effects, crossfades and mixing on synthetic sound with the bundled FFmpeg."""

from array import array
from math import log10, pi, sin, sqrt, sumprod
from pathlib import Path
from random import Random
import tempfile
import unittest
import uuid

from i18n import set_language
from backend import AppError, ProcessRunner
import scene_effects as effects
import scene_mix as mixing
import scene_waveform as wave
from support import FFMPEG

set_language("ko")


def level(samples):
    return 20 * log10(max(1e-9, sqrt(sumprod(samples, samples) / len(samples)) / 32768))


class SoundCase(unittest.TestCase):
    RATE = 16000

    def setUp(self):
        temporary = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(temporary.cleanup)
        self.folder = Path(temporary.name)
        self.runner = ProcessRunner(lambda *_event: None)
        self.sources = []

    def tearDown(self):
        for source in self.sources:
            source.close()

    def source(self, samples, channels=1, rate=None):
        path = self.folder / f"{uuid.uuid4().hex}.wav"
        effects.write_samples(path, array("h", samples), channels, rate or self.RATE)
        self.sources.append(wave.Source.open(path, self.runner))
        return self.sources[-1]

    def tone(self, seconds=3.0, frequency=400, height=6000):
        return [round(height * sin(2 * pi * frequency * i / self.RATE)) for i in range(int(seconds * self.RATE))]

    def whole(self, source):
        return (wave.Segment(0, source.pcm.frames, source=source),)


@unittest.skipUnless(FFMPEG.is_file(), "Bundled FFmpeg required")
class EffectTests(SoundCase):
    def apply(self, base, first, last, effect, timeline=None):
        result, selection = effects.apply(base, timeline or self.whole(base), first, last, effect, self.folder, self.runner)
        self.sources += {segment.source for segment in result if segment.source} - set(self.sources)
        # Nothing but the audio still in use may stay in the cache.
        self.assertEqual({path for path in self.folder.iterdir()}, {source.pcm.path for source in self.sources})
        return result, selection, wave.read(base.pcm, result, 0, wave.length(result))

    def frequency(self, samples):
        crossings = [i for i in range(1, len(samples)) if samples[i - 1] < 0 <= samples[i]]
        return (len(crossings) - 1) * self.RATE / (crossings[-1] - crossings[0])

    def test_gain_changes_only_the_part_and_joins_it_without_a_step(self):
        tone = self.tone()
        base = self.source(tone)
        result, selection, sound = self.apply(base, 16000, 32000, effects.Gain(6))
        self.assertEqual((selection, len(sound), wave.joins(result)), ((16000, 32000), len(tone), []))
        self.assertEqual(sound[:16000], array("h", tone[:16000]))
        self.assertEqual(sound[32000:], array("h", tone[32000:]))
        for index in range(17000, 31000, 97):
            self.assertAlmostEqual(sound[index], tone[index] * 10 ** .3, delta=12)
        largest = max(abs(b - a) for a, b in zip(sound, sound[1:]))
        self.assertLess(largest, 6000 * 10 ** .3 * 2 * pi * 400 / self.RATE * 1.1)

    def test_boost_beyond_full_scale_is_held_back_instead_of_wrapping(self):
        base = self.source(self.tone(height=20000))
        _result, _selection, sound = self.apply(base, 0, base.pcm.frames, effects.Gain(20))
        self.assertLessEqual(max(sound), 32767 * .98)
        self.assertGreater(level(sound), -4)

    def test_equalizer_changes_each_band(self):
        base = self.source([a + b for a, b in zip(self.tone(frequency=80), self.tone(frequency=6500))])
        low = level(self.apply(base, 0, base.pcm.frames, effects.Equalizer(-15, 0, 0))[2])
        high = level(self.apply(base, 0, base.pcm.frames, effects.Equalizer(0, 0, -15))[2])
        flat = level(self.apply(base, 0, base.pcm.frames, effects.Equalizer(0, 0, 0))[2])
        self.assertAlmostEqual(flat, level(base.pcm.samples), delta=.2)
        for value in (low, high):
            self.assertAlmostEqual(value, flat - 3, delta=.8)  # One of two equal bands is nearly gone.

    def test_pitch_and_speed_are_independent(self):
        base = self.source(self.tone())
        for semitones, percent in ((12, 100), (-5, 100), (0, 200), (0, 50), (3, 80), (-12, 400)):
            with self.subTest(semitones=semitones, percent=percent):
                result, (first, last), sound = self.apply(base, 8000, 40000, effects.Speed(semitones, percent))
                self.assertAlmostEqual((last - first) / 32000, 100 / percent, delta=.04)
                self.assertEqual(len(sound), 8000 + last - first + base.pcm.frames - 40000)
                middle = sound[first + 1500:last - 1500]
                self.assertAlmostEqual(self.frequency(middle) / (400 * 2 ** (semitones / 12)), 1, delta=.02)

    def test_noise_is_learned_from_the_quiet_part_and_the_music_stays_in_time(self):
        random = Random(4)
        tone = [0] * 16000 + self.tone(2)
        base = self.source([value + round(random.gauss(0, 90)) for value in tone])
        result, _selection, sound = self.apply(base, 0, base.pcm.frames, effects.Denoise(20))
        self.assertLess(level(sound[2000:14000]), level(base.pcm.samples[2000:14000]) - 8)
        self.assertAlmostEqual(level(sound[20000:44000]), level(tone[20000:44000]), delta=.5)
        match = lambda shift: sumprod(tone[20000:21000], sound[20000 + shift:21000 + shift])
        self.assertLessEqual(abs(max(range(-15, 16), key=match)), 1)
        with self.assertRaisesRegex(AppError, "조용한 부분"):
            self.apply(self.source(self.tone(height=12000)), 0, 48000, effects.Denoise(20))

    def test_echo_rings_over_what_follows_and_past_the_end(self):
        base = self.source(self.tone(.5) + [0] * 24000)
        result, selection, sound = self.apply(base, 0, 8000, effects.Echo("echo", 60))
        self.assertEqual(selection, (0, 8000))
        self.assertEqual(sound[:6000], array("h", base.pcm.samples[:6000]))
        self.assertGreater(level(sound[9000:12000]), -35)
        self.assertGreater(len(sound), 32000)
        for kind in effects.SPACES:
            with self.subTest(kind=kind):
                _result, _selection, ringing = self.apply(base, 0, 8000, effects.Echo(kind, 100))
                self.assertGreater(level(ringing[8000:12000]), -45)
                self.assertLess(level(ringing[-400:]), -40)

    def test_effects_work_on_parts_made_by_other_effects(self):
        base = self.source([v for value in self.tone() for v in (value, -value // 2)], channels=2)
        timeline, (first, last), _sound = self.apply(base, 8000, 24000, effects.Speed(0, 200))
        timeline, _selection, sound = self.apply(base, first + 2000, last + 4000, effects.Gain(-6), timeline)
        self.assertEqual(len(sound) // 2, wave.length(timeline))
        self.assertAlmostEqual(max(sound[(last + 1000) * 2:(last + 3000) * 2:2]), 3000, delta=60)
        self.assertAlmostEqual(max(sound[-2000::2]), 6000, delta=10)


class SmoothTests(SoundCase):
    def test_joins_become_crossfades_that_keep_the_level(self):
        random = Random(1)
        noise = [round(random.gauss(0, 3000)) for _ in range(48000)]
        for name, samples in (("unrelated", noise), ("matching", self.tone())):
            with self.subTest(name=name):
                base = self.source(samples)
                cut = wave.delete(self.whole(base), 16000, 24000)
                result = effects.smooth(base, cut, wave.joins(cut), 1600, self.folder, self.runner)
                self.sources.append(result[1].source)
                self.assertEqual((wave.length(result), wave.joins(result)), (40000 - 1600, []))
                sound = wave.read(base.pcm, result, 0, wave.length(result))
                self.assertEqual(sound[:14400], array("h", samples[:14400]))
                self.assertEqual(sound[16000:], array("h", samples[25600:]))
                self.assertAlmostEqual(level(sound[14400:16000]), level(samples), delta=.7)

    def test_neighbouring_joins_share_what_lies_between_them(self):
        base = self.source(self.tone())
        timeline = wave.repeat(self.whole(base), 8000, 9000, 4)
        joins = wave.joins(timeline)
        self.assertEqual(len(joins), 3)
        result = effects.smooth(base, timeline, joins, 80000, self.folder, self.runner)
        self.sources.append(next(s.source for s in result if s.source is not base))
        self.assertEqual((wave.length(result), wave.joins(result)), (wave.length(timeline) - 1500, []))


@unittest.skipUnless(FFMPEG.is_file(), "Bundled FFmpeg required")
class MixTests(SoundCase):
    RATE = mixing.RATE

    def render(self, mix):
        output = self.folder / f"{uuid.uuid4().hex}.wav"
        mixing.render(mix, output, self.runner)
        pcm = wave.PcmFile(output)
        try:
            return pcm.samples[::2].tolist()
        finally:
            pcm.close()

    def setUp(self):
        super().setUp()
        self.long = self.source([1000] * 100000, 2)
        self.short = self.source([300] * 40000, 2)

    def test_clips_add_up_at_exact_positions(self):
        mix = (mixing.Track("a", "bgm", (mixing.Clip(self.long, 100, 40100, 0, 0, 10000),)),
               mixing.Track("b", "sfx", (mixing.Clip(self.short, 0, 20000, 5000), mixing.Clip(self.short, 0, 1000, 60000)), 200))
        sound = self.render(mix)
        self.assertEqual(len(sound), 61000)
        for index, value in ((0, 1000), (4999, 1000), (5000, 1600), (24999, 1600), (25000, 1000), (35000, 500),
                             (40000, 0), (59999, 0), (60000, 600), (60999, 600)):
            with self.subTest(index=index):
                self.assertAlmostEqual(sound[index], value, delta=1)
        self.assertEqual(max(self.render(mixing.change_track(mix, 0, solo=True))), 1000)
        self.assertEqual(max(self.render(mixing.change_track(mix, 0, muted=True))), 600)
        silent = mixing.change_track(mixing.change_track(mix, 0, muted=True), 1, volume=0)
        with self.assertRaisesRegex(AppError, "음소거"):
            self.render(silent)
        self.assertFalse(list(self.folder.glob("*.graph")))

    def test_hundreds_of_clips_do_not_exceed_the_command_line(self):
        clips = tuple(mixing.Clip(self.short, 0, 500, 500 * index) for index in range(400))
        sound = self.render((mixing.Track("a", None, clips),))
        self.assertEqual((len(sound), min(sound), max(sound)), (200000, 300, 300))

    def test_split_resize_and_snap_stay_inside_the_source(self):
        clip = mixing.Clip(self.long, 10000, 40000, 20000, 5000, 6000)
        left, right = mixing.split(clip, 30000)
        self.assertEqual((left.start, left.end, left.offset, left.fade_in, left.fade_out), (10000, 20000, 20000, 5000, 0))
        self.assertEqual((right.start, right.end, right.offset, right.fade_in, right.fade_out), (20000, 40000, 30000, 0, 6000))
        self.assertEqual(mixing.split(clip, 20010), (clip,))
        wide = clip.resized(-99999, 999999)
        self.assertEqual((wide.start, wide.end, wide.offset), (0, 50000, 10000))
        early = mixing.Clip(self.long, 10000, 40000, 2000).resized(-5000, 32000)
        self.assertEqual((early.start, early.offset), (8000, 0))
        tiny = clip.resized(49990, 50000)
        self.assertEqual((tiny.frames, tiny.fade_in + tiny.fade_out), (mixing.SHORTEST, mixing.SHORTEST))
        mix = (mixing.Track("a", None, (clip,)), mixing.Track("b", None, (mixing.Clip(self.short, 0, 1000, 0),)))
        moving = mix[1].clips[0]
        self.assertEqual(mixing.snap(mix, moving, 49900, 200), 50000)
        self.assertEqual(mixing.snap(mix, moving, 19100, 200), 19000)
        self.assertEqual(mixing.snap(mix, moving, 45000, 200), 45000)
        self.assertEqual(mixing.snap(mix, moving, -300, 200), 0)


if __name__ == "__main__":
    unittest.main()
