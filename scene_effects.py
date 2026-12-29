"""Sound effects for a part of an edited cue, without an interface.

An effect renders the chosen part once through FFmpeg into a new ``Source`` and
puts it in the timeline. Nothing already there is changed, so undo stays free and
several effects never add up MP3 losses: saving still encodes only once.
"""

from __future__ import annotations

from array import array
from dataclasses import dataclass
from math import cos, exp, log10, pi, sin, sqrt, sumprod
from pathlib import Path
from random import Random
import struct
import uuid

import backend
from backend import AppError, ProcessRunner
from i18n import tr
import scene_waveform as wave


# Boosting can exceed full scale; the limiter only acts above this level.
_LIMITER = "alimiter=limit=0.97:attack=5:release=60:level=false:latency=true"
_NOISE_SECONDS = .5
_LOUDEST_NOISE = -32.0  # dBFS; a "quiet" part above this is music, not noise.


@dataclass(frozen=True)
class Gain:
    decibels: float

    def filters(self, rate: int) -> str:
        return f"volume={self.decibels:.2f}dB:precision=float"


@dataclass(frozen=True)
class Equalizer:
    low: float
    mid: float
    high: float

    def filters(self, rate: int) -> str:
        top = min(6000, rate * .3)
        return (f"bass=g={self.low:.2f}:f=150:width_type=q:width=0.7,"
                f"equalizer=f={min(1200, rate * .2):.0f}:width_type=o:width=2.4:g={self.mid:.2f},"
                f"treble=g={self.high:.2f}:f={top:.0f}:width_type=q:width=0.7")


@dataclass(frozen=True)
class Speed:
    """Pitch in semitones and speed in percent, each without changing the other."""
    semitones: float
    percent: float

    def filters(self, rate: int) -> str:
        pitch, tempo = 2 ** (self.semitones / 12), self.percent / 100
        chain = []
        if self.semitones:
            chain += [f"asetrate={round(rate * pitch)}", f"aresample={rate}"]
        # What resampling already changed is taken out of the tempo.
        remaining = tempo * rate / round(rate * pitch)
        while remaining < .5:
            chain.append("atempo=0.5")
            remaining /= .5
        while remaining > 2:  # One larger step would skip samples instead of blending them.
            chain.append("atempo=2")
            remaining /= 2
        if abs(remaining - 1) > 1e-6:
            chain.append(f"atempo={remaining:.8f}")
        return ",".join(chain) or "anull"


@dataclass(frozen=True)
class Denoise:
    """Learns the noise from the quietest half second of the cue."""
    reduction: float  # dB


@dataclass(frozen=True)
class Echo:
    kind: str
    percent: float


@dataclass(frozen=True)
class _Space:
    seconds: float
    delay: float = 0.0
    taps: tuple[tuple[float, float], ...] = ()
    filters: str = "anull"


SPACES = {
    "room": _Space(.6, .004),
    "hall": _Space(2.0, .018),
    "cave": _Space(4.0, .045, ((.11, .5), (.23, .4), (.41, .3))),
    "echo": _Space(2.6, 0, tuple((.4 * step, .6 ** (step - 1)) for step in range(1, 7))),
    "speaker": _Space(.9, 0, ((.09, .8), (.21, .6), (.38, .4), (.62, .25)), "highpass=f=450,lowpass=f=3000"),
}

Effect = Gain | Equalizer | Speed | Denoise | Echo
Result = tuple[wave.Timeline, tuple[int, int]]


