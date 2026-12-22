"""Match the loudness of a show's BGM, or of its SFX, by converting the files.

Loudness is EBU R128 integrated loudness (LUFS) measured by FFmpeg, which follows
what an audience hears more closely than peak height. A batch encodes every file
before it replaces the first one, so cancelling or failing leaves the show as it was.
"""

from __future__ import annotations

from array import array
from collections.abc import Callable, Iterable, Sequence
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from dataclasses import dataclass, replace
import math
import os
from pathlib import Path
import re
from statistics import median
import tempfile
import threading
import uuid

import backend
from backend import AppError, Cancelled, ProcessRunner
from i18n import tr
from scene_library import BACKUP_FOLDER, Replacement, converted_path, replace_media, restore_media, work_folder


TOLERANCE = 0.5           # LU; closer files are left alone to avoid re-encoding them.
PEAK_CEILING = -1.0       # dBFS, leaving room for MP3 reconstruction overshoot.
MAX_LIMITING = 12.0       # dB of peaks a limiter may hold back before it is audible.
TARGET_RANGE = (-40.0, -5.0)
SILENT = -70.0
_THUMB_RATE = 8000
_THUMB_POINTS = 400
_SHORT_SECONDS = 3.0


@dataclass(frozen=True)
class Loudness:
    level: float
    peak: float
    seconds: float
    # Peak height (0…1) at evenly spaced moments, for the overview waveform.
    shape: tuple[float, ...] = ()

    @property
    def silent(self) -> bool:
        return self.level <= SILENT or not math.isfinite(self.peak)


@dataclass(frozen=True)
class Track:
    path: Path
    category: str | None
    amplification: float = 100
    loudness: Loudness | None = None
    error: str = ""

    @property
    def measurable(self) -> bool:
        return self.loudness is not None and not self.loudness.silent


@dataclass(frozen=True)
class Plan:
    track: Track
    gain: float
    limited: bool
    skip: bool


