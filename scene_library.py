"""A show's sound folder: cue order, BGM/SFX tags, per-file settings, safe replacement.

Everything here is plain file work without an interface, so the stage list, the editor and
their workers share one definition of a cue. Per-file values live in each
directory's ``.scene-audio.json`` and are keyed by filename.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from datetime import datetime
from decimal import Decimal
import json
import math
from pathlib import Path
import re
import shutil
import time
import uuid

from backend import AppError
from i18n import tr
from scene_settings import atomic_write_json


AUDIO_EXTENSIONS = frozenset({".mp3", ".wav", ".m4a", ".aac", ".wma", ".flac", ".ogg", ".opus", ".aif", ".aiff"})
VIDEO_EXTENSIONS = frozenset({".mp4", ".m4v", ".avi", ".mov", ".mkv", ".wmv", ".webm"})
MEDIA_EXTENSIONS = AUDIO_EXTENSIONS | VIDEO_EXTENSIONS
CUE_SETTINGS_FILE = ".scene-audio.json"
CUE_ORDER_FILE = ".scene-order.json"  # In the show folder the operator opened.
# Replaced recordings are kept here. The folder is never listed as cues.
BACKUP_FOLDER = ".scene-originals"

BGM, SFX = "bgm", "sfx"
CATEGORIES = (BGM, SFX)
_SFX_FOLDERS = frozenset({"sfx", "se", "effect", "effects", "sound effects", "효과음", "효과음향"})
_BGM_FOLDERS = frozenset({"bgm", "music", "배경음", "배경음악", "음악"})


def cue_number(path: Path | str, category: str = BGM) -> Decimal | None:
    match = re.match(rf"^{category}\s*([0-9]+(?:\.[0-9]+)?)(?:_|\s|$)", Path(path).stem, re.IGNORECASE)
    return Decimal(match.group(1)) if match else None


def cue_sort_key(path: Path | str) -> tuple:
    """BGM numbers, then SFX numbers, then every other name in natural order."""
    path = Path(path)
    rank, number = len(CATEGORIES), Decimal(0)
    for index, category in enumerate(CATEGORIES):
        found = cue_number(path, category)
        if found is not None:
            rank, number = index, found
            break
    # Type-tag every natural component so arbitrary filenames remain comparable.
    natural = tuple((0, int(part)) if part.isdecimal() else (1, part.casefold())
                    for part in re.split(r"([0-9]+)", path.name))
    return (rank, number, natural)


def list_media(folder: Path) -> list[Path]:
    """List each directory's cues before its alphabetically ordered subfolders.

    Linked directories are not followed: a junction back to a show's parent must
    not duplicate its cues or recurse forever.
    """
    def visit(directory: Path) -> list[Path]:
        try:
            entries = list(directory.iterdir())
            tracks = sorted((p for p in entries if p.suffix.lower() in MEDIA_EXTENSIONS and p.is_file()),
                            key=lambda p: (cue_sort_key(p), p.name))
            children = sorted((p for p in entries if p.name != BACKUP_FOLDER and p.is_dir()
                               and not p.is_symlink() and not p.is_junction()),
                              key=lambda p: (p.name.casefold(), p.name))
        except OSError as exc:
            raise AppError(tr("음원 폴더를 읽을 수 없습니다.\n{path}\n{error}", path=directory, error=exc)) from exc
        for child in children:
            tracks.extend(visit(child))
        return tracks

    return visit(Path(folder))


def bounded_number(value: object, name: str, minimum: float, maximum: float) -> float:
    """Accept a finite number inside a closed range, or explain what to type."""
    if isinstance(value, bool):
        raise AppError(tr("{name}: 숫자를 입력하세요.", name=name))
    try:
        result = float(value)
    except (TypeError, ValueError) as exc:
        raise AppError(tr("{name}: 숫자를 입력하세요.", name=name)) from exc
    if not math.isfinite(result) or not minimum <= result <= maximum:
        raise AppError(tr("{name}: {minimum}~{maximum} 범위로 입력하세요.", name=name,
                          minimum=f"{minimum:g}", maximum=f"{maximum:g}"))
    return result


@dataclass(frozen=True)
class TrackSettings:
    default_volume: float = 100
    amplification: float = 100
    fade_in_seconds: float = 3
    fade_in_from: float = 0
    fade_in_to: float = 100
    fade_out_seconds: float = 3
    fade_out_from: float = 100
    fade_out_to: float = 0
    skip_silence: bool = False
    loop: bool = False

    @classmethod
    def from_dict(cls, data: dict | None = None, defaults: TrackSettings | None = None) -> TrackSettings:
        values = asdict(defaults or cls())
        if isinstance(data, dict):
            for key in values:
                if key in data and isinstance(getattr(cls, key), bool):
                    if not isinstance(data[key], bool):
                        raise AppError(tr("켜기/끄기 설정을 확인하세요: {name}", name=key))
                    values[key] = data[key]
                elif key in data:
                    maximum = 600 if key.endswith("seconds") else (1000 if key == "amplification" else 100)
                    values[key] = bounded_number(data[key], key, 0, maximum)
        return cls(**values)


def guess_category(path: Path | str) -> str | None:
    """Tag an untagged file from its name, then its folder.

    Files prepared before v1.0 are always named ``bgm…``, so an effects folder
    takes precedence over that prefix; an explicit ``sfx…`` name wins over both.
    """
    path = Path(path)
    prefix = re.match(r"^(bgm|sfx|se)(?=[\s_.\-0-9]|$)", path.stem, re.IGNORECASE)
    named = prefix[1].lower() if prefix else ""
    if named in {"sfx", "se"}:
        return SFX
    folder = path.parent.name.strip().casefold()
    if folder in _SFX_FOLDERS:
        return SFX
    if named or folder in _BGM_FOLDERS:
        return BGM
    return None


def category_of(path: Path | str, entry: dict | None) -> str | None:
    """The operator's tag, or the automatic one when nothing was chosen."""
    chosen = entry.get("category") if isinstance(entry, dict) else None
    return chosen if chosen in CATEGORIES else guess_category(path)


