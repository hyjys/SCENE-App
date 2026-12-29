"""Non-destructive cut editing over decoded PCM, without an interface.

A cue is decoded once to 16-bit PCM. An edit is a tuple of ``Segment`` objects
that point into that PCM, so cutting never copies audio, undo is keeping the
previous tuple, and saving encodes to MP3 exactly once from the decoded source.
Effects and pasted parts add their own ``Source`` in the same rate and channels.
"""

from __future__ import annotations

from array import array
from dataclasses import dataclass, replace
from math import sqrt, sumprod
import mmap
from pathlib import Path
import struct
from typing import Iterator

import backend
from backend import AppError, ProcessRunner
from i18n import tr


BIN_FRAMES = 256
_RENDER_FRAMES = 8192
FULL_SCALE = 32768
# Anything quieter is inaudible in a hall: -55 dBFS.
SILENCE_LEVEL = 58


@dataclass(frozen=True)
class Segment:
    """Source frames ``start:end``. Each fade is a linear gain ramp across them.

    ``source`` is None for the recording being edited. ``before`` and ``after``
    name the places that a processed part was made to continue seamlessly.
    """
    start: int
    end: int
    silent: bool = False
    fades: tuple[tuple[float, float], ...] = ()
    source: Source | None = None
    before: tuple | None = None
    after: tuple | None = None

    @property
    def frames(self) -> int:
        return self.end - self.start

    def part(self, first: int, last: int) -> Segment:
        """Keep frames ``first:last`` of this segment with the same loudness curve."""
        a, b = first / self.frames, last / self.frames
        fades = tuple((g0 + (g1 - g0) * a, g0 + (g1 - g0) * b) for g0, g1 in self.fades)
        return replace(self, start=self.start + first, end=self.start + last, fades=fades,
                       before=self.before if first == 0 else None, after=self.after if last == self.frames else None)

    @property
    def edges(self) -> tuple[tuple, tuple]:
        """What this part continues, and what would continue it."""
        if self.silent:
            return ("silence",), ("silence",)
        return self.before or (self.source, self.start), self.after or (self.source, self.end)

    def gain(self, position: float) -> float:
        value = 1.0
        for g0, g1 in self.fades:
            value *= g0 + (g1 - g0) * position / self.frames
        return value


Timeline = tuple[Segment, ...]


def length(timeline: Timeline) -> int:
    return sum(segment.frames for segment in timeline)


def crop(timeline: Timeline, start: int, end: int) -> Timeline:
    """Keep only ``start:end`` of the edited timeline."""
    result, offset = [], 0
    for segment in timeline:
        first, last = max(0, start - offset), min(segment.frames, end - offset)
        if first < last:
            result.append(segment if last - first == segment.frames else segment.part(first, last))
        offset += segment.frames
    return tuple(result)


def delete(timeline: Timeline, start: int, end: int) -> Timeline:
    return crop(timeline, 0, start) + crop(timeline, end, length(timeline))


def silence(timeline: Timeline, start: int, end: int) -> Timeline:
    return crop(timeline, 0, start) + (Segment(0, end - start, True),) + crop(timeline, end, length(timeline))


def fade(timeline: Timeline, start: int, end: int, begin: float, finish: float) -> Timeline:
    faded, offset, total = [], 0, end - start
    for segment in crop(timeline, start, end):
        g0 = begin + (finish - begin) * offset / total
        offset += segment.frames
        g1 = begin + (finish - begin) * offset / total
        faded.append(replace(segment, fades=segment.fades + ((g0, g1),)))
    return crop(timeline, 0, start) + tuple(faded) + crop(timeline, end, length(timeline))


def joins(timeline: Timeline) -> list[int]:
    """Timeline positions where the audio no longer follows the original recording."""
    result, offset = [], 0
    for previous, following in zip(timeline, timeline[1:]):
        offset += previous.frames
        if previous.edges[1] != following.edges[0]:
            result.append(offset)
    return result


def insert(timeline: Timeline, position: int, added: Timeline) -> Timeline:
    return crop(timeline, 0, position) + added + crop(timeline, position, length(timeline))


