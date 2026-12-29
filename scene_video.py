"""BGM-numbered projector downloads with explicit H.264/MP3 encoding."""
from __future__ import annotations

from pathlib import Path
import tempfile

import backend
from i18n import tr
from scene_backend import scene_output_name, is_midi_source, _select_audio, _positive_number
from scene_gpu import AUTO, SOFTWARE, Choice, best_encoder, encoder_arguments
from scene_settings import validate_settings


def _options(settings: dict) -> dict:
    try:
        return validate_settings(settings)
    except (ValueError, TypeError, AttributeError) as exc:
        raise backend.AppError(tr("영상 설정을 확인하세요.\n{error}", error=exc)) from exc


def video_command(source: Path, audio: Path | None, output: Path, settings: dict, node: str = "") -> list[str]:
    options = _options(settings)
    encoder = options["video_encoder"]
    if encoder == AUTO:
        encoder, node = (choice := best_encoder()).encoder, choice.node
    before, picture = encoder_arguments(encoder, options["video_preset"], node)
    cmd = [str(backend._executable("ffmpeg")), "-hide_banner", "-loglevel", "warning",
           "-nostdin", "-n", "-nostats", "-progress", "pipe:1", *before, "-i", str(source)]
    if audio:
        cmd += ["-i", str(audio)]
    return cmd + ["-map", "0:v:0", "-map", "1:a:0" if audio else "0:a:0?", *picture,
                  "-c:a", "libmp3lame", "-q:a", "2", "-movflags", "+faststart", str(output)]


def _encode(source: Path, audio: Path | None, output: Path, settings: dict, runner: backend.ProcessRunner, work: Path) -> None:
    """Convert with the chosen encoder, or with the GPU and, if that fails, the processor."""
    def convert(choice: Choice) -> None:
        runner.emit("log", tr("FFmpeg: {encoder} / {preset} + libmp3lame VBR 2 · 원본 파일 보존",
                              encoder=choice.encoder, preset=settings["video_preset"]))
        runner.run(video_command(source, audio, output, settings | {"video_encoder": choice.encoder}, choice.node), cwd=work)

    if settings["video_encoder"] != AUTO:
        return convert(Choice(settings["video_encoder"]))
    choice = best_encoder()
    runner.check_cancelled()
    if choice.encoder == SOFTWARE:
        runner.emit("log", tr("사용할 수 있는 GPU 인코더가 없어 libx264로 변환합니다."))
        return convert(choice)
    runner.emit("log", tr("GPU 인코딩: {gpu}", gpu=choice.gpu))
    try:
        convert(choice)
    except backend.Cancelled:
        raise
    except backend.AppError as exc:  # For example a picture larger than the GPU accepts.
        runner.check_cancelled()
        output.unlink(missing_ok=True)
        runner.emit("log", tr("GPU 인코딩에 실패해 libx264로 다시 변환합니다.\n{error}", error=exc))
        convert(Choice(SOFTWARE))


