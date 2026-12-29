"""Sample-accurate PCM playback through Qt Multimedia, on a thread of its own.

Opening a sound device can take most of a second, for example with Bluetooth, so
no device call is made on the interface thread. A loop is one stream that wraps
around, which leaves no gap; positions always describe a single pass.
"""

from __future__ import annotations

import atexit
from collections.abc import Callable
from concurrent.futures import Future
from pathlib import Path
import time

from PySide6.QtCore import QIODevice, QObject, Qt, QThread, QTimer, Signal, Slot
from PySide6.QtMultimedia import QAudio, QAudioFormat, QAudioSink, QMediaDevices
from shiboken6 import delete

from backend import AppError
from i18n import tr
from scene_waveform import PcmFile


_BUFFER_SECONDS = .2
_REPORT_MS = 20


class _Stream(QIODevice):
    """Feeds a device from PCM and remembers which part of the cue each frame came from."""

    def __init__(self, pcm: PcmFile, start: int, end: int, loop: bool) -> None:
        super().__init__()
        self._data, self._width = pcm.data, 2 * pcm.channels
        self._frames, self._at, self.end, self.loop = pcm.frames, start, end, loop
        self.delivered = 0
        self.passes = [(0, start)]  # Delivered frames, and the source frame that followed them.
        self.held = False
        self.open(QIODevice.OpenModeFlag.ReadOnly | QIODevice.OpenModeFlag.Unbuffered)

    def isSequential(self) -> bool:
        return True

    def bytesAvailable(self) -> int:
        if self.held:
            return 0
        return (self._frames if self.loop else max(0, self.end - self._at)) * self._width

    def writeData(self, _data) -> int:
        return -1

    def readData(self, size: int) -> bytes:
        wanted, parts = size // self._width, []
        while wanted > 0 and not self.held:
            if self._at >= self.end:
                if not self.loop:
                    break
                self._at, self.end = 0, self._frames
                self.passes.append((self.delivered, 0))
            count = min(wanted, self.end - self._at)
            parts.append(self._data[self._at * self._width:(self._at + count) * self._width])
            self._at += count
            self.delivered += count
            wanted -= count
        return b"".join(parts)

    def source_frame(self, heard: int) -> int:
        """Where in the cue the listener is after hearing that many frames."""
        for started, frame in reversed(self.passes):
            if started <= heard:
                return min(self.end, frame + heard - started)
        return self.passes[0][1]


class _Engine(QObject):
    """Runs device work on the audio thread."""

    _asked = Signal(object)

    def __init__(self) -> None:
        super().__init__()
        self._thread = QThread()
        self._thread.setObjectName("scene-audio-output")
        self.moveToThread(self._thread)
        self._asked.connect(self._perform, Qt.ConnectionType.QueuedConnection)
        atexit.register(self.stop)  # Qt aborts the process if the thread outlives it.
        self._thread.start(QThread.Priority.TimeCriticalPriority)

    @property
    def alive(self) -> bool:
        return self._thread.isRunning()

    def post(self, work: Callable[[], None]) -> None:
        self._asked.emit(work)

    def wait(self, work: Callable[[], None]) -> None:
        """Return once ``work`` has run, so that its file can be removed or replaced."""
        done: Future = Future()

        def perform() -> None:
            try:
                work()
            finally:
                done.set_result(None)

        if self.alive:
            self.post(perform)
            try:
                done.result(timeout=5)
            except TimeoutError:
                pass  # A device that hangs must not stop the show from going on.

    @Slot(object)
    def _perform(self, work: Callable[[], None]) -> None:
        work()

    def stop(self) -> None:
        self._thread.quit()
        self._thread.wait(3000)


_engine: _Engine | None = None


def _audio_engine() -> _Engine:
    global _engine
    if _engine is None or not _engine.alive:
        _engine = _Engine()
    return _engine