def repeat(timeline: Timeline, start: int, end: int, times: int) -> Timeline:
    """Play ``start:end`` ``times`` times in all."""
    return insert(timeline, end, crop(timeline, start, end) * (times - 1))


class PcmFile:
    """A memory-mapped 16-bit WAV, so long cues need no copy in memory."""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self._file = self.path.open("rb")
        self._map = None
        self.samples = None
        try:
            self.channels, self.rate, offset, size = self._locate()
            if size < 2 * self.channels:
                raise ValueError("empty audio")
            self._map = mmap.mmap(self._file.fileno(), 0, access=mmap.ACCESS_READ)
            size -= size % (2 * self.channels)
            self._raw = memoryview(self._map)
            self.data = self._raw[offset:offset + size]
            self.samples = self.data.cast("h")
            self.frames = len(self.samples) // self.channels
            self.offset = offset
        except (OSError, ValueError, struct.error) as exc:
            self.close()
            raise AppError(tr("음원을 읽을 수 없습니다.\n{path}\n{error}", path=self.path, error=exc)) from exc

    def _locate(self) -> tuple[int, int, int, int]:
        """Return channels, rate and the exact data range from the RIFF chunks."""
        stream = self._file
        file_size = self.path.stat().st_size
        riff, _size, kind = struct.unpack("<4sI4s", stream.read(12))
        if riff != b"RIFF" or kind != b"WAVE":
            raise ValueError("not a WAV file")
        channels = rate = 0
        while header := stream.read(8):
            name, size = struct.unpack("<4sI", header)
            position = stream.tell()
            if name == b"fmt ":
                _format, channels, rate, _bytes, _align, bits = struct.unpack("<HHIIHH", stream.read(16))
                if bits != 16 or channels not in {1, 2} or not rate:
                    raise ValueError("unsupported PCM format")
            elif name == b"data":
                if not channels:
                    raise ValueError("missing format")
                return channels, rate, position, min(size, file_size - position)
            stream.seek(position + size + size % 2)
        raise ValueError("missing audio data")

    def close(self) -> None:
        # Views must be released before their mapping can be closed.
        for name in ("samples", "data", "_raw"):
            view = getattr(self, name, None)
            if view is not None:
                view.release()
                setattr(self, name, None)
        if self._map is not None:
            try:
                self._map.close()
            except BufferError:
                pass  # A slice still held by a cancelled worker frees it later.
            self._map = None
        self._file.close()


def is_pcm(path: Path) -> bool:
    """Whether a WAV can be used as it is: 16-bit, mono or stereo."""
    try:
        PcmFile(path).close()
        return True
    except AppError:
        return False


@dataclass(frozen=True)
class Peaks:
    """Per-channel minimum, maximum and mean square of every ``BIN_FRAMES`` frames."""
    low: tuple[array, ...]
    high: tuple[array, ...]
    power: tuple[array, ...]


@dataclass(eq=False)
class Source:
    """Decoded audio in this session's cache, with its overview."""
    pcm: PcmFile
    peaks: Peaks

    @classmethod
    def open(cls, path: Path, runner: ProcessRunner) -> Source:
        """Take over a cache file; it is removed when it cannot be used."""
        pcm = None
        try:
            pcm = PcmFile(path)
            return cls(pcm, build_peaks(pcm, runner))
        except BaseException:
            if pcm is not None:
                pcm.close()
            Path(path).unlink(missing_ok=True)
            raise

    def close(self) -> None:
        self.pcm.close()
        try:
            self.pcm.path.unlink(missing_ok=True)
        except OSError:
            pass  # Removed with the session folder.


def build_peaks(pcm: PcmFile, runner: ProcessRunner) -> Peaks:
    channels = pcm.channels
    low = tuple(array("h") for _ in range(channels))
    high = tuple(array("h") for _ in range(channels))
    power = tuple(array("f") for _ in range(channels))
    for index, start in enumerate(range(0, pcm.frames, BIN_FRAMES)):
        if index % 2048 == 0:
            runner.check_cancelled()
            runner.emit("progress", 100 * start / pcm.frames)
        block = pcm.samples[start * channels:(start + BIN_FRAMES) * channels].tolist()
        for channel in range(channels):
            values = block[channel::channels]
            low[channel].append(min(values))
            high[channel].append(max(values))
            power[channel].append(sumprod(values, values) / len(values))
    return Peaks(low, high, power)


