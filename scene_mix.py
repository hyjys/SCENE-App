"""Tracks of a multitrack mix and their rendering, without an interface.

A mix is a tuple of immutable tracks whose clips point into decoded audio, so
undo is keeping the previous tuple and trimming a clip never loses its sound.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from pathlib import Path
import uuid

import backend
from backend import AppError, ProcessRunner
from i18n import tr
import scene_waveform as wave


RATE = 44100  # Every added recording is decoded to this rate, in stereo.
MAX_VOLUME = 200
SHORTEST = RATE // 100


@dataclass(frozen=True)
class Clip:
    """Source frames ``start:end`` that begin at ``offset`` on the common time axis."""
    source: wave.Source
    start: int
    end: int
    offset: int
    fade_in: int = 0
    fade_out: int = 0

    @property
    def frames(self) -> int:
        return self.end - self.start

    @property
    def stop(self) -> int:
        return self.offset + self.frames

    def resized(self, first: int, last: int) -> Clip:
        """Trim or extend to ``first:last`` on the time axis, as far as the source reaches."""
        zero = self.offset - self.start  # Where the source's own first frame would be.
        first = max(0, zero, min(first, self.stop - SHORTEST))
        last = min(zero + self.source.pcm.frames, max(last, first + SHORTEST))
        return replace(self, start=first - zero, end=last - zero, offset=first).faded(self.fade_in, self.fade_out)

    def faded(self, fade_in: int, fade_out: int) -> Clip:
        fade_in = max(0, min(self.frames, fade_in))
        return replace(self, fade_in=fade_in, fade_out=max(0, min(self.frames - fade_in, fade_out)))

    @property
    def timeline(self) -> wave.Timeline:
        """For drawing: the clip as it will sound."""
        result: wave.Timeline = (wave.Segment(self.start, self.end, source=self.source),)
        if self.fade_in:
            result = wave.fade(result, 0, self.fade_in, 0, 1)
        if self.fade_out:
            result = wave.fade(result, self.frames - self.fade_out, self.frames, 1, 0)
        return result


@dataclass(frozen=True)
class Track:
    name: str
    category: str | None
    clips: tuple[Clip, ...]
    volume: float = 100
    muted: bool = False
    solo: bool = False
    # Moving a clip away can leave an empty track; the key tells tracks apart.
    key: str = field(default_factory=lambda: uuid.uuid4().hex)


Mix = tuple[Track, ...]


def length(mix: Mix) -> int:
    return max((clip.stop for track in mix for clip in track.clips), default=0)


def audible(mix: Mix) -> list[Track]:
    soloed = any(track.solo for track in mix)
    return [track for track in mix if track.clips and track.volume > 0 and not track.muted and (track.solo or not soloed)]


def change_track(mix: Mix, index: int, **values) -> Mix:
    return mix[:index] + (replace(mix[index], **values),) + mix[index + 1:]


def change_clip(mix: Mix, index: int, clip_index: int, *clips: Clip) -> Mix:
    """Put any number of clips in place of one."""
    existing = mix[index].clips
    return change_track(mix, index, clips=existing[:clip_index] + clips + existing[clip_index + 1:])


def move_clip(mix: Mix, index: int, clip_index: int, offset: int, target: int) -> tuple[Mix, int]:
    """Move a clip in time and perhaps to another track; return its new place in that track."""
    clip = replace(mix[index].clips[clip_index], offset=max(0, offset))
    if target == index:
        return change_clip(mix, index, clip_index, clip), clip_index
    mix = change_clip(mix, index, clip_index)
    return change_track(mix, target, clips=mix[target].clips + (clip,)), len(mix[target].clips)


def split(clip: Clip, frame: int) -> tuple[Clip, ...]:
    """Two clips that together sound the same, or the clip itself near its edges."""
    if not clip.offset + SHORTEST <= frame <= clip.stop - SHORTEST:
        return (clip,)
    middle = clip.start + frame - clip.offset
    left = replace(clip, end=middle, fade_out=0)
    right = replace(clip, start=middle, offset=frame, fade_in=0)
    return left.faded(clip.fade_in, 0), right.faded(0, clip.fade_out)


def snap(mix: Mix, moving: Clip, offset: int, reach: int, others: tuple[int, ...] = ()) -> int:
    """Pull a dragged clip's start or end to a nearby clip edge, the cursor or zero."""
    marks = {0, *others}
    for track in mix:
        for clip in track.clips:
            if clip is not moving:
                marks.update((clip.offset, clip.stop))
    shifts = [mark - edge for mark in marks for edge in (offset, offset + moving.frames)]
    best = min(shifts, key=abs)
    return max(0, offset + best if abs(best) <= reach else offset)


def graph(mix: Mix) -> tuple[list[Path], str]:
    """FFmpeg inputs and filter graph; positions are exact to the sample."""
    clips = [(track, clip) for track in audible(mix) for clip in track.clips]
    if not clips:
        raise AppError(tr("소리가 나는 트랙이 없습니다. 음소거와 솔로를 확인하세요."))
    paths = list(dict.fromkeys(clip.source.pcm.path for _track, clip in clips))
    uses = {path: [i for i, (_track, clip) in enumerate(clips) if clip.source.pcm.path == path] for path in paths}
    lines = [f"[{number}:a]asplit={len(uses[path])}" + "".join(f"[s{i}]" for i in uses[path])
             for number, path in enumerate(paths)]
    for index, (track, clip) in enumerate(clips):
        chain = [f"atrim=start_sample={clip.start}:end_sample={clip.end}", "asetpts=PTS-STARTPTS", "aformat=sample_fmts=fltp"]
        if clip.fade_in:
            chain.append(f"afade=t=in:ss=0:ns={clip.fade_in}")
        if clip.fade_out:
            chain.append(f"afade=t=out:ss={clip.frames - clip.fade_out}:ns={clip.fade_out}")
        chain += [f"volume={track.volume / 100:.4f}:precision=float", f"adelay=delays={clip.offset}S:all=1"]
        lines.append(f"[s{index}]" + ",".join(chain) + f"[c{index}]")
    # Tracks add up without being turned down; only peaks above full scale are held back.
    lines.append("".join(f"[c{i}]" for i in range(len(clips))) + f"amix=inputs={len(clips)}:normalize=0:dropout_transition=0,"
                 "alimiter=limit=0.97:attack=5:release=60:level=false:latency=true[out]")
    return paths, ";\n".join(lines)


def render(mix: Mix, output: Path, runner: ProcessRunner) -> Path:
    paths, text = graph(mix)
    script = output.with_suffix(".graph")
    try:
        # A file, since a mix of many clips exceeds the longest Windows command line.
        script.write_text(text, encoding="utf-8")
        command = [str(backend._executable("ffmpeg")), "-hide_banner", "-loglevel", "error", "-nostdin", "-y"]
        for path in paths:
            command += ["-i", str(path)]
        runner.run(command + ["-/filter_complex", str(script), "-map", "[out]", "-c:a", "pcm_s16le",
                              "-ar", str(RATE), "-ac", "2", str(output)])
    except BaseException:
        output.unlink(missing_ok=True)
        raise
    finally:
        script.unlink(missing_ok=True)
    return output