class _Work:
    """Temporary WAV files in the editor's session cache."""

    def __init__(self, base: wave.Source, folder: Path, runner: ProcessRunner) -> None:
        self.base, self.folder, self.runner = base, folder, runner
        self.files: list[Path] = []

    def path(self) -> Path:
        path = self.folder / f"{uuid.uuid4().hex}.wav"
        self.files.append(path)
        return path

    def render(self, timeline: wave.Timeline) -> Path:
        path = self.path()
        wave.write_wav(self.base.pcm, timeline, path, self.runner)
        return path

    def filter(self, inputs: list[Path], graph: str) -> Path:
        output, pcm = self.path(), self.base.pcm
        command = [str(backend._executable("ffmpeg")), "-hide_banner", "-loglevel", "error", "-nostdin", "-y"]
        for path in inputs:
            command += ["-i", str(path)]
        self.runner.run(command + ["-filter_complex", graph + "[out]", "-map", "[out]", "-c:a", "pcm_s16le",
                                   "-ar", str(pcm.rate), "-ac", str(pcm.channels), str(output)])
        return output

    def write(self, samples: array) -> Path:
        path = self.path()
        write_samples(path, samples, self.base.pcm.channels, self.base.pcm.rate)
        return path

    def take(self, path: Path) -> wave.Source:
        """Keep a finished file as audio of the timeline."""
        self.files.remove(path)
        return wave.Source.open(path, self.runner)

    def clean(self) -> None:
        for path in self.files:
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass  # Removed with the session folder.


def write_samples(path: Path, samples: array, channels: int, rate: int) -> None:
    size = len(samples) * 2
    with Path(path).open("wb") as stream:
        stream.write(struct.pack("<4sI4s4sIHHIIHH4sI", b"RIFF", 36 + size, b"WAVE", b"fmt ", 16, 1, channels, rate,
                                 rate * 2 * channels, 2 * channels, 16, b"data", size))
        stream.write(samples)


def apply(base: wave.Source, timeline: wave.Timeline, first: int, last: int, effect: Effect, folder: Path,
          runner: ProcessRunner) -> Result:
    """Return the timeline with ``first:last`` processed, and what to select in it."""
    work = _Work(base, folder, runner)
    try:
        if isinstance(effect, Speed):
            return _stretch(work, timeline, first, last, effect)
        if isinstance(effect, Echo):
            return _reverberate(work, timeline, first, last, effect)
        return _filter_in_place(work, timeline, first, last, effect)
    finally:
        work.clean()


def _put(timeline: wave.Timeline, first: int, last: int, part: wave.Segment) -> wave.Timeline:
    return wave.crop(timeline, 0, first) + (part,) + wave.crop(timeline, last, wave.length(timeline))


def _seamless(timeline: wave.Timeline, first: int, last: int, source: wave.Source) -> wave.Segment:
    """A processed part that continues what surrounds it, so it adds no cut marks."""
    replaced = wave.crop(timeline, first, last)
    return wave.Segment(0, source.pcm.frames, source=source, before=replaced[0].edges[0], after=replaced[-1].edges[1])


def _stretch(work: _Work, timeline: wave.Timeline, first: int, last: int, effect: Speed) -> Result:
    rendered = work.render(wave.crop(timeline, first, last))
    output = work.filter([rendered], f"aformat=sample_fmts=fltp,{effect.filters(work.base.pcm.rate)},{_LIMITER}")
    source = work.take(output)
    return _put(timeline, first, last, wave.Segment(0, source.pcm.frames, source=source)), (first, first + source.pcm.frames)