def read_directory_settings(directory: Path, defaults: TrackSettings | None = None) -> dict[str, dict]:
    settings_file = Path(directory) / CUE_SETTINGS_FILE
    try:
        raw = json.loads(settings_file.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            raise ValueError(tr("설정은 JSON 객체여야 합니다."))
        for name, data in raw.items():
            if not isinstance(data, dict):
                raise ValueError(tr("{name}: 음원 설정을 읽을 수 없습니다.", name=name))
            TrackSettings.from_dict(data, defaults)
        return raw
    except FileNotFoundError:
        return {}
    except (OSError, ValueError, AppError) as exc:
        raise AppError(tr("음원별 설정 파일을 확인하세요.\n{path}\n{error}", path=settings_file, error=exc)) from exc


def write_track_entry(path: Path, entry: dict | None, *, renamed_from: str | None = None) -> None:
    """Replace one file's entry; other cues in the directory keep their values on disk."""
    path = Path(path)
    current = read_directory_settings(path.parent)
    updated = dict(current)
    if renamed_from is not None:
        updated.pop(renamed_from, None)
    if entry:
        updated[path.name] = entry
    else:
        updated.pop(path.name, None)
    if updated != current:
        atomic_write_json(path.parent / CUE_SETTINGS_FILE, updated)


def set_category(path: Path, category: str | None) -> dict | None:
    """Store an explicit tag, or remove it to return to automatic tagging."""
    entry = dict(read_directory_settings(Path(path).parent).get(Path(path).name, {}))
    entry.pop("category", None)
    if category in CATEGORIES:
        entry["category"] = category
    write_track_entry(path, entry)
    return entry or None


def read_cue_order(folder: Path) -> list[str] | None:
    """The show's own running order as relative paths, or None if none was made."""
    path = Path(folder) / CUE_ORDER_FILE
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        cues = data.get("cues") if isinstance(data, dict) and data.get("version") == 1 else None
        if not isinstance(cues, list) or any(not isinstance(cue, str) or not cue for cue in cues):
            raise ValueError(tr("지원하지 않는 목록 형식입니다."))
        return cues
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as exc:
        raise AppError(tr("대본순 목록을 읽을 수 없어 번호순으로 표시합니다.\n{path}\n{error}", path=path, error=exc)) from exc


def write_cue_order(folder: Path, cues: list[str], *, keep_previous: bool = False) -> None:
    """Save the running order; an unreadable earlier file is set aside, not lost."""
    path = Path(folder) / CUE_ORDER_FILE
    if keep_previous and path.exists():
        path.rename(path.with_name(f"{path.name}.backup-{uuid.uuid4().hex[:8]}"))
    atomic_write_json(path, {"version": 1, "cues": cues})


def match_cue_order(cues: list[str], folder: Path, tracks: list[Path]) -> list[Path | None]:
    """Find each entry's file. Cutting or matching loudness turns a WAV into an MP3
    of the same name (and back), so an unambiguous change of audio type still matches."""
    exact: dict[str, Path] = {}
    renamed: dict[str, list[Path]] = {}
    for path in tracks:
        relative = path.relative_to(folder)
        exact[relative.as_posix().casefold()] = path
        if path.suffix.lower() in AUDIO_EXTENSIONS:
            renamed.setdefault(relative.with_suffix("").as_posix().casefold(), []).append(path)

    def find(cue: str) -> Path | None:
        found = exact.get(cue.casefold())
        if found is None and Path(cue).suffix.lower() in AUDIO_EXTENSIONS:
            candidates = renamed.get(Path(cue).with_suffix("").as_posix().casefold(), [])
            found = candidates[0] if len(candidates) == 1 else None
        return found

    return [find(cue) for cue in cues]


@dataclass(frozen=True)
class Replacement:
    """A finished in-place conversion, with what is needed to take it back."""
    original: Path
    backup: Path
    output: Path
    entry: dict | None
    signature: tuple[int, int]  # Of the converted file, to notice later changes.


def _move(source: Path, target: Path) -> None:
    """Rename without overwriting; tolerate a scanner or decoder letting go late."""
    for attempt in range(8):
        try:
            if target.exists():
                raise FileExistsError(target)
            source.rename(target)
            return
        except PermissionError as exc:
            if attempt == 7:
                raise AppError(tr("다른 프로그램이 파일을 사용 중이라 바꿀 수 없습니다.\n{path}", path=source)) from exc
            time.sleep(.1)


@contextmanager
def work_folder(directory: Path) -> Iterator[Path]:
    """A temporary folder on the cue's own volume, so publishing is only a rename."""
    work = Path(directory) / BACKUP_FOLDER / f".work-{uuid.uuid4().hex}"
    work.mkdir(parents=True)
    try:
        yield work
    finally:
        shutil.rmtree(work, ignore_errors=True)
        try:
            work.parent.rmdir()  # Leave no empty backup folder after a cancellation.
        except OSError:
            pass


def converted_path(original: Path) -> Path:
    """Converted cues are MP3; an existing ``.MP3`` keeps its spelling."""
    original = Path(original)
    return original if original.suffix.lower() == ".mp3" else original.with_suffix(".mp3")


def file_signature(path: Path) -> tuple[int, int]:
    stat = path.stat()
    return stat.st_mtime_ns, stat.st_size


def replace_media(original: Path, converted: Path, *, reset_amplification: bool = False) -> Replacement:
    """Publish a converted cue under its old name after setting the original aside.

    Any failure puts the original back, so a cue never disappears from a show.
    """
    original = Path(original)
    output = converted_path(original)
    if output != original and output.exists():
        raise AppError(tr("같은 이름의 MP3가 이미 있어 바꿀 수 없습니다.\n{path}", path=output))
    entry = read_directory_settings(original.parent).get(original.name)
    updated = dict(entry or {})
    if reset_amplification:
        updated.pop("amplification", None)
    folder = original.parent / BACKUP_FOLDER
    folder.mkdir(exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    backup, index = folder / f"{original.stem}.{stamp}{original.suffix}", 1
    while backup.exists():
        index += 1
        backup = folder / f"{original.stem}.{stamp} ({index}){original.suffix}"
    _move(original, backup)
    try:
        _move(Path(converted), output)
        try:
            write_track_entry(output, updated, renamed_from=original.name)
        except BaseException:
            _move(output, Path(converted))
            raise
    except BaseException:
        _move(backup, original)
        raise
    return Replacement(original, backup, output, entry, file_signature(output))


def restore_media(replacement: Replacement) -> None:
    """Undo one replacement, unless the converted file has been changed since."""
    output, original = replacement.output, replacement.original
    if not replacement.backup.is_file():
        raise AppError(tr("보관한 원본을 찾을 수 없습니다.\n{path}", path=replacement.backup))
    if output.exists():
        if file_signature(output) != replacement.signature:
            raise AppError(tr("변환한 뒤 다시 바뀐 파일이라 되돌리지 않았습니다.\n{path}", path=output))
        discarded = replacement.backup.with_name(replacement.backup.name + ".discard")
        _move(output, discarded)
        try:
            _move(replacement.backup, original)
        except BaseException:
            _move(discarded, output)
            raise
        discarded.unlink(missing_ok=True)
    else:
        _move(replacement.backup, original)
    write_track_entry(original, replacement.entry, renamed_from=output.name)