class _Voice:
    """One run of a cue on a device. ``start`` and what follows run on the audio thread."""

    def __init__(self, pcm: PcmFile, start: int, end: int, loop: bool, volume: float) -> None:
        self._pcm, self._volume = pcm, volume
        self._stream_from = start, end, loop
        self.first = start
        self.stream: _Stream | None = None
        self._sink: QAudioSink | None = None
        self._timers: list[QTimer] = []
        self._closed = False
        self._paused = False
        self._retried = 0.0
        # Written by the audio thread, read by the interface.
        self.heard = (0, 0.0)
        self.ended = False
        self.error = ""

    # Interface thread

    def position(self) -> int:
        """The source frame being heard, carried on between the device's reports."""
        stream = self.stream
        if stream is None:
            return self.first
        frames, reported = self.heard
        if reported:
            frames += int(min(.1, time.perf_counter() - reported) * self._pcm.rate)
        return stream.end if self.ended else stream.source_frame(min(frames, stream.delivered))

    # Audio thread

    def start(self) -> None:
        if self._closed:
            return
        self.stream = _Stream(self._pcm, *self._stream_from)
        report, finish = QTimer(), QTimer()
        report.setInterval(_REPORT_MS)
        report.timeout.connect(self._report)
        finish.setSingleShot(True)
        finish.setTimerType(Qt.TimerType.PreciseTimer)
        finish.timeout.connect(self._finish)
        self._timers = [report, finish]
        self._open_device()

    def _open_device(self) -> None:
        device = QMediaDevices.defaultAudioOutput()
        if device.isNull():
            self.error = no_device()
            return
        form = QAudioFormat()
        form.setSampleRate(self._pcm.rate)
        form.setChannelCount(self._pcm.channels)
        form.setSampleFormat(QAudioFormat.SampleFormat.Int16)
        self._sink = QAudioSink(device, form)
        self._sink.setBufferSize(int(self._pcm.rate * _BUFFER_SECONDS) * 2 * self._pcm.channels)
        self._sink.setVolume(self._volume)
        self._sink.stateChanged.connect(self._changed)
        self._sink.start(self.stream)
        if self._paused:
            self._sink.suspend()
        else:
            self._timers[0].start()

    def _changed(self, state: QAudio.State) -> None:
        if self._closed or self._sink is None:
            return
        if state == QAudio.State.IdleState and not self.stream.loop and not self.stream.bytesAvailable() and not self.stream.held:
            self._finish()
        elif state == QAudio.State.StoppedState and self._sink.error() != QAudio.Error.NoError:
            # Unplugged or switched off: go on at once with the device that is now the default.
            QTimer.singleShot(0, self._timers[0], self._move_to_default_device)

    def _move_to_default_device(self) -> None:
        now = time.monotonic()
        if self._closed or self.ended:
            return
        if now - self._retried < 2:
            self.error = tr("소리 출력 장치를 사용할 수 없습니다. 연결을 확인한 뒤 다시 재생하세요.")
            self._timers[0].stop()
            return
        self._retried = now
        _start, end, _loop = self._stream_from
        at, loop = self.stream.source_frame(self.heard[0]), self.stream.loop
        self._drop_sink()
        self.stream, self.heard = _Stream(self._pcm, at, end, loop), (0, 0.0)
        self._open_device()

    def _report(self) -> None:
        if self._sink is not None:
            self.heard = (self._sink.processedUSecs() * self._pcm.rate // 1_000_000, time.perf_counter())

    def _finish(self) -> None:
        self.ended = True
        self._timers[0].stop()
        QTimer.singleShot(0, self._timers[0], self._drop_sink)  # The device may be the one reporting this.

    def pause(self) -> None:
        self._paused = True
        if self._sink is not None:
            self._timers[0].stop()
            self._sink.suspend()
            self.heard = (self._sink.processedUSecs() * self._pcm.rate // 1_000_000, 0.0)

    def resume(self) -> None:
        self._paused = False
        if self._sink is not None:
            self._sink.resume()
            self._timers[0].start()

    def set_volume(self, volume: float) -> None:
        self._volume = volume
        if self._sink is not None:
            self._sink.setVolume(volume)

    def set_loop(self, loop: bool) -> None:
        stream = self.stream
        if stream is None:
            self._stream_from = *self._stream_from[:2], loop
            return
        stream.loop, stream.held = loop, False
        self._timers[1].stop()
        if not loop and self._sink is not None:
            self._report()
            wrapped = stream.passes[-1][0] - self.heard[0]
            if len(stream.passes) > 1 and wrapped > 0:
                # The next pass is already waiting in the device: end where it would begin.
                stream.held = True
                self._timers[1].start(max(0, wrapped * 1000 // self._pcm.rate))

    def _drop_sink(self) -> None:
        """Destroy the device, then its stream, here and now.

        Left to deleteLater() and Python, the interface thread could free the
        stream while this thread still takes down the device that reads it.
        """
        sink, self._sink = self._sink, None
        if sink is not None:
            sink.reset()
            delete(sink)
            delete(self.stream)  # Its Python part keeps answering position().

    def close(self) -> None:
        self._closed = True
        for timer in self._timers:
            timer.stop()
        self._drop_sink()
        self._timers = []


def no_device() -> str:
    return tr("소리 출력 장치를 찾을 수 없습니다. 스피커나 헤드폰 연결을 확인하세요.")


class PcmPlayer:
    """Plays one 16-bit WAV. Every method returns at once except ``close``."""

    def __init__(self) -> None:
        self.path: Path | None = None
        self.duration = 0.0
        self._pcm: PcmFile | None = None
        self._voice: _Voice | None = None
        self._start = 0
        self._mode = "stopped"
        self._volume = 1.0
        self._loop = False

    def open(self, path: Path) -> None:
        self.close()
        if not Path(path).is_file():
            raise AppError(tr("음원 파일을 찾을 수 없습니다.\n{path}", path=path))
        self._pcm = PcmFile(path)
        self.path, self.duration = Path(path), self._pcm.frames / self._pcm.rate

    @property
    def loop(self) -> bool:
        return self._loop

    @loop.setter
    def loop(self, loop: bool) -> None:
        if loop != self._loop:
            self._loop = loop
            if (voice := self._voice) is not None:
                _audio_engine().post(lambda: voice.set_loop(loop))

    def play(self, until: float | None = None) -> None:
        if self._pcm is None:
            return
        voice = self._voice
        if voice is not None and until is None and not voice.ended:
            if self._mode == "paused":
                _audio_engine().post(voice.resume)
            self._mode = "playing"
            return
        if QMediaDevices.defaultAudioOutput().isNull():
            raise AppError(no_device())
        self._drop_voice()
        end = self._pcm.frames if until is None else self._frame(until)
        voice = self._voice = _Voice(self._pcm, min(self._start, end), end, self._loop and until is None, self._volume)
        _audio_engine().post(voice.start)
        self._mode = "playing"

    def pause(self) -> None:
        if self._mode == "playing" and self._voice is not None:
            _audio_engine().post(self._voice.pause)
            self._mode = "paused"

    def stop(self) -> None:
        self._drop_voice()
        self._start, self._mode = 0, "stopped"

    def seek(self, seconds: float, playing: bool = False) -> None:
        if self._pcm is None:
            return
        self._drop_voice()
        self._start = self._frame(seconds)
        self._mode = "stopped"
        if playing:
            self.play()

    def _frame(self, seconds: float) -> int:
        return max(0, min(self._pcm.frames, round(seconds * self._pcm.rate)))

    def set_volume(self, percent: float) -> None:
        self._volume = max(0.0, min(100.0, percent)) / 100
        if (voice := self._voice) is not None:
            volume = self._volume
            _audio_engine().post(lambda: voice.set_volume(volume))

    def position(self) -> float:
        if self._pcm is None:
            return 0.0
        return (self._voice.position() if self._voice is not None else self._start) / self._pcm.rate

    def mode(self) -> str:
        """``playing``, ``paused`` or ``stopped``, also after the cue ran out by itself."""
        voice = self._voice
        if voice is not None and voice.error:
            raise AppError(voice.error)
        return "stopped" if voice is not None and voice.ended else self._mode

    def _drop_voice(self, *, wait: bool = False) -> None:
        voice, self._voice = self._voice, None
        if voice is not None:
            (_audio_engine().wait if wait else _audio_engine().post)(voice.close)

    def close(self) -> None:
        """Release the device and the file."""
        self._drop_voice(wait=True)
        if self._pcm is not None:
            self._pcm.close()
            self._pcm = None
        self.path, self.duration = None, 0.0
        self._start, self._mode = 0, "stopped"