def decode(source: Path, destination: Path, runner: ProcessRunner, *, rate: int = 0, channels: int = 0) -> None:
    """Decode the first audio stream, at its own rate as mono or stereo unless told otherwise."""
    layouts = {0: "mono|stereo", 1: "mono", 2: "stereo"}[channels]
    chosen = ["-ar", str(rate)] if rate else []
    runner.run([str(backend._executable("ffmpeg")), "-hide_banner", "-loglevel", "error", "-nostdin", "-y",
                "-i", str(source), "-map", "0:a:0", "-vn", "-af", f"aformat=channel_layouts={layouts}",
                *chosen, "-c:a", "pcm_s16le", str(destination)])


def _pieces(timeline: Timeline, start: int, end: int) -> Iterator[tuple[Segment, int, int]]:
    offset = 0
    for segment in timeline:
        first, last = max(0, start - offset), min(segment.frames, end - offset)
        if first < last:
            yield segment, first, last
        offset += segment.frames
        if offset >= end:
            return


def read(pcm: PcmFile, timeline: Timeline, start: int, end: int) -> array:
    """Interleaved samples of ``start:end`` as they will sound."""
    result = array("h")
    for segment, first, last in _pieces(timeline, start, end):
        if segment.silent:
            result.frombytes(bytes((last - first) * pcm.channels * 2))
            continue
        samples = (segment.source.pcm if segment.source else pcm).samples
        block = samples[(segment.start + first) * pcm.channels:(segment.start + last) * pcm.channels]
        if segment.fades:
            result.extend(int(value * segment.gain(first + index // pcm.channels)) for index, value in enumerate(block.tolist()))
        else:
            result.frombytes(block.tobytes())
    return result


def outline(pcm: PcmFile, peaks: Peaks, timeline: Timeline, start: float, frames_per_pixel: float,
            width: int) -> list[list[tuple[float, float, float]]]:
    """Return ``(lowest, highest, RMS)`` in -1…1 for every pixel of every channel.

    Wide zoom levels read the precomputed bins; close ones read the samples.
    """
    total, channels = length(timeline), pcm.channels
    result: list[list[tuple[float, float, float]]] = [[] for _ in range(channels)]
    # Only the segments on screen are searched for each column.
    visible = crop(timeline, int(start), min(total, int(start + width * frames_per_pixel) + 2))
    origin = int(start)
    index = base = 0
    for column in range(width):
        first = int(start + column * frames_per_pixel) - origin
        last = max(first + 1, int(start + (column + 1) * frames_per_pixel) - origin)
        while index < len(visible) and first >= base + visible[index].frames:
            base += visible[index].frames
            index += 1
        if index >= len(visible):
            break
        for channel in range(channels):
            lowest = highest = 0.0
            energy, weight = 0.0, 0
            empty = True
            position, offset = index, base
            while position < len(visible) and offset < last:
                segment = visible[position]
                a, b = max(0, first - offset), min(segment.frames, last - offset)
                offset += segment.frames
                position += 1
                if a >= b:
                    continue
                if segment.silent:
                    low = high = power = 0.0
                else:
                    origin_pcm, origin_peaks = (segment.source.pcm, segment.source.peaks) if segment.source else (pcm, peaks)
                    source, stop = segment.start + a, segment.start + b
                    if stop - source >= BIN_FRAMES:
                        bins = slice(source // BIN_FRAMES, (stop - 1) // BIN_FRAMES + 1)
                        low, high = min(origin_peaks.low[channel][bins]), max(origin_peaks.high[channel][bins])
                        values = origin_peaks.power[channel][bins]
                        power = sum(values) / len(values)
                    else:
                        values = origin_pcm.samples[source * channels + channel:stop * channels:channels].tolist()
                        low, high = min(values), max(values)
                        power = sumprod(values, values) / len(values)
                    gain = segment.gain((a + b) / 2) if segment.fades else 1.0
                    low, high, power = low * gain, high * gain, power * gain * gain
                lowest = low if empty else min(lowest, low)
                highest = high if empty else max(highest, high)
                empty = False
                energy += power * (b - a)
                weight += b - a
            result[channel].append((lowest / FULL_SCALE, highest / FULL_SCALE,
                                    sqrt(energy / weight) / FULL_SCALE if weight else 0.0))
    return result


def quiet_point(pcm: PcmFile, timeline: Timeline, position: int) -> int:
    """Move a cut by at most 2 ms to the quietest nearby frame, which avoids a click."""
    total = length(timeline)
    if not 0 < position < total:
        return max(0, min(total, position))
    reach = max(1, pcm.rate // 500)
    best, best_level = position, None
    start = max(1, position - reach)
    offset = start
    for segment, first, last in _pieces(timeline, start, min(total, position + reach)):
        samples = (segment.source.pcm if segment.source else pcm).samples
        for frame in range(first, last):
            if segment.silent:
                level = 0
            else:
                index = (segment.start + frame) * pcm.channels
                level = sum(abs(value) for value in samples[index:index + pcm.channels])
            score = (level, abs(offset - position))
            if best_level is None or score < best_level:
                best, best_level = offset, score
            offset += 1
    return best


def sounding_range(pcm: PcmFile, timeline: Timeline, level: int = SILENCE_LEVEL) -> tuple[int, int]:
    """The part between leading and trailing silence, or everything if nothing sounds."""
    channels, total = pcm.channels, length(timeline)

    def edge(pieces, backwards: bool) -> int | None:
        """Frames of silence before the first sound, searched from one end."""
        passed = 0
        for segment in pieces:
            samples = (segment.source.pcm if segment.source else pcm).samples
            for done in range(0, segment.frames, _RENDER_FRAMES):
                size = min(_RENDER_FRAMES, segment.frames - done)
                first = segment.frames - done - size if backwards else done
                if not segment.silent:
                    start = (segment.start + first) * channels
                    block = samples[start:start + size * channels].tolist()
                    if max(max(block), -min(block)) >= level:
                        order = range(size - 1, -1, -1) if backwards else range(size)
                        for count, frame in enumerate(order):
                            height = max(abs(value) for value in block[frame * channels:(frame + 1) * channels])
                            if height >= level and height * abs(segment.gain(first + frame)) >= level:
                                return passed + count
                passed += size
        return None

    lead = edge(timeline, False)
    if lead is None:
        return 0, total
    margin = pcm.rate // 200  # 5 ms keeps the first attack and the last decay intact.
    return max(0, lead - margin), min(total, total - edge(reversed(timeline), True) + margin)


def write_wav(pcm: PcmFile, timeline: Timeline, destination: Path, runner: ProcessRunner | None = None) -> None:
    """Render an edited timeline to PCM; untouched parts are copied byte for byte."""
    channels, width = pcm.channels, 2 * pcm.channels
    size = length(timeline) * width
    if size > 0xFFFFFFFF - 44:
        raise AppError(tr("음원이 너무 길어 저장할 수 없습니다."))
    with Path(destination).open("wb") as stream:
        stream.write(struct.pack("<4sI4s4sIHHIIHH4sI", b"RIFF", 36 + size, b"WAVE", b"fmt ", 16, 1, channels,
                                 pcm.rate, pcm.rate * width, width, 16, b"data", size))
        for segment in timeline:
            step = _RENDER_FRAMES if segment.fades and not segment.silent else _RENDER_FRAMES * 64
            for first in range(0, segment.frames, step):
                if runner is not None:
                    runner.check_cancelled()
                last = min(segment.frames, first + step)
                if segment.silent:
                    stream.write(bytes((last - first) * width))
                    continue
                samples = (segment.source.pcm if segment.source else pcm).samples
                block = samples[(segment.start + first) * channels:(segment.start + last) * channels]
                if not segment.fades:
                    stream.write(block)
                    continue
                gains = [segment.gain(frame) for frame in range(first, last)]
                faded = array("h", bytes(len(block) * 2))
                for channel in range(channels):
                    faded[channel::channels] = array("h", [int(value * gain) for value, gain
                                                           in zip(block[channel::channels].tolist(), gains)])
                stream.write(faded)
