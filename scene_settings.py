"""Validated, per-user SCENE settings; installs never need write access."""
from __future__ import annotations

import json
import math
from pathlib import Path
import tempfile

from i18n import tr
from scene_platform import MACOS, WINDOWS, user_folder

DEFAULTS = {
    "audio_source": "local", "script_source": "local",
    "audio_url": "", "script_url": "", "audio_folder": "",
    "default_volume": 100, "fade_in_seconds": 3.0,
    "fade_in_from": 0, "fade_in_to": 100,
    "fade_out_seconds": 3.0, "fade_out_from": 100, "fade_out_to": 0,
    "video_encoder": "auto", "video_preset": "veryslow",
    "check_updates": True, "skip_silence": False,
}
# Field names used by the settings window and by its validation messages.
LABELS = {
    "audio_source": "음향 소스", "audio_url": "음향 웹 / Google Drive 주소",
    "script_source": "대본 소스", "script_url": "대본 웹 / Google Docs 주소",
    "audio_folder": "기본 음향 폴더", "default_volume": "일반 재생 기본 볼륨 (%)",
    "fade_in_seconds": "페이드인 시간 (초)", "fade_in_from": "페이드인 시작 (%)",
    "fade_in_to": "페이드인 끝 (%)", "fade_out_seconds": "페이드아웃 시간 (초)",
    "fade_out_from": "페이드아웃 시작 (%)", "fade_out_to": "페이드아웃 끝 (%)",
    "video_encoder": "영상 인코더", "video_preset": "영상 속도 프리셋",
}
ENCODERS = ("auto", "libx264", "h264_amf", "h264_nvenc", "h264_qsv", "h264_vaapi", "h264_videotoolbox")
# What this system's FFmpeg can use, for the settings window.
OFFERED_ENCODERS = ("auto", "libx264", "h264_videotoolbox") if MACOS else ENCODERS[:5] if WINDOWS else ENCODERS[:6]
FORMAT = 2  # Files without it come from versions before 2.0.
PRESETS = ("ultrafast", "superfast", "veryfast", "faster", "fast", "medium", "slow", "slower", "veryslow")


def settings_path() -> Path:
    return user_folder("config") / "SCENE App" / "settings.json"


def validate_settings(values: dict) -> dict:
    result = dict(DEFAULTS)
    for key, default in DEFAULTS.items():
        value = values.get(key, default)
        if key in {"audio_source", "script_source"}:
            if value not in {"local", "web"}:
                raise ValueError(tr("소스 모드는 local 또는 web이어야 합니다."))
        elif key == "video_encoder":
            if value not in ENCODERS:
                raise ValueError(tr("지원하지 않는 영상 인코더입니다."))
        elif key == "video_preset":
            if value not in PRESETS:
                raise ValueError(tr("지원하지 않는 영상 프리셋입니다."))
        elif isinstance(default, bool):
            if not isinstance(value, bool):
                raise ValueError(tr("켜기/끄기 설정을 확인하세요: {name}", name=key))
        elif isinstance(default, (int, float)):
            try:
                value = float(value)
            except (TypeError, ValueError) as exc:
                raise ValueError(tr("{name}: 숫자를 입력하세요.", name=tr(LABELS[key]))) from exc
            limit = 600 if key.endswith("seconds") else 100
            if not math.isfinite(value) or not 0 <= value <= limit:
                raise ValueError(tr("{name}: {minimum}~{maximum} 범위로 입력하세요.", name=tr(LABELS[key]), minimum=0, maximum=limit))
        elif not isinstance(value, str):
            raise ValueError(tr("{name}: 문자열을 입력하세요.", name=tr(LABELS[key])))
        result[key] = value
    return result


def atomic_write_json(destination: Path, payload: object) -> None:
    """Publish complete JSON or leave the previous file untouched."""
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=destination.parent,
                                         prefix=".scene-", suffix=".tmp", delete=False) as stream:
            temporary = Path(stream.name)
            json.dump(payload, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
        temporary.replace(destination)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def load_settings(path: Path | None = None) -> dict:
    try:
        data = json.loads((path or settings_path()).read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return dict(DEFAULTS)
        if data.get("format", 1) < 2 and (data.get("video_encoder"), data.get("video_preset")) == ("libx264", "veryslow"):
            data["video_encoder"] = "auto"  # The former default, which every saved file contains, chosen or not.
        return validate_settings(data)
    except (OSError, ValueError, TypeError):
        return dict(DEFAULTS)


def save_settings(values: dict, path: Path | None = None) -> dict:
    validated = validate_settings(values)
    destination = path or settings_path()
    destination.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_json(destination, validated | {"format": FORMAT})
    return validated
