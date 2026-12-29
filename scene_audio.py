"""Stage playback without its interface: preparing sound, transports and cue rules.

Volume changes only this application's own streams, never the system mixer. All
methods belong on the interface thread; preparing sound and the devices have
threads of their own.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import asdict, dataclass
from decimal import Decimal
import hashlib
from pathlib import Path
import queue
import re
import subprocess
import tempfile
import threading
import time

from backend import AppError, _creation_flags, ffmpeg_path
from i18n import tr
import scene_cache
from scene_library import (AUDIO_EXTENSIONS, BGM, SFX, VIDEO_EXTENSIONS, TrackSettings, bounded_number, category_of,
                           cue_number, file_signature, list_media, read_directory_settings, set_category, write_track_entry)
from scene_player import PcmPlayer
import scene_waveform as wave


@dataclass(frozen=True)
class Rendition:
    """How a source is prepared for playback; the source itself never changes."""
    amplification: float = 100
    skip_silence: bool = False


class AudioPreparation:
    """Decodes a show's cues to PCM in a worker, so that every cue starts at once.

    A per-session cache avoids modifying sources or accumulating a permanent copy
    of an entire show. ``deliver`` is called on the worker with the path, the
    rendition, the prepared file or None, and an error text.
    """

    def __init__(self, deliver: Callable[[Path, Rendition, Path | None, str], None]) -> None:
        self._deliver = deliver
        self._jobs: queue.PriorityQueue = queue.PriorityQueue()
        self._counter = 0
        self._closed = threading.Event()
        self._lock = threading.Lock()
        # Prepared copies, with the signature of the source each was made from.
        self._prepared: dict[tuple[Path, Rendition], tuple[Path, tuple[int, int]]] = {}
        self._queued: set[tuple[Path, Rendition]] = set()
        self._running: tuple[Path, Rendition] | None = None
        self._process: subprocess.Popen | None = None
        self._directory = scene_cache.new_directory()
        self._worker = threading.Thread(target=self._run, name="scene-audio-cache", daemon=True)
        self._worker.start()

    def cached(self, path: Path, rendition: Rendition = Rendition()) -> Path | None:
        """The file to play for a cue, if it is ready and its source has not changed."""
        with self._lock:
            found = self._prepared.get((path, rendition))
        if found is None:
            return None
        prepared, signature = found
        try:
            return prepared if file_signature(path) == signature and prepared.is_file() else None
        except OSError:
            return None

    def request(self, path: Path, rendition: Rendition = Rendition(), *, urgent: bool = False) -> None:
        key = (path, rendition)
        with self._lock:
            if self._closed.is_set() or key == self._running or (key in self._queued and not urgent):
                return
            self._queued.add(key)
            self._counter += 1
            self._jobs.put((0 if urgent else 10, self._counter, key))

    def discard_pending(self) -> None:
        """Forget queued work and release the source being decoded.

        Used when another folder replaces this show, or when the editor needs to
        rewrite the files. A later request simply prepares them again.
        """
        with self._lock:
            self._queued.clear()
            self._terminate()

    def _terminate(self) -> None:
        if self._process is not None and self._process.poll() is None:
            try:
                self._process.terminate()
            except OSError:
                pass

    def _run(self) -> None:
        try:
            scene_cache.clear_abandoned(self._directory.parent)
            while True:
                _priority, _counter, key = self._jobs.get()
                if self._closed.is_set():
                    return
                with self._lock:
                    if key not in self._queued:
                        continue  # Discarded, or already handled by an urgent request.
                    self._queued.discard(key)
                    self._running = key
                result, error = self.cached(*key), ""
                if result is None:
                    try:
                        result = self._prepare(*key)
                    except (OSError, AppError) as exc:
                        error = str(exc)
                with self._lock:
                    self._running = None
                if not self._closed.is_set():
                    self._deliver(*key, result, error)
        finally:
            scene_cache.clear(self._directory)

    def _prepare(self, path: Path, rendition: Rendition) -> Path:
        signature = file_signature(path)
        result = path
        # A plain 16-bit WAV is played as it is.
        if rendition != Rendition() or path.suffix.lower() != ".wav" or not wave.is_pcm(path):
            identity = str(path) + repr(signature) + repr(rendition)
            result = self._directory / (hashlib.sha256(identity.encode("utf-8")).hexdigest() + ".wav")
            try:
                self._decode(path, rendition, result)
                if rendition.skip_silence:
                    self._skip_silence(result)
            except BaseException:
                result.unlink(missing_ok=True)
                raise
        with self._lock:
            superseded = self._prepared.get((path, rendition), (result,))[0]
            self._prepared[path, rendition] = result, signature
        if superseded not in (result, path):
            try:
                superseded.unlink(missing_ok=True)
            except OSError:
                pass  # Still open in the player; removed with the session.
        return result

    def _decode(self, path: Path, rendition: Rendition, output: Path) -> None:
        executable = ffmpeg_path()
        if not executable.is_file():
            raise AppError(tr("음원 준비에 필요한 FFmpeg를 찾을 수 없습니다.\n{path}", path=executable))
        command = [str(executable), "-hide_banner", "-loglevel", "error", "-nostdin", "-y", "-i", str(path),
                   "-map", "0:a:0", "-vn"]
        if rendition.amplification != 100:
            command += ["-af", f"volume={rendition.amplification / 100:g}"]
        command += ["-c:a", "pcm_s16le", "-ar", "44100", "-ac", "2", str(output)]
        # A temporary diagnostic file avoids a full PIPE or unbounded stderr
        # memory if a damaged input repeats decoder messages.
        with tempfile.TemporaryFile() as diagnostics:
            with self._lock:
                if self._closed.is_set():
                    raise AppError(tr("작업을 취소했습니다."))
                process = self._process = subprocess.Popen(command, stdout=subprocess.DEVNULL, stderr=diagnostics,
                                                           creationflags=_creation_flags())
            code = process.wait()
            with self._lock:
                self._process = None
            diagnostics.seek(0)
            detail = diagnostics.read(4096).decode("utf-8", errors="replace").strip()
        if code or not output.is_file() or output.stat().st_size <= 44:
            raise AppError(tr("음원을 준비하지 못했습니다: {name}\n{detail}", name=path.name,
                              detail=detail or tr("오디오 트랙을 확인하세요.")))

    @staticmethod
    def _skip_silence(decoded: Path) -> None:
        pcm, trimmed = wave.PcmFile(decoded), decoded.with_suffix(".tmp")
        try:
            whole = (wave.Segment(0, pcm.frames),)
            cue = wave.crop(whole, *wave.sounding_range(pcm, whole))
            if cue == whole:
                return
            wave.write_wav(pcm, cue, trimmed)
        except BaseException:
            trimmed.unlink(missing_ok=True)
            raise
        finally:
            pcm.close()
        trimmed.replace(decoded)

    def close(self) -> None:
        self._closed.set()
        self._jobs.put((-1, 0, None))  # Wakes the worker, which clears the cache.
        with self._lock:
            self._terminate()


class AudioTransport:
    """Single-track transport whose fades are invalidated by later operator input."""

    def __init__(self, scheduler, player=None, *, clock: Callable[[], float] = time.monotonic,
                 on_change: Callable[[], None] | None = None,
                 on_error: Callable[[Exception], None] | None = None) -> None:
        self.scheduler = scheduler
        self.player = player or PcmPlayer()
        self.clock = clock
        self.on_change = on_change or (lambda: None)
        self.on_error = on_error
        self.path: Path | None = None
        self.state = "stopped"
        self.volume = 100.0
        self.loop = False
        self._opened: Path | None = None  # The prepared copy that is really open.
        self._fade_id = None
        self._generation = 0

    def cancel_fade(self) -> None:
        self._generation += 1
        if self._fade_id is not None:
            self.scheduler.after_cancel(self._fade_id)
            self._fade_id = None

    def _apply_volume(self, value: float) -> None:
        self.player.set_volume(value)
        self.volume = value
        self.on_change()

    def set_volume(self, value: float) -> None:
        value = bounded_number(value, tr("볼륨"), 0, 100)
        self.cancel_fade()
        self._apply_volume(value)

    def set_loop(self, loop: bool) -> None:
        """Repeat from now on, or finish the pass being played. Neither interrupts the sound."""
        self.loop = self.player.loop = loop
        self.on_change()

    @property
    def ended(self) -> bool:
        """Whether the cue ran out by itself."""
        return self.state == "playing" and self.player.mode() == "stopped"

    def play(self, path: Path | None = None, volume: float | None = None, loop: bool | None = None, *,
             sound: Path | None = None) -> None:
        """Start or resume ``path``, whose prepared copy is ``sound``."""
        self.cancel_fade()
        if loop is not None:
            self.loop = loop
        sound = sound or path
        # A newer copy never interrupts what the audience is hearing.
        if path is not None and (path != self.path or (self.state == "stopped" and sound != self._opened)):
            self.path = self._opened = None
            self.state = "stopped"
            self.player.open(sound)
            self.path, self._opened = path, sound
        if self.path is None:
            raise AppError(tr("재생할 음원을 선택하세요."))
        if volume is not None:
            self._apply_volume(bounded_number(volume, tr("볼륨"), 0, 100))
        if self.state == "stopped":
            self.player.seek(0)
        self.player.loop = self.loop
        self.player.play()
        self.state = "playing"
        self.on_change()

    def pause(self) -> None:
        self.cancel_fade()
        if self.path and self.state == "playing":
            self.player.pause()
            self.state = "paused"
            self.on_change()

    def stop(self) -> None:
        self.cancel_fade()
        self.player.stop()
        self.state = "stopped"
        self.on_change()

    def finish(self) -> None:
        """Note that the cue ran out; its last position stays on display."""
        self.cancel_fade()
        self.state = "stopped"
        self.on_change()

    def seek(self, seconds: float) -> None:
        if self.path:
            seconds = bounded_number(seconds, tr("재생 위치"), 0, self.player.duration)
            self.player.seek(seconds, self.state == "playing")

    def fade(self, start: float, end: float, seconds: float, *, stop_at_zero: bool = False) -> None:
        start = bounded_number(start, tr("시작 볼륨"), 0, 100)
        end = bounded_number(end, tr("종료 볼륨"), 0, 100)
        seconds = bounded_number(seconds, tr("페이드 시간"), 0, 600)
        if self.path is None:
            raise AppError(tr("페이드할 음원을 먼저 재생하세요."))
        self.cancel_fade()
        self._apply_volume(start)
        generation, started = self._generation, self.clock()

        def tick() -> None:
            if generation != self._generation:
                return
            self._fade_id = None
            try:
                fraction = min(1.0, max(0.0, (self.clock() - started) / seconds)) if seconds else 1.0
                self._apply_volume(start + (end - start) * fraction)
                if fraction < 1:
                    self._fade_id = self.scheduler.after(30, tick)
                elif stop_at_zero and end == 0:
                    self.stop()
            except Exception as exc:
                self.cancel_fade()
                if self.on_error is None:
                    raise
                self.on_error(exc)

        tick()

    def close(self) -> None:
        self.cancel_fade()
        self.player.close()
        self.path = self._opened = None
        self.state = "stopped"


def format_time(seconds: float) -> str:
    seconds = max(0, int(seconds))
    return f"{seconds // 60}:{seconds % 60:02d}"


@dataclass
class _Waiting:
    """A cue that was started before its sound was ready."""
    action: str
    path: Path
    value: float | None
    rendition: Rendition


class CueDeck:
    """A show's cues and everything that sounds: one main cue, any number of SFX, or a video.

    The interface sets the ``on_…`` hooks. ``on_video`` starts a video and
    ``on_video_action`` controls it; both are None without a projector.
    """

    def __init__(self, scheduler, preparation, *, player_factory: Callable[[], object] = PcmPlayer,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self.scheduler, self.preparation = scheduler, preparation
        self._player_factory, self._clock = player_factory, clock
        self.folder: Path | None = None
        self.tracks: list[Path] = []
        self.overrides: dict[str, dict] = {}
        self.defaults = TrackSettings()
        self.selected: Path | None = None
        self.on_select: Callable[[Path], None] = lambda path: None
        self.on_change: Callable[[], None] = lambda: None  # Anything that sounds changed.
        self.on_note: Callable[[str], None] = lambda text: None  # A remark beside the folder; "" clears it.
        self.on_error: Callable[[Exception], None] = lambda error: None
        self.on_video: Callable[[Path], None] | None = None
        self.on_video_action: Callable[[str, Path, float | None], None] | None = None
        self.video: Path | None = None  # The video on the projector.
        self.transport = self._new_transport()
        # SFX sound over the main cue: each has its own device until it ends.
        self.effects: dict[Path, AudioTransport] = {}
        self._waiting: _Waiting | None = None
        self._waiting_effects: dict[Path, _Waiting] = {}

    def _new_transport(self) -> AudioTransport:
        return AudioTransport(self.scheduler, self._player_factory(), clock=self._clock, on_change=lambda: self.on_change(),
                              on_error=lambda error: self.on_error(error))

    # The show -------------------------------------------------------------------

    def load(self, folder: Path) -> None:
        """Read a show; a damaged settings file leaves the current one unchanged."""
        folder = Path(folder).resolve()
        tracks = list_media(folder)
        overrides: dict[str, dict] = {}
        for directory in sorted({folder, *(path.parent for path in tracks)}):
            for name, data in read_directory_settings(directory, self.defaults).items():
                overrides[(directory.relative_to(folder) / name).as_posix()] = data
        if self.folder != folder:
            # Prepare this show now instead of finishing the previous one first.
            self.preparation.discard_pending()
        self.folder, self.tracks, self.overrides = folder, tracks, overrides
        if self.selected not in tracks:
            self.selected = None
        self._waiting = None
        self._waiting_effects.clear()
        self.prepare_all()

    def prepare_all(self) -> None:
        for path in self.tracks:
            self.prepare(path)

    def prepare(self, path: Path, *, urgent: bool = False) -> None:
        if path.suffix.lower() in AUDIO_EXTENSIONS:
            self.preparation.request(path, self.rendition(path), urgent=urgent)

    def key(self, path: Path) -> str:
        """A cue's name relative to the show folder."""
        return path.relative_to(self.folder).as_posix() if self._in_show(path) else path.name

    def _in_show(self, path: Path) -> bool:
        return self.folder is not None and path.is_relative_to(self.folder)

    # Settings of one cue ----------------------------------------------------------

    def entry(self, path: Path) -> dict | None:
        if self._in_show(path):
            return self.overrides.get(self.key(path))
        # Playback can continue from a previous show after choosing a new
        # folder. Its settings still belong to its actual source directory.
        return read_directory_settings(path.parent, self.defaults).get(path.name)

    def settings(self, path: Path) -> TrackSettings:
        return TrackSettings.from_dict(self.entry(path), self.defaults)

    def category(self, path: Path) -> str | None:
        return category_of(path, self.entry(path))

    def rendition(self, path: Path) -> Rendition:
        settings = self.settings(path)
        return Rendition(settings.amplification, settings.skip_silence)

    def _remember(self, path: Path, entry: dict | None) -> None:
        if self._in_show(path):
            if entry:
                self.overrides[self.key(path)] = entry
            else:
                self.overrides.pop(self.key(path), None)

    def save_settings(self, path: Path, values: dict | None) -> None:
        """Keep same-name cues independent and retain per-directory settings files."""
        previous = read_directory_settings(path.parent, self.defaults).get(path.name, {})
        entry = {} if values is None else asdict(TrackSettings.from_dict(values))
        # Without its own choice a cue follows the app setting.
        if values is None or "skip_silence" not in values:
            entry.pop("skip_silence", None)
        # Volume defaults, looping and the BGM/SFX tag are separate choices.
        entry.pop("loop", None)
        if (values if values is not None and "loop" in values else previous).get("loop"):
            entry["loop"] = True
        if "category" in previous:
            entry["category"] = previous["category"]
        write_track_entry(path, entry)
        self._remember(path, entry)
        self._apply_loop(path)
        self.prepare(path, urgent=True)

    def tag(self, path: Path, category: str | None) -> None:
        self._remember(path, set_category(path, category))

    def toggle_loop(self, path: Path) -> None:
        """Remember the choice for this cue and apply it to a cue already sounding."""
        entry = dict(read_directory_settings(path.parent, self.defaults).get(path.name, {}))
        if entry.pop("loop", False) is not True:
            entry["loop"] = True
        write_track_entry(path, entry)
        self._remember(path, entry)
        self._apply_loop(path)

    def _apply_loop(self, path: Path) -> None:
        loop = self.settings(path).loop
        for transport in (self.transport, self.effects.get(path)):
            if transport is not None and transport.path == path and transport.state != "stopped" and transport.loop != loop:
                transport.set_loop(loop)

    def current(self) -> Path | None:
        """The audio cue that the panel under the list describes."""
        if self.video is not None:
            return None
        path = self.transport.path if self.transport.state != "stopped" else self.selected or self.transport.path
        return path if path is not None and path.suffix.lower() in AUDIO_EXTENSIONS else None

    # Finding a cue ------------------------------------------------------------------

    def resolve(self, target: str) -> Path | None:
        """Find a script's target by path, file name or number."""
        if not target:
            return self.video or self.transport.path or self.selected
        target = target.strip().replace("\\", "/")
        if "/" in target and self.folder:
            wanted = target.removeprefix("./").casefold()
            qualified = [p for p in self.tracks if wanted in (
                self.key(p).casefold(), Path(self.key(p)).with_suffix("").as_posix().casefold())]
            if len(qualified) == 1:
                return qualified[0]
        name = target.casefold()
        matches = [p for p in self.tracks if name in (p.name.casefold(), p.stem.casefold())]
        # Matching loudness or cutting turns a WAV cue into an MP3 of the same name.
        if not matches and Path(name).suffix in AUDIO_EXTENSIONS:
            matches = [p for p in self.tracks if p.stem.casefold() == Path(name).stem and p.suffix.lower() == ".mp3"]
        if len(matches) > 1:
            raise AppError(tr("같은 이름의 음원이 여러 개입니다: {target}\n하위 폴더를 포함한 파일명을 지정하세요. (예: 오프닝/{name})",
                              target=target, name=matches[0].name))
        if matches:
            return matches[0]
        numbered = re.fullmatch(r"(bgm|sfx)?\s*([0-9]+(?:\.[0-9]+)?)", target, re.IGNORECASE)
        if numbered:
            number = Decimal(numbered[2])
            # A bare number means BGM, as before; it reaches an SFX only if no BGM has it.
            for category in ([numbered[1].lower()] if numbered[1] else (BGM, SFX)):
                matches = [p for p in self.tracks if cue_number(p, category) == number]
                if len(matches) > 1:
                    raise AppError(tr("{category} {number}번이 여러 개입니다. 정확한 파일명을 지정하세요.",
                                      category=category.upper(), number=numbered[2]))
                if matches:
                    return matches[0]
        raise AppError(tr("연결한 음원을 찾을 수 없습니다: {target}\n음원 폴더와 BGM 번호를 확인하세요.", target=target))

    # Performing -----------------------------------------------------------------------

    def execute(self, action: str, target: str = "", value: float | None = None) -> None:
        """Run a cue from the script or the main controls."""
        aliases = {"fadein": "fade_in", "fadeout": "fade_out", "resume": "play"}
        action = aliases.get(action, action)
        if action not in {"play", "pause", "stop", "fade_in", "fade_out", "volume", "seek"}:
            raise AppError(tr("지원하지 않는 음원 동작입니다: {action}", action=action))
        path = self.resolve(target)
        if path is None:
            raise AppError(tr("음원 폴더에서 재생할 음원을 선택하세요."))
        self.perform(action, path, value)

    def _select(self, path: Path) -> None:
        self.selected = path
        self.on_select(path)

    def _wait_for_sound(self, action: str, path: Path, value: float | None) -> _Waiting:
        waiting = _Waiting(action, path, value, self.rendition(path))
        self._select(path)
        self.on_note(tr("음원 준비 중 · {name} (준비되면 재생합니다. ■로 취소)", name=path.name))
        self.preparation.request(path, waiting.rendition, urgent=True)
        return waiting

    def perform(self, action: str, path: Path, value: float | None = None) -> None:
        if action in {"volume", "seek"}:
            value = bounded_number(value, tr("볼륨") if action == "volume" else tr("재생 위치"), 0,
                                   100 if action == "volume" else float("inf"))
        if self._is_effect(path):
            self._perform_effect(action, path, value)
            return
        starting = action in {"play", "fade_in"}
        if self._waiting is not None and (starting or action in {"stop", "pause"}):
            # Any later GO supersedes a cue that is still waiting, also one that is
            # already prepared or a projector video.
            waiting, self._waiting = self._waiting, None
            self.on_note("")
            if not starting and waiting.path == path and self.transport.path != path:
                self.on_note(tr("재생 대기 취소"))
                return
        if path.suffix.lower() in VIDEO_EXTENSIONS:
            self._perform_video(action, path, value)
            return
        sound = None
        if starting:
            sound = self.preparation.cached(path, self.rendition(path))
            if sound is None:
                self._waiting = self._wait_for_sound(action, path, value)
                return
        # A row's pause/stop/out button must never operate a different live cue.
        elif self.transport.path != path:
            raise AppError(tr("현재 재생 중인 음원이 아닙니다: {name}", name=path.name))
        if starting and self.video is not None and self.on_video_action:
            self.on_video_action("stop", self.video, None)
            self.video = None
        self._select(path)
        self._operate(self.transport, action, path, value, sound)

    def _operate(self, transport: AudioTransport, action: str, path: Path, value: float | None, sound: Path | None) -> None:
        config = self.settings(path)
        if action == "play":
            # Paused streams resume at the operator's volume; new and restarted
            # cues receive their normal-play default.
            resuming = transport.path == path and transport.state == "paused"
            transport.play(path, None if resuming else config.default_volume, config.loop, sound=sound)
        elif action == "pause":
            transport.pause()
        elif action == "stop":
            transport.stop()
        elif action == "fade_in":
            transport.play(path, config.fade_in_from, config.loop, sound=sound)
            transport.fade(config.fade_in_from, config.fade_in_to, config.fade_in_seconds)
        elif action == "fade_out":
            transport.fade(config.fade_out_from, config.fade_out_to, config.fade_out_seconds, stop_at_zero=True)
        elif action == "volume":
            transport.set_volume(value)
        elif action == "seek":
            transport.seek(value)

    # SFX ---------------------------------------------------------------------------------

    def _is_effect(self, path: Path) -> bool:
        """SFX get their own device; a cue already sounding keeps the one it has."""
        if path.suffix.lower() in VIDEO_EXTENSIONS:
            return False
        if path in self.effects:
            return True
        if self.transport.path == path and self.transport.state != "stopped":
            return False
        return self.category(path) == SFX

    def _perform_effect(self, action: str, path: Path, value: float | None) -> None:
        """Run an SFX over the main cue and the projector, without touching either."""
        transport = self.effects.get(path)
        waiting = self._waiting_effects.pop(path, None)
        if waiting is not None:
            self.on_note("")
        sound = None
        if action not in {"play", "fade_in"}:
            if transport is None:
                if waiting and action in {"stop", "pause"}:
                    self.on_note(tr("재생 대기 취소"))
                    return
                raise AppError(tr("현재 재생 중인 음원이 아닙니다: {name}", name=path.name))
        elif transport is None or transport.state != "paused":
            sound = self.preparation.cached(path, self.rendition(path))
            if sound is None:
                self._waiting_effects[path] = self._wait_for_sound(action, path, value)
                return
        self._select(path)
        fresh = transport is None
        if fresh:
            transport = self._new_transport()
        elif action == "play" and transport.state == "playing":
            transport.stop()  # Pressing an effect again strikes it again.
        try:
            self._operate(transport, action, path, value, sound)
        except (AppError, OSError):
            if fresh or transport.path is None:  # It never started.
                self.effects.pop(path, None)
                transport.close()
            raise
        if transport.state == "stopped":
            self._drop_effect(path)
        else:
            self.effects[path] = transport
        self.on_change()

    def _drop_effect(self, path: Path) -> None:
        """Release an ended effect's device, and with it the file."""
        transport = self.effects.pop(path, None)
        if transport is not None:
            transport.close()

    def stop_effects(self) -> None:
        self._waiting_effects.clear()
        for path in list(self.effects):
            self._drop_effect(path)
        self.on_change()

    def set_effects_volume(self, value: float) -> None:
        for path, transport in list(self.effects.items()):
            try:
                transport.set_volume(value)
            except AppError as exc:
                self._drop_effect(path)
                self.on_error(exc)

    # Video ---------------------------------------------------------------------------------

    def _perform_video(self, action: str, path: Path, value: float | None) -> None:
        def start() -> None:
            if not self.on_video:
                raise AppError(tr("프로젝터 영상 재생기가 연결되지 않았습니다."))
            self.transport.stop()
            self.on_video(path)
            self.video = path

        active = self.video == path
        if action == "play" and not (active and self.on_video_action):
            start()
        elif not self.on_video_action:
            raise AppError(tr("이 영상 제어 기능을 사용할 수 없습니다."))
        else:
            if action == "fade_in" and not active:
                start()
            elif not active:
                raise AppError(tr("현재 재생 중인 영상이 아닙니다: {name}", name=path.name))
            if action == "play":
                self.transport.stop()
            self.on_video_action(action, path, value)
            if action == "stop":
                self.video = None
        self._select(path)
        self.on_change()

    # The main controls -----------------------------------------------------------------------

    def set_volume(self, value: float) -> None:
        if self.video is not None and self.on_video_action:
            self.on_video_action("volume", self.video, value)
        else:
            self.transport.set_volume(value)

    def seek(self, value: float) -> None:
        if self.video is not None and self.on_video_action:
            self.on_video_action("seek", self.video, value)
        else:
            self.transport.seek(min(value, self.transport.player.duration))

    # Time -------------------------------------------------------------------------------------

    def prepared(self, path: Path, rendition: Rendition, _sound: Path | None, error: str) -> None:
        """Start the cues that waited for this sound."""
        ready = [self._waiting_effects.pop(path)] if self._waits(self._waiting_effects.get(path), path, rendition) else []
        if self._waits(self._waiting, path, rendition):
            ready.append(self._waiting)
            self._waiting = None
        for waiting in ready:
            self.on_note("")
            try:
                if error:
                    raise AppError(error)
                self.perform(waiting.action, path, waiting.value)
            except (AppError, OSError) as exc:
                self.on_error(exc)

    @staticmethod
    def _waits(waiting: _Waiting | None, path: Path, rendition: Rendition) -> bool:
        return waiting is not None and waiting.path == path and waiting.rendition == rendition

    @property
    def live(self) -> bool:
        """Whether time passes for anything on display."""
        return self.video is not None or self.transport.state == "playing" or bool(self.effects)

    def poll(self) -> None:
        """Notice cues that ran out and devices that failed."""
        for path, transport in list(self.effects.items()):
            try:
                if transport.state == "stopped" or transport.ended:
                    self._drop_effect(path)
                    self.on_change()
            except (AppError, OSError) as exc:
                self._drop_effect(path)  # A failed device must not repeat its error.
                self.on_change()
                self.on_error(exc)
        try:
            if self.transport.ended:
                self.transport.finish()
        except (AppError, OSError) as exc:
            self.transport.close()
            self.on_change()
            self.on_error(exc)

    def video_ended(self) -> None:
        self.video = None
        self.on_change()

    def stop_all(self) -> None:
        """Unconditional mode-leave/installer transport stop, including pending GO."""
        self._waiting = None
        self.on_note("")
        self.stop_effects()
        self.transport.stop()
        if self.video is not None and self.on_video_action:
            self.on_video_action("stop", self.video, None)
        self.video = None
        self.on_change()

    def release_files(self) -> None:
        """Let go of every source so that the editor can replace files."""
        self.stop_effects()
        self.transport.close()
        self.preparation.discard_pending()
        self.on_change()

    def close(self) -> None:
        self._waiting = None
        self.on_change = lambda: None
        self.stop_effects()
        self.transport.close()
        self.preparation.close()