def _produce(number, title, runner, settings, get_sources, category) -> Path:
    name = Path(scene_output_name(number, title, category)).with_suffix(".mp4").name
    runner.check_cancelled()
    settings = _options(settings)
    backend._executable("ffmpeg")
    folder = backend.downloads_dir()
    work = None
    try:
        folder.mkdir(parents=True, exist_ok=True)
        work = Path(tempfile.mkdtemp(prefix=".gui-yt-dlp-", dir=folder))
        source, audio = get_sources(work)
        output = work / "converted.mp4"
        runner.emit("status", tr("프로젝터용 H.264 / MP3 영상 변환 중…"))
        runner.emit("progress", None)
        _encode(source, audio, output, settings, runner, work)
        if not output.is_file() or not output.stat().st_size:
            raise backend.AppError(tr("FFmpeg가 영상 파일을 만들지 못했습니다."))
        runner.check_cancelled()
        final = backend._publish_unique(output, folder, name, runner)
        try:
            backend._cleanup_work_dir(work, folder)
        except (OSError, backend.AppError):
            runner.emit("log", tr("임시 파일 정리가 필요합니다: {directory}", directory=work))
        runner.emit("progress", 100)
        runner.emit("status", tr("프로젝터 영상 변환 완료"))
        runner.emit("log", tr("저장 완료: {path}", path=final))
        return final
    except (OSError, ValueError) as exc:
        detail = tr("영상 저장 실패: {error}", error=exc)
        if work and work.exists():
            detail += tr("\n미완성 파일 보관 위치: {directory}", directory=work)
        raise backend.AppError(detail) from exc
    except backend.AppError as exc:
        detail = str(exc)
        if work and work.exists():
            try:
                has_files = any(path.is_file() for path in work.rglob("*"))
            except OSError:
                has_files = True
            if has_files:
                detail += tr("\n미완성 파일 보관 위치: {directory}", directory=work)
            else:
                try:
                    backend._cleanup_work_dir(work, folder)
                except (OSError, backend.AppError):
                    detail += tr("\n임시 폴더 정리가 필요합니다: {directory}", directory=work)
        if settings["video_encoder"] not in {AUTO, SOFTWARE}:
            detail += tr("\nGPU 인코더를 사용할 수 없다면 앱 설정에서 auto를 선택하세요.")
        raise type(exc)(detail) from exc
    finally:
        runner.progress_duration = None


def download_scene_video(url: str, number: str, title: str, runner: backend.ProcessRunner, settings: dict, *,
                         category: str = "bgm") -> Path:
    scene_output_name(number, title, category)
    runner.check_cancelled()
    settings = _options(settings)
    backend._validate_url(url)
    backend._executable("ffmpeg")
    info = backend.fetch_formats(url, runner)
    runner.check_cancelled()
    available = [fmt for fmt in info.video_formats
                 if fmt.kind == "video" and fmt.format_id
                 and fmt.raw.get("vcodec") not in (None, "none")
                 and not fmt.raw.get("has_drm")
                 and fmt.ext.lower() not in {"mhtml", "jpg", "jpeg", "png", "webp"}
                 and fmt.raw.get("protocol") != "mhtml"]
    if not available:
        raise backend.AppError(tr("다운로드 가능한 영상 형식이 없습니다."))
    video = max(available, key=lambda fmt: (_positive_number(fmt.raw.get("height")),
                                          _positive_number(fmt.raw.get("fps")),
                                          _positive_number(fmt.raw.get("tbr"))))
    # Some sites provide only a muxed video, or include unusable/DRM audio-only
    # entries. In those cases keep the selected video's own audio, if present.
    audio_candidates = [fmt for fmt in info.audio_formats
                        if fmt.kind == "audio" and fmt.raw.get("vcodec") in (None, "none")
                        and fmt.raw.get("acodec") not in (None, "none")
                        and not fmt.raw.get("has_drm")]
    audio_info = backend.MediaInfo(info.url, info.title, info.duration, audio_candidates, info.video_formats)
    audio = _select_audio(audio_info, runner) if audio_candidates else None
    runner.emit("log", tr("자동 선택: 영상 ID {format_id} · {resolution}", format_id=video.format_id, resolution=video.resolution))
    runner.progress_duration = info.duration
    def sources(work):
        return (backend._download_format(info, video, work, runner),
                backend._download_format(info, audio, work, runner) if audio else None)
    return _produce(number, title, runner, settings, sources, category)


def convert_scene_video(source: Path, number: str, title: str, runner: backend.ProcessRunner, settings: dict, *,
                        category: str = "bgm") -> Path:
    scene_output_name(number, title, category)
    runner.check_cancelled()
    if is_midi_source(source):
        raise backend.AppError(tr("MIDI 파일은 MP3로 변환해 주세요."))
    settings = _options(settings)
    try:
        source = Path(source).expanduser().resolve(strict=True)
        if not source.is_file() or not source.stat().st_size:
            raise backend.AppError(tr("변환할 영상 파일을 선택하세요."))
    except (OSError, RuntimeError) as exc:
        raise backend.AppError(tr("변환할 영상 파일을 읽을 수 없습니다.\n{path}\n{error}", path=source, error=exc)) from exc
    return _produce(number, title, runner, settings, lambda _work: (source, None), category)