class BatchRunner:
    """Several cancellable FFmpeg processes that share one cancel button."""

    def __init__(self, emit: Callable[[str, object], None]) -> None:
        self.emit = emit
        self._cancelled = threading.Event()
        self._lock = threading.Lock()
        self._active: set[ProcessRunner] = set()

    @property
    def cancelled(self) -> bool:
        return self._cancelled.is_set()

    def cancel(self) -> None:
        self._cancelled.set()
        with self._lock:
            active = list(self._active)
        for runner in active:
            runner.cancel()

    def check_cancelled(self) -> None:
        if self.cancelled:
            raise Cancelled(tr("작업을 취소했습니다."))

    def map(self, function: Callable[[object, ProcessRunner], object], items: Sequence[object]) -> list:
        """Run ``function(item, runner)`` in parallel, reporting progress in order of completion."""
        done = 0

        def work(item):
            nonlocal done
            # Decoder messages are reported through errors, not the activity log.
            runner = ProcessRunner(lambda _kind, _payload: None)
            with self._lock:
                self.check_cancelled()
                self._active.add(runner)
            try:
                result = function(item, runner)
            finally:
                with self._lock:
                    self._active.discard(runner)
            with self._lock:
                done += 1
                self.emit("progress", 100 * done / len(items))
            return result

        # Leave processor time for the interface and for other software.
        workers = max(1, min(4, (os.cpu_count() or 2) // 2))
        with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="scene-loudness") as pool:
            futures = [pool.submit(work, item) for item in items]
            try:
                return [future.result() for future in futures]
            except BaseException:
                self.cancel_active(futures)
                raise

    def cancel_active(self, futures: Iterable) -> None:
        for future in futures:
            future.cancel()
        with self._lock:
            active = list(self._active)
        for runner in active:
            runner.cancel()


def _shape(raw: Path) -> tuple[tuple[float, ...], float]:
    samples = array("h")
    samples.frombytes(raw.read_bytes())
    if not samples:
        return (), 0.0
    step = max(1, math.ceil(len(samples) / _THUMB_POINTS))
    points = tuple(max(max(block), -min(block)) / 32768
                   for block in (samples[i:i + step] for i in range(0, len(samples), step)))
    return points, len(samples) / _THUMB_RATE


def _run_meter(path: Path, raw: Path, runner: ProcessRunner, *looping: str) -> tuple[float, float]:
    lines = runner.run([str(backend._executable("ffmpeg.exe")), "-hide_banner", "-loglevel", "info", "-nostats",
                        "-nostdin", "-y", *looping, "-i", str(path), "-filter_complex",
                        "[0:a:0]ebur128=peak=sample:framelog=quiet[measured]", "-map", "[measured]",
                        "-ac", "1", "-ar", str(_THUMB_RATE), "-f", "s16le", str(raw)])
    text = "\n".join(lines)
    level = re.findall(r"\bI:\s+(-?\d+(?:\.\d+)?|-inf|nan) LUFS", text)
    peak = re.findall(r"\bPeak:\s+(-?\d+(?:\.\d+)?|-inf|nan) dBFS", text)
    if not level or not peak:
        raise AppError(tr("음량을 측정하지 못했습니다: {name}", name=path.name))
    measured, highest = float(level[-1]), float(peak[-1])
    return (measured if math.isfinite(measured) else SILENT), highest


def measure(path: Path, runner: ProcessRunner) -> Loudness:
    """Measure one file. Very short effects are repeated to fill a metering window."""
    with tempfile.TemporaryDirectory(prefix="sceneapp-meter-", ignore_cleanup_errors=True) as folder:
        raw = Path(folder) / "overview.raw"
        level, peak = _run_meter(path, raw, runner)
        shape, seconds = _shape(raw)
        if 0 < seconds < _SHORT_SECONDS and math.isfinite(peak):
            # R128 needs 400 ms blocks: a gunshot alone reads as silence.
            repeats = math.ceil(_SHORT_SECONDS / seconds)
            level, _peak = _run_meter(path, Path(folder) / "repeated.raw", runner,
                                      "-stream_loop", str(repeats))
        return Loudness(level, peak, seconds, shape)


def analyze(tracks: Sequence[Track], batch: BatchRunner) -> list[Track]:
    """Measure every track; one damaged file is reported without stopping the rest."""
    def work(track, runner):
        try:
            return replace(track, loudness=measure(track.path, runner), error="")
        except Cancelled:
            raise
        except (AppError, OSError) as exc:
            return replace(track, loudness=None, error=str(exc))

    return batch.map(work, tracks)


def suggested_target(tracks: Iterable[Track]) -> float | None:
    """The middle track of a group: most files then need the smallest change."""
    levels = [track.loudness.level for track in tracks if track.measurable]
    if not levels:
        return None
    return max(TARGET_RANGE[0], min(TARGET_RANGE[1], round(median(levels), 1)))


def plan(track: Track, target: float) -> Plan | None:
    if not track.measurable:
        return None
    gain = target - track.loudness.level
    # Rounded meter values must not make a matched file look unmatched.
    skip = abs(gain) <= TOLERANCE + 1e-6
    headroom = PEAK_CEILING - track.loudness.peak
    limited = gain > headroom + 1e-6
    return Plan(track, min(gain, headroom + MAX_LIMITING) if limited else gain, limited and not skip, skip)


def _filters(gain: float, limited: bool) -> str:
    # Float samples keep a boosted peak intact until the limiter sees it.
    chain = f"aformat=sample_fmts=fltp,volume={gain:.2f}dB:precision=float"
    if limited:
        chain += f",alimiter=limit={10 ** (PEAK_CEILING / 20):.4f}:attack=5:release=60:level=false:latency=true"
    return chain


def _convert(item: Plan, target: float, output: Path, runner: ProcessRunner) -> Loudness:
    """Encode with the preparation mode's MP3 settings; correct for what a limiter took."""
    gain, limited = item.gain, item.limited
    ceiling = PEAK_CEILING - item.track.loudness.peak + MAX_LIMITING
    for attempt in range(3):
        runner.run(backend.mp3_command(item.track.path, output, filters=_filters(gain, limited), overwrite=True))
        if not output.is_file() or not output.stat().st_size:
            raise AppError(tr("FFmpeg가 MP3 결과 파일을 만들지 못했습니다."))
        result = measure(output, runner)
        missing = target - result.level
        if not limited or abs(missing) <= TOLERANCE or (missing > 0 and gain >= ceiling - .05):
            break
        gain = min(ceiling, gain + missing)
    return result


def match_loudness(plans: Sequence[Plan], target: float, batch: BatchRunner) -> list[tuple[Replacement, Track]]:
    """Convert every plan, then swap all files in; roll everything back on a failure."""
    pending = [item for item in plans if not item.skip or item.track.amplification != 100]
    outputs: dict[Path, Path] = {}
    owners: dict[Path, Path] = {}
    for item in pending:
        path = item.track.path
        output = converted_path(path)
        if owners.setdefault(output, path) != path or (output != path and output.exists()):
            raise AppError(tr("같은 이름의 MP3가 이미 있어 바꿀 수 없습니다.\n{path}", path=output))
    try:
        with ExitStack() as cleanup:
            folders: dict[Path, Path] = {}
            for item in pending:
                directory = item.track.path.parent
                if directory not in folders:
                    folders[directory] = cleanup.enter_context(work_folder(directory))
                outputs[item.track.path] = folders[directory] / f"{uuid.uuid4().hex}.mp3"
            batch.emit("status", tr("음파 크기를 맞춰 변환하는 중… ({count}개)", count=len(pending)))
            measured = batch.map(lambda item, runner: _convert(item, target, outputs[item.track.path], runner), pending)
            batch.check_cancelled()
            batch.emit("status", tr("변환한 파일로 바꾸는 중…"))
            return _publish(pending, measured, outputs)
    except OSError as exc:
        raise AppError(tr("음원 폴더에 파일을 쓸 수 없습니다.\n{error}", error=exc)) from exc


def _publish(pending: Sequence[Plan], measured: Sequence[Loudness],
             outputs: dict[Path, Path]) -> list[tuple[Replacement, Track]]:
    finished: list[tuple[Replacement, Track]] = []
    try:
        for item, loudness in zip(pending, measured):
            # The match is now in the file, so an older per-file boost would undo it.
            change = replace_media(item.track.path, outputs[item.track.path], reset_amplification=True)
            finished.append((change, replace(item.track, path=change.output, amplification=100,
                                             loudness=loudness, error="")))
    except BaseException as exc:
        problems = undo([change for change, _track in finished])
        if isinstance(exc, (AppError, OSError)):
            detail = "\n".join([str(exc), *problems])
            if problems:
                raise AppError(tr("파일을 바꾸지 못했고 일부는 되돌리지 못했습니다. 원본은 {folder} 폴더에 있습니다.\n{error}",
                                  folder=BACKUP_FOLDER, error=detail)) from exc
            raise AppError(tr("파일을 바꾸지 못해 모두 원래대로 되돌렸습니다.\n{error}", error=detail)) from exc
        raise
    return finished


def undo(changes: Sequence[Replacement]) -> list[str]:
    """Restore as many files as possible; return a message for each that could not be."""
    problems = []
    for change in reversed(changes):
        try:
            restore_media(change)
        except (AppError, OSError) as exc:
            problems.append(str(exc))
    return problems
