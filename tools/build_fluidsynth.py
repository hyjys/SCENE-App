"""Compile FluidSynth for macOS or Linux from the sources pinned for SCENE App.

Upstream publishes command-line programs for Windows only. This makes one small
program with static Ogg, Vorbis, FLAC, Opus and libsndfile, which it needs to read
the compressed FluidR3 soundfont. SCENE only renders to a file, so no sound driver
is built in. Needs a C++ compiler; CMake and Ninja come from PyPI.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tarfile

from fetch_vendor import VENDOR, download, fetch
from release import BUILD, MACOS, WINDOWS


WORK = BUILD / "fluidsynth"
PREFIX = WORK / "prefix"


def unpack(name: str) -> Path:
    entry = next(item for item in json.loads((VENDOR / "midi-sources.json").read_text(encoding="utf-8")) if item["name"] == name)
    path = download(entry["url"], BUILD / "sources" / "midi" / entry["filename"], entry["bytes"], entry["sha256"])
    target = WORK / "src" / name.replace(" ", "-")
    target.mkdir(parents=True)
    with tarfile.open(path) as archive:
        archive.extractall(target, filter="data")
    (folder,) = [item for item in target.iterdir() if item.is_dir()]
    return folder


def cmake(source: Path, *options: str) -> None:
    build = WORK / "obj" / source.parent.name
    flags = ["-DCMAKE_BUILD_TYPE=Release", "-DBUILD_SHARED_LIBS=OFF", "-DCMAKE_POSITION_INDEPENDENT_CODE=ON",
             f"-DCMAKE_INSTALL_PREFIX={PREFIX}", f"-DCMAKE_PREFIX_PATH={PREFIX}", "-DCMAKE_INSTALL_LIBDIR=lib", "-DBUILD_TESTING=OFF",
             "-DCMAKE_POLICY_VERSION_MINIMUM=3.5"]
    if MACOS:
        flags.append("-DCMAKE_OSX_DEPLOYMENT_TARGET=14.0")
    environment = {**os.environ, "PKG_CONFIG_PATH": str(PREFIX / "lib" / "pkgconfig")}
    for command in (["cmake", "-G", "Ninja", "-S", source, "-B", build, *flags, *options], ["cmake", "--build", build], ["cmake", "--install", build]):
        subprocess.run([str(part) for part in command], check=True, env=environment)


def main() -> None:
    if WINDOWS:
        raise SystemExit("Windows uses upstream's program; run tools/fetch_vendor.py.")
    program = VENDOR / "fluidsynth" / "fluidsynth"
    if not program.is_file():
        shutil.rmtree(WORK, ignore_errors=True)
        cmake(unpack("libogg"))
        cmake(unpack("libvorbis"))
        cmake(unpack("libFLAC"), "-DBUILD_PROGRAMS=OFF", "-DBUILD_EXAMPLES=OFF", "-DBUILD_DOCS=OFF", "-DINSTALL_MANPAGES=OFF", "-DBUILD_CXXLIBS=OFF")
        cmake(unpack("Opus"))
        cmake(unpack("libsndfile"), "-DBUILD_PROGRAMS=OFF", "-DBUILD_EXAMPLES=OFF", "-DENABLE_MPEG=OFF", "-DENABLE_CPACK=OFF")
        source = unpack("FluidSynth")
        # Release archives leave out the header-only submodules.
        for name, folder in (("GCE-Math", "gcem"), ("Signalsmith Basics", "signalsmith-audio-basics")):
            shutil.copytree(unpack(name), source / folder, dirs_exist_ok=True)
        drivers = ("alsa", "dbus", "jack", "ladspa", "midishare", "network", "oss", "pipewire", "portaudio", "pulseaudio",
                   "readline", "sdl3", "systemd", "coreaudio", "coremidi", "framework", "openmp")
        # A static libsndfile does not name what it needs itself, and the linker wants that last.
        codecs = " ".join(str(PREFIX / "lib" / f"lib{name}.a") for name in ("vorbisenc", "vorbis", "FLAC", "opus", "ogg")) + " -lm"
        # Its check for Vorbis cannot link a static libsndfile either. The tests render with the SF3 soundfont.
        cmake(source, "-DSNDFILE_SUPPORTS_VORBIS=1", "-Denable-libsndfile=ON", "-Dosal=cpp11", f"-DCMAKE_C_STANDARD_LIBRARIES={codecs}", f"-DCMAKE_CXX_STANDARD_LIBRARIES={codecs}", *(f"-Denable-{name}=OFF" for name in drivers))
        program.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(PREFIX / "bin" / "fluidsynth", program)
    text = subprocess.run([str(program), "--version"], capture_output=True, text=True, check=True).stdout
    if "2.6.2" not in text or not re.search(r"SF3 files:\s+yes", text) or not re.search(r"Audio to file rendering:\s+yes", text):
        raise RuntimeError(f"Unexpected FluidSynth program:\n{text}")
    fetch("fluidsynth")  # Adds and checks the soundfont.


if __name__ == "__main__":
    main()
