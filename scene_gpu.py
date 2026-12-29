"""Finds the GPU's own H.264 encoder and proves that it works before it is used.

The maker of the GPU only says what to try. Drivers, runtimes and old models
differ too much to trust that alone, so each candidate encodes a few frames.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
import subprocess

import backend
from scene_platform import MACOS, WINDOWS


AUTO, SOFTWARE = "auto", "libx264"
NVIDIA, AMD, INTEL = 0x10DE, 0x1002, 0x8086
_MAKERS = {NVIDIA: "NVIDIA", AMD: "AMD", INTEL: "Intel"}
_SLOW = {"slow", "slower", "veryslow"}
_DISPLAY_ADAPTERS = r"SYSTEM\CurrentControlSet\Control\Class\{4d36e968-e325-11ce-bfc1-08002be10318}"


@dataclass(frozen=True)
class Gpu:
    maker: int
    name: str
    node: str = ""  # Linux render device.


@dataclass(frozen=True)
class Choice:
    encoder: str
    gpu: str = ""
    node: str = ""


def _windows_gpus() -> list[Gpu]:
    import re
    import winreg

    found = []
    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, _DISPLAY_ADAPTERS) as adapters:
        for index in range(winreg.QueryInfoKey(adapters)[0]):
            name = winreg.EnumKey(adapters, index)
            if not name.isdigit():
                continue
            try:
                with winreg.OpenKey(adapters, name) as key:
                    device = str(winreg.QueryValueEx(key, "MatchingDeviceId")[0])
                    title = str(winreg.QueryValueEx(key, "DriverDesc")[0])
            except OSError:
                continue
            if match := re.search(r"ven_([0-9a-f]{4})", device, re.IGNORECASE):
                found.append(Gpu(int(match[1], 16), title))
    return found


def _linux_gpus(drm: Path = Path("/sys/class/drm")) -> list[Gpu]:
    found = []
    for node in sorted(drm.glob("renderD*")):
        try:
            maker = int((node / "device" / "vendor").read_text(encoding="ascii"), 16)
        except (OSError, ValueError):
            continue
        found.append(Gpu(maker, _MAKERS.get(maker, "GPU"), f"/dev/dri/{node.name}"))
    if Path("/proc/driver/nvidia/version").exists() and all(gpu.maker != NVIDIA for gpu in found):
        found.append(Gpu(NVIDIA, "NVIDIA"))  # The driver works without a render device too.
    return found


def gpus() -> list[Gpu]:
    """The GPUs of the three makers: separate cards of NVIDIA and AMD before Intel, which is usually built in."""
    try:
        found = _windows_gpus() if WINDOWS else [] if MACOS else _linux_gpus()
    except OSError:
        found = []
    order = list(_MAKERS)
    return sorted(dict.fromkeys(gpu for gpu in found if gpu.maker in _MAKERS), key=lambda gpu: order.index(gpu.maker))


def candidates() -> list[Choice]:
    if MACOS:
        return [Choice("h264_videotoolbox", "Apple")]
    by_maker = ({NVIDIA: ("h264_nvenc",), AMD: ("h264_amf",), INTEL: ("h264_qsv",)} if WINDOWS else
                {NVIDIA: ("h264_nvenc",), AMD: ("h264_vaapi", "h264_amf"), INTEL: ("h264_qsv", "h264_vaapi")})
    return list(dict.fromkeys(Choice(encoder, gpu.name, gpu.node) for gpu in gpus() for encoder in by_maker[gpu.maker]))


def encoder_arguments(encoder: str, preset: str, node: str = "") -> tuple[list[str], list[str]]:
    """FFmpeg's options before the first input, and those that choose picture and encoder."""
    slow, before, pixels = preset in _SLOW, [], "yuv420p"
    picture = "pad=ceil(iw/2)*2:ceil(ih/2)*2"
    if encoder == SOFTWARE:
        quality = ["-preset", preset, "-crf", "20"]
    elif encoder == "h264_nvenc":
        # p7 is NVENC's highest quality preset; names from x264 do not apply.
        quality = ["-preset", "p7" if slow else "p4", "-cq", "20", "-b:v", "0"]
    elif encoder == "h264_amf":
        # Constant QP works on every AMF generation; VBAQ cannot be combined with it.
        quality = ["-quality", "quality" if slow else "balanced", "-rc", "cqp", "-qp_i", "20", "-qp_p", "20", "-qp_b", "20", "-vbaq", "0"]
    elif encoder == "h264_vaapi":
        before = ["-vaapi_device", node or next(iter(sorted(map(str, Path("/dev/dri").glob("renderD*")))), "/dev/dri/renderD128")]
        picture += ",format=nv12,hwupload"  # The frames go to the GPU, which then has its own pixel format.
        pixels = ""
        quality = ["-rc_mode", "CQP", "-qp", "20"]
    elif encoder == "h264_videotoolbox":
        quality = ["-q:v", "70" if slow else "60"]
    else:
        pixels = "nv12"
        quality = ["-preset", "veryslow" if preset in {"slower", "veryslow"} else "medium", "-global_quality", "20"]
    return before, ["-c:v", encoder, *quality, "-vf", picture, *(["-pix_fmt", pixels] if pixels else [])]


def works(choice: Choice) -> bool:
    before, options = encoder_arguments(choice.encoder, "veryslow", choice.node)
    try:
        command = [str(backend._executable("ffmpeg")), "-hide_banner", "-loglevel", "error", "-nostdin", *before,
                   "-f", "lavfi", "-i", "testsrc2=size=1280x720:rate=30", "-frames:v", "10", *options, "-f", "null", "-"]
        return subprocess.run(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                              creationflags=backend._creation_flags(), timeout=20, check=False).returncode == 0
    except (OSError, subprocess.SubprocessError, backend.AppError):
        return False


@lru_cache(maxsize=1)
def best_encoder() -> Choice:
    """The first GPU encoder that works, or libx264. May take a second or two: call it from a worker."""
    return next((choice for choice in candidates() if works(choice)), Choice(SOFTWARE))