def _filter_in_place(work: _Work, timeline: wave.Timeline, first: int, last: int, effect: Effect) -> Result:
    """Filters that keep the length get some lead-in, and blend with what surrounds the part."""
    rate, total, frames = work.base.pcm.rate, wave.length(timeline), last - first
    lead = min(first, rate // 2)
    heard = wave.crop(timeline, first - lead, min(total, last + rate // 2))
    skipped = lead
    if isinstance(effect, Denoise):
        start, level = quietest(work.base, timeline, int(rate * _NOISE_SECONDS))
        noise = wave.crop(timeline, start, start + int(rate * _NOISE_SECONDS))
        heard = noise + heard
        # The filter answers 25 ms late, and learns from the noise put in front.
        skipped += wave.length(noise) + int(rate * .025)
        filters = (f"asendcmd=c='0.05 afftdn sn start;{_NOISE_SECONDS - .05:g} afftdn sn stop',"
                   f"afftdn=nr={effect.reduction:g}:nf={max(-80.0, min(-20.0, level)):.1f}")
    else:
        filters = effect.filters(rate)
    output = work.filter([work.render(heard)], f"aformat=sample_fmts=fltp,{filters},{_LIMITER},apad=pad_dur=1,"
                                               f"atrim=start_sample={skipped}:end_sample={skipped + frames},asetpts=PTS-STARTPTS")
    _blend_edges(work, timeline, first, last, output)
    source = work.take(output)
    return _put(timeline, first, last, _seamless(timeline, first, last, source)), (first, last)


def _blend_edges(work: _Work, timeline: wave.Timeline, first: int, last: int, output: Path) -> None:
    """Fade from the untouched sound into the processed one over 10 ms inside the part."""
    pcm = wave.PcmFile(output)
    try:
        frames, channels, offset = pcm.frames, pcm.channels, pcm.offset
        size = min(pcm.rate // 100, frames // 2)
        patches = []
        for at_start in (True, False):
            if size < 1 or (first == 0 if at_start else last == wave.length(timeline)):
                continue
            position = 0 if at_start else frames - size
            wet = pcm.samples[position * channels:(position + size) * channels].tolist()
            dry = wave.read(work.base.pcm, timeline, first + position, first + position + size)
            mixed = array("h")
            for index, (a, b) in enumerate(zip(dry, wet)):
                share = (index // channels + .5) / size
                mixed.append(round(a + (b - a) * (share if at_start else 1 - share)))
            patches.append((offset + position * channels * 2, mixed.tobytes()))
    finally:
        pcm.close()
    with output.open("r+b") as stream:
        for position, data in patches:
            stream.seek(position)
            stream.write(data)


def quietest(base: wave.Source, timeline: wave.Timeline, frames: int) -> tuple[int, float]:
    """The start and level (dBFS) of the quietest recorded stretch, ignoring digital silence."""
    powers: list[float] = []
    for segment in timeline:
        peaks = (segment.source or base).peaks
        for position in range(0, segment.frames, wave.BIN_FRAMES):
            index = (segment.start + position) // wave.BIN_FRAMES
            power = 0.0 if segment.silent else sum(channel[index] for channel in peaks.power) / len(peaks.power)
            powers.append(power * segment.gain(position) ** 2)
    count = max(1, frames // wave.BIN_FRAMES)
    best = None
    for start in range(0, len(powers) - count, max(1, count // 4)):
        window = powers[start:start + count]
        if min(window) < 1:  # A hard mute or an encoder's padding holds no noise to learn.
            continue
        mean = sum(window) / count
        if best is None or mean < best[1]:
            best = start, mean
    level = 10 * log10(best[1]) - 20 * log10(wave.FULL_SCALE) if best else 0.0
    if best is None or level > _LOUDEST_NOISE:
        raise AppError(tr("잡음만 들리는 조용한 부분(0.5초 이상)을 찾지 못했습니다. 잡음 구간이 남아 있는 녹음에서 사용하세요."))
    return min(best[0] * wave.BIN_FRAMES, max(0, wave.length(timeline) - frames)), level


def _impulse(space: _Space, rate: int, channels: int) -> tuple[array, float]:
    """A room as decaying noise plus distinct echoes, and its gain for unit energy."""
    count = int(space.seconds * rate)
    random = Random(20)
    lanes = []
    for _channel in range(channels):
        lane = [0.0] * count
        if space.delay:
            start, smooth = int(space.delay * rate), 0.0
            for index in range(start, count):
                moment = (index - start) / (count - start)
                # Walls absorb high notes first, so the tail grows darker.
                smooth += (random.gauss(0, 1) - smooth) * (.7 - .5 * moment)
                lane[index] = smooth * exp(-6.9 * moment)
            energy = sqrt(sumprod(lane, lane))
            lane = [value / energy for value in lane]
        for moment, height in space.taps:
            lane[min(count - 1, int(moment * rate))] += height
        lanes.append(lane)
    peak = max(max(abs(value) for value in lane) for lane in lanes)
    energy = sqrt(max(sumprod(lane, lane) for lane in lanes))
    samples = array("h", bytes(2 * count * channels))
    for channel, lane in enumerate(lanes):
        samples[channel::channels] = array("h", [round(value / peak * 32000) for value in lane])
    return samples, peak * wave.FULL_SCALE / 32000 / energy


def _reverberate(work: _Work, timeline: wave.Timeline, first: int, last: int, effect: Echo) -> Result:
    """The echo keeps ringing over what follows the part, or past the end of the cue."""
    pcm, space, total = work.base.pcm, SPACES[effect.kind], wave.length(timeline)
    samples, unit = _impulse(space, pcm.rate, pcm.channels)
    tail = int(space.seconds * pcm.rate)
    end = min(total, last + tail)
    frames = last - first + tail
    spoken = wave.crop(timeline, first, last) + (wave.Segment(0, tail, True),)
    following = (wave.Segment(0, last - first, True),) + wave.crop(timeline, last, end)
    if last + tail > total:
        following += (wave.Segment(0, last + tail - total, True),)
    graph = (f"[0:a]aformat=sample_fmts=fltp,{space.filters}[a];"
             # The filter returns only the echo; its "dry" option is an input gain.
             f"[a]asplit[direct][sent];[sent][2:a]afir=gtype=none:irnorm=-1:wet={effect.percent / 100 * unit:.8f}[wet];"
             f"[direct][wet][1:a]amix=inputs=3:normalize=0,{_LIMITER},apad=pad_dur=1,atrim=end_sample={frames}")
    source = work.take(work.filter([work.render(spoken), work.render(following), work.write(samples)], graph))
    part = _seamless(timeline, first, end, source)
    return _put(timeline, first, end, part), (first, last)


def smooth(base: wave.Source, timeline: wave.Timeline, positions: list[int], frames: int, folder: Path,
           runner: ProcessRunner) -> wave.Timeline:
    """Crossfade the given joins; each overlap shortens the cue by its own length."""
    pcm, channels = base.pcm, base.pcm.channels
    marks = [0, *wave.joins(timeline), wave.length(timeline)]
    samples, parts = array("h"), []
    for position in positions:
        runner.check_cancelled()
        index = marks.index(position)
        size = min(frames, (position - marks[index - 1]) // 2, (marks[index + 1] - position) // 2)
        if size < 1:
            continue
        ending = wave.read(pcm, timeline, position - size, position)
        beginning = wave.read(pcm, timeline, position, position + size)
        powers = sumprod(ending, ending) * sumprod(beginning, beginning)
        # Unrelated sounds need an equal-power fade; matching ones would swell in it.
        likeness = max(0.0, min(1.0, sumprod(ending, beginning) / sqrt(powers))) if powers else 0.0
        start = len(samples) // channels
        for frame in range(size):
            angle = (frame + .5) / size * pi / 2
            out, into = cos(angle), sin(angle)
            scale = 1 / sqrt(1 + 2 * likeness * out * into)
            for item in range(frame * channels, (frame + 1) * channels):
                value = round((ending[item] * out + beginning[item] * into) * scale)
                samples.append(max(-32768, min(32767, value)))
        parts.append((position, size, start))
    if not parts:
        return timeline
    path = folder / f"{uuid.uuid4().hex}.wav"
    write_samples(path, samples, channels, pcm.rate)
    source = wave.Source.open(path, runner)
    for position, size, start in reversed(parts):  # From the end, so earlier positions stay valid.
        before = wave.crop(timeline, position - size, position)[0].edges[0]
        after = wave.crop(timeline, position, position + size)[-1].edges[1]
        joined = wave.Segment(start, start + size, source=source, before=before, after=after)
        timeline = _put(timeline, position - size, position + size, joined)
    return timeline


def convert(origin: wave.PcmFile, timeline: wave.Timeline, target: wave.PcmFile, folder: Path,
            runner: ProcessRunner) -> wave.Source:
    """Bring a copied part to another recording's sample rate and channels."""
    rendered, output = (folder / f"{uuid.uuid4().hex}.wav" for _ in range(2))
    try:
        wave.write_wav(origin, timeline, rendered, runner)
        wave.decode(rendered, output, runner, rate=target.rate, channels=target.channels)
    except BaseException:
        output.unlink(missing_ok=True)
        raise
    finally:
        rendered.unlink(missing_ok=True)
    return wave.Source.open(output, runner)
