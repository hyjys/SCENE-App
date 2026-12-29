"""Build SCENE App with Nuitka and pack it for the system this runs on.

    uv run --group build tools/build.py [--installer]

Windows gets scene-app.zip and, with --installer, the Inno Setup installer;
macOS a disk image; Linux a tar archive and an AppImage. The result is in dist/.
"""

from __future__ import annotations

import argparse
import ast
from collections.abc import Iterator
from contextlib import contextmanager
import importlib.metadata
import importlib.util
import json
import os
from pathlib import Path, PurePosixPath
import py_compile
import shutil
import subprocess
import sys
import tarfile
import zipfile

from release import (APPIMAGE, ARCHIVE, BUILD, DIST, EXECUTABLE, LINUX, MACOS, RESOURCES, ROOT, SOURCE_URL, STAGE, VERSION, WINDOWS, app_sources,
                     digest, write_checksum)
from scene_platform import EXE, TARGET

import fetch_vendor


VENDOR = ROOT / "vendor"
PROGRAMS = ("ffmpeg", "deno", "fluidsynth")
# Two thousand site modules and a hundred thousand generated lines: Nuitka would analyse
# them for hours without making anything faster, so they stay ordinary Python bytecode.
BYTECODE_PACKAGES = ("yt_dlp", "pymupdf")
# What yt-dlp uses when it is there; Nuitka cannot see these imports either.
YT_DLP_USES = ("brotli", "certifi", "Cryptodome", "mutagen", "requests", "urllib3", "websockets", "yt_dlp_ejs")
UNWANTED = {"tkinter", "idlelib", "turtle", "test", "lib2to3", "ensurepip", "venv"}
QT_PACKAGES = ("pyside6-essentials", "pyside6-addons", "shiboken6", *(("pyside6-webengine",) if LINUX else ()))
# Nuitka's runtime is part of the program, so its licence belongs to the notices.
NOTICE_PACKAGES = ("yt-dlp", "yt-dlp-ejs", "brotli", "certifi", "charset-normalizer",
                   "idna", "mutagen", "pycryptodomex", "requests", "urllib3", "websockets", "python-docx", "pymupdf", "lxml",
                   "typing-extensions", "nuitka")


def run(*command: object, **options) -> subprocess.CompletedProcess:
    print("+", *command, flush=True)
    return subprocess.run([str(part) for part in command], check=True, **options)


def _is_source(name: str) -> bool:
    """Leave out what is part of the interpreter, and other names of a module such as os.path."""
    spec = importlib.util.find_spec(name)
    return spec is not None and spec.name == name and str(spec.origin).endswith(".py")


def package_folder(name: str) -> Path:
    return Path(importlib.util.find_spec(name).origin).parent


def bytecode_needs() -> list[str]:
    """The standard modules that the bytecode packages import, which Nuitka does not see."""
    used = set()
    for package in BYTECODE_PACKAGES:
        for path in package_folder(package).rglob("*.py"):
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
                names = ([alias.name for alias in node.names] if isinstance(node, ast.Import) else
                         [node.module] if isinstance(node, ast.ImportFrom) and not node.level else [])
                used.update(name for name in names if name.partition(".")[0] in sys.stdlib_module_names - UNWANTED and _is_source(name))
    return sorted(used)


def place_bytecode() -> None:
    """Put the packages where backend.py adds them to the import path."""
    for package in BYTECODE_PACKAGES:
        folder = package_folder(package)
        for path in folder.rglob("*"):
            name = Path(package) / path.relative_to(folder)
            target = RESOURCES / "packages" / name
            if path.suffix == ".py":
                target.parent.mkdir(parents=True, exist_ok=True)
                # Unchecked: there is no source beside it to compare with.
                py_compile.compile(str(path), str(target.with_suffix(".pyc")), dfile=name.as_posix(), doraise=True,
                                   invalidation_mode=py_compile.PycInvalidationMode.UNCHECKED_HASH)
            elif path.suffix in {".pyd", ".dll", ".dylib"} or ".so" in path.suffixes:
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(path, target)


@contextmanager
def without_chromium_backend() -> Iterator[None]:
    """Hide Qt WebView's Chromium plugin. Its libraries are not installed on macOS, which stops Nuitka; Linux does without Qt WebView."""
    found = [path for path in package_folder("PySide6").rglob("*qtwebview_webengine*") if path.is_file()]
    hidden = {path: BUILD / "hidden" / path.name for path in found}
    try:
        for path, away in hidden.items():
            away.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(path, away)
        yield
    finally:
        for path, away in hidden.items():
            if away.exists():
                shutil.move(away, path)


def copy_app(source: Path, target: Path) -> None:
    if MACOS:  # Data files beside the program keep their signature in extended attributes, which Python does not copy.
        run("ditto", source, target)
    else:
        shutil.copytree(source, target, symlinks=True)


def compile_app() -> None:
    """Compile to a folder with the program and its libraries, which starts without unpacking."""
    output = BUILD / "nuitka"
    options = [
        "--mode=app" if MACOS else "--mode=standalone", "--assume-yes-for-downloads", "--enable-plugin=pyside6",
        *(f"--nofollow-import-to={name}" for name in (*BYTECODE_PACKAGES, "tkinter", *(() if LINUX else ("PySide6.QtWebEngineCore",)))),
        *(f"--include-module={name}" for name in bytecode_needs()), *(f"--include-package={name}" for name in YT_DLP_USES),
        "--include-package-data=yt_dlp_ejs",
        # Qt Multimedia only opens sound devices here; FFmpeg is SCENE's own program.
        *(() if LINUX else ("--noinclude-dlls=*webengine*",)), "--noinclude-dlls=*ffmpegmediaplugin*", "--noinclude-dlls=*windowsmediaplugin*",
        f"--output-dir={output}", "--output-filename=sceneapp" + EXE, f"--report={BUILD / 'nuitka-report.xml'}",
        f"--product-name=SCENE App", f"--product-version={VERSION}", f"--file-version={VERSION}",
        "--company-name=HY Project x SCENE", "--file-description=SCENE App",
        f"--copyright=AGPL-3.0-or-later, {SOURCE_URL}",
    ]
    if not LINUX:
        options.append("--include-qt-plugins=webview")
    if WINDOWS:
        # Nuitka's usual tool cannot read paths with Korean characters.
        options += [f"--windows-icon-from-ico={ROOT / 'installer' / 'scene-app.ico'}", "--windows-console-mode=disable", "--experimental=force-dependencies-pefile",
                    f"--user-plugin={ROOT / 'tools' / 'nuitka_dll_cache.py'}"]
        # The linker misreads such a path in the argument file it gets from Nuitka, but not here.
        os.environ["LINK"] = f'/LIBPATH:"{Path(sys.base_prefix) / "libs"}"'
    if MACOS:
        options += ["--macos-app-name=SCENE App", f"--macos-app-version={VERSION}", f"--macos-app-icon={ROOT / 'installer' / 'scene-app.icns'}",
                    "--macos-signed-app-name=io.github.hyjys.scene-app"]
    with without_chromium_backend():
        run(sys.executable, "-m", "nuitka", *options, ROOT / "scene_app.py", cwd=ROOT)
    shutil.rmtree(STAGE.parent, ignore_errors=True)
    STAGE.parent.mkdir(parents=True)
    copy_app(output / ("scene_app.app" if MACOS else "scene_app.dist"), STAGE)
    if not EXECUTABLE.is_file():
        raise FileNotFoundError(f"Nuitka did not create {EXECUTABLE}")


def place(source: Path, name: str) -> None:
    """Copy one file into the application's resources."""
    if not source.is_file() or not source.stat().st_size:
        raise FileNotFoundError(f"Required distribution file is missing or empty: {source}")
    target = RESOURCES / name
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, target)


def notices() -> str:
    ffmpeg = VENDOR / "ffmpeg" / ("ffmpeg.exe" if WINDOWS else "bin/ffmpeg")
    license_text = subprocess.run([str(ffmpeg), "-hide_banner", "-L"], capture_output=True, text=True, encoding="utf-8",
                                  errors="replace", check=True)
    return (
        "Bundled third-party tools\n\n"
        f"SCENE App v{VERSION}: AGPL-3.0-or-later; see LICENSE.\nSource: {SOURCE_URL}\n"
        "Qt and Qt for Python (PySide6): LGPL-3.0-only, see licenses/Qt; the Qt libraries are separate files that you may replace.\n"
        "Qt sources: third-party-qt-sources on the same release page.\n"
        "Nuitka runtime: AGPL-3.0 with the Nuitka Runtime Library Exception; see licenses/nuitka.\n"
        "yt-dlp Python module: Unlicense; yt-dlp-ejs: Unlicense (bundled JS: MIT/ISC).\n"
        "Nanum Gothic Regular/Bold: SIL Open Font License 1.1; see assets/fonts/OFL.txt.\n"
        "python-docx: MIT; lxml: BSD-3-Clause; PyMuPDF / MuPDF: AGPL-3.0-or-later.\n"
        + ("Web pages: Qt WebEngine 6.140.0 with Chromium, LGPL-3.0-only and BSD-3-Clause; components in licenses/Qt/sboms.\n"
           "Qt WebEngine source: qtwebengine-everywhere-src-6.140.0.tar.xz on the same release page.\n" if LINUX else
           "Web pages use the system's own engine: Microsoft Edge WebView2 Evergreen Runtime or WebKit. None is included.\n") +
        "FFmpeg build: https://github.com/NevermindNilas/TAS-FFMPEG; see licenses/FFmpeg/LICENSING.md.\n"
        "FluidSynth: LGPL-2.1-or-later; see licenses/FLUIDSYNTH-LICENSE.txt.\n"
        "Fluid (R3) GM SoundFont: copyright Frank Wen, MIT; see licenses/FLUIDR3-LICENSE.txt.\n"
        "MIDI native dependencies: see licenses/MIDI-DEPENDENCY-LICENSES.txt.\n"
        "Deno: MIT; see licenses/DENO-LICENSE.txt.\n\n"
        "Exact versions, source locations and build configuration: THIRD_PARTY_SOURCES.md\n\n"
        "License notice reported by the bundled FFmpeg program:\n" + license_text.stdout + license_text.stderr)


def add_system_libraries() -> None:
    """On Linux Nuitka also copies libraries of the build system: name their packages and add the licences."""
    lines, licences = [], set()
    known = {path.name for package in ("PySide6", "shiboken6") for path in (Path(sys.prefix) / "lib").glob(f"python*/site-packages/{package}/**/*.so*")}
    for library in sorted(STAGE.rglob("*.so*")):
        if library.name in known or "vendor" in library.parts:
            continue
        found = next((path for folder in ("/usr/lib64", "/lib64") for path in Path(folder).glob(library.name)), None)
        if found is None:
            continue
        query = subprocess.run(["rpm", "-qf", "--qf", "%{NAME}|%{VERSION}-%{RELEASE}|%{LICENSE}|%{SOURCERPM}", str(found)],
                               capture_output=True, text=True)
        if query.returncode == 0:
            name, version, license_name, source = query.stdout.split("|")
            lines.append(f"{library.name}: {name} {version}, {license_name}, source package {source}")
            licences.add(name)
    if lines:
        place_text("licenses/system/README.txt", "AlmaLinux 9 libraries, unmodified except for their search path. Source packages: https://repo.almalinux.org/vault/\n\n"
                   + "\n".join(lines) + "\n")
    for name in licences:
        for path in (Path("/usr/share/licenses") / name).glob("*"):
            if path.is_file() and path.stat().st_size:
                place(path, f"licenses/system/{name}/{path.name}")


# Every Linux desktop has these, and drivers, sound and fonts only work with its own.
HOST_LIBRARIES = {
    "ld-linux-x86-64", "libc", "libm", "libdl", "libpthread", "librt", "libresolv", "libutil", "libmvec",
    "libstdc++", "libgcc_s", "libGL", "libEGL", "libgbm", "libdrm", "libX11", "libX11-xcb", "libxcb", "libwayland-client",
    "libfontconfig", "libfreetype", "libexpat", "libz", "libasound", "libpulse", "libdbus-1", "libudev", "libgssapi_krb5",
    "libglib-2.0", "libgthread-2.0"}
# Without a screen of its own, a debugger or Qt PDF, SCENE never loads these.
UNUSED_PLUGINS = ("libqeglfs*", "libqlinuxfb*", "libqminimal*", "libqvkkhrdisplay*", "libqvnc*", "libqpdf*", "*-server.so")
# Loaded only where the desktop brings what they need; Qt goes on without them.
OPTIONAL_PLUGINS = {"libqgtk3.so", "libcupsprintersupport.so"}


def _needed(path: Path) -> list[str]:
    return subprocess.run(["patchelf", "--print-needed", str(path)], capture_output=True, text=True, check=True).stdout.split()


def add_linux_libraries() -> None:
    """Nuitka leaves out what it takes for part of the system, but systems differ: complete the application."""
    for pattern in UNUSED_PLUGINS:
        for path in (STAGE / "PySide6" / "qt-plugins").rglob(pattern):
            path.unlink()
    waiting = [path for path in STAGE.rglob("*") if path.is_file() and "vendor" not in path.relative_to(STAGE).parts
               and path.name not in OPTIONAL_PLUGINS and path.open("rb").read(4) == b"\x7fELF"]
    present = {path.name for path in STAGE.rglob("*")}
    # Chromium's NSS loads these by name from beside libnss3, so nothing shows that they belong to it.
    wanted = {"libsoftokn3.so", "libfreebl3.so", "libfreeblpriv3.so"}
    while waiting or wanted:
        while waiting:
            wanted.update(_needed(waiting.pop()))
        for name in sorted(wanted):
            if name in present or name.partition(".so")[0] in HOST_LIBRARIES:
                continue
            source = Path("/usr/lib64") / name
            if not source.is_file():
                raise FileNotFoundError(f"The application needs {name}, which this system does not have")
            target = STAGE / name
            shutil.copy2(source.resolve(), target)
            target.chmod(0o755)
            run("patchelf", "--set-rpath", "$ORIGIN", target)
            present.add(name)
            waiting.append(target)
        wanted.clear()


def place_text(name: str, text: str) -> None:
    target = RESOURCES / name
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8", newline="\n")


def dress() -> None:
    """Add the fonts, programs, licences and instructions, then record every file."""
    place_bytecode()
    for name in ("LICENSE", "THIRD_PARTY_SOURCES.md"):
        place(ROOT / name, name)
    place(ROOT / "docs" / "SCENE-사용법.txt", "사용법.txt")
    place(ROOT / "docs" / "README.en.md", "README.en.md")
    place(ROOT / "docs" / "FFMPEG-SOURCES.md", "docs/FFMPEG-SOURCES.md")
    for path in (ROOT / "assets" / "fonts").iterdir():
        place(path, f"assets/fonts/{path.name}")
    for name in ("DENO-LICENSE.txt", "FLUIDSYNTH-LICENSE.txt", "FLUIDR3-LICENSE.txt", "MIDI-DEPENDENCY-LICENSES.txt"):
        place(VENDOR / name, f"licenses/{name}")
    for name in ("LGPL-3.0.txt", "GPL-3.0.txt"):  # The first builds on the second.
        place(VENDOR / name, f"licenses/Qt/{name}")
    place(VENDOR / "EJS-THIRD-PARTY-LICENSES.txt", "licenses/yt-dlp-ejs/JS-DEPENDENCIES.txt")
    for name in ("ffmpeg", "deno", "fluidsynth", "midi-sources"):
        place(VENDOR / f"{name}.json", f"vendor/{name}.json")
    for name in PROGRAMS:
        for path in (VENDOR / name).rglob("*"):
            relative = path.relative_to(VENDOR / name)
            if path.is_file() and relative.parts[0] not in {"licenses", "share"}:
                place(path, f"vendor/{name}/{relative.as_posix()}")
    # Upstream requires its whole licence directory to travel with the binaries.
    for path in (VENDOR / "ffmpeg" / "licenses").rglob("*"):
        if path.is_file() and path.stat().st_size:
            place(path, f"licenses/FFmpeg/{path.relative_to(VENDOR / 'ffmpeg' / 'licenses').as_posix()}")
    place(VENDOR / "ffmpeg" / "share" / "tas-ffmpeg" / "configure-command.txt", "licenses/FFmpeg/configure-command.txt")
    for package in NOTICE_PACKAGES:
        found = 0
        for source, name in license_files(package):
            place(source, f"licenses/{package}/{name}")
            found += 1
        if not found:
            raise RuntimeError(f"No installed licence notice for {package}")
    place(python_license(), "licenses/PYTHON-LICENSE.txt")
    if LINUX:
        add_linux_libraries()
        add_system_libraries()
        for name in ("scene-app.desktop", "scene-app.png", "scene-app.apparmor"):
            place(ROOT / "installer" / name, name)
        place(VENDOR / "CHROMIUM-LICENSE.txt", "licenses/Qt/CHROMIUM-LICENSE.txt")
        place(VENDOR / "APPIMAGE-RUNTIME-LICENSES.txt", "licenses/APPIMAGE-RUNTIME-LICENSES.txt")
        for package in QT_PACKAGES:
            for path in importlib.metadata.files(package):
                if path.suffix == ".spdx":
                    place(Path(path.locate()), f"licenses/Qt/sboms/{path.name}")
    place_text("THIRD-PARTY.txt", notices())
    if MACOS:
        # Programs inside a bundle are signed before the bundle itself.
        for path in (*(RESOURCES / "vendor").rglob("*"), *(RESOURCES / "packages").rglob("*")):
            if path.is_file() and (path.suffix in {".dylib", ".so"} or os.access(path, os.X_OK)):
                run("codesign", "--force", "--sign", "-", path)
    files = {path.relative_to(STAGE).as_posix(): {"bytes": path.stat().st_size, "sha256": digest(path)}
             for path in sorted(STAGE.rglob("*")) if path.is_file() and not path.is_symlink()
             and path.parent != STAGE / "Contents" / "_CodeSignature"}  # Signing the macOS bundle below writes it anew.
    place_text("manifest.json", json.dumps({
        "application": "SCENE App", "version": VERSION, "license": "AGPL-3.0-or-later", "source": SOURCE_URL, "target": TARGET,
        "python": sys.version.split()[0], "dependencies": {name: importlib.metadata.version(name) for name in (*QT_PACKAGES, *NOTICE_PACKAGES)},
        "executable": EXECUTABLE.relative_to(STAGE).as_posix(), "app_sources": app_sources(), "files": files,
    }, ensure_ascii=False, indent=2) + "\n")
    if MACOS:
        run("codesign", "--force", "--sign", "-", STAGE)
        run("codesign", "--verify", "--deep", "--strict", STAGE)


def python_license() -> Path:
    base = Path(sys.base_prefix)
    version = f"python{sys.version_info.major}.{sys.version_info.minor}"
    for path in (base / "LICENSE.txt", base / "lib" / version / "LICENSE.txt", base / "LICENSE"):
        if path.is_file():
            return path
    raise FileNotFoundError(f"Python license missing below {base}")


def license_files(package: str) -> list[tuple[Path, str]]:
    distribution = importlib.metadata.distribution(package)
    found = []
    for path in distribution.files or ():
        if not path.name.lower().startswith(("license", "copying", "notice")):
            continue
        parts = PurePosixPath(str(path).replace("\\", "/")).parts
        index = next((index for index, part in enumerate(parts) if part.endswith(".dist-info")), None)
        relative = PurePosixPath(*parts[index + 1:]) if index is not None else PurePosixPath(*parts)
        if relative.is_absolute() or ".." in relative.parts:
            raise ValueError(f"Unsafe dependency license path: {path}")
        source = Path(distribution.locate_file(path))
        if source.is_file() and source.stat().st_size:
            found.append((source, relative.as_posix()))
    return found


def pack() -> None:
    DIST.mkdir(exist_ok=True)
    ARCHIVE.unlink(missing_ok=True)
    if MACOS:
        image = BUILD / "dmg"
        shutil.rmtree(image, ignore_errors=True)
        image.mkdir()
        copy_app(STAGE, image / STAGE.name)
        (image / "Applications").symlink_to("/Applications")
        for name in ("LICENSE", "사용법.txt", "README.en.md"):
            shutil.copy2(RESOURCES / name, image / name)
        run("hdiutil", "create", "-volname", f"SCENE App {VERSION}", "-srcfolder", image, "-format", "ULMO", "-ov", ARCHIVE)
    elif WINDOWS:
        with zipfile.ZipFile(ARCHIVE, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
            for path in sorted(STAGE.rglob("*")):
                if path.is_file():
                    archive.write(path, f"{STAGE.name}/{path.relative_to(STAGE).as_posix()}")
    else:
        with tarfile.open(ARCHIVE, "w:xz", preset=9) as archive:
            archive.add(STAGE, STAGE.name)
        pack_appimage()
    write_checksum(ARCHIVE)


def pack_appimage() -> None:
    """The runtime program followed by a compressed file system, which it mounts and starts AppRun in."""
    pin = json.loads((VENDOR / "appimage.json").read_text(encoding="utf-8"))
    runtime = fetch_vendor.download(pin["url"], BUILD / "appimage-runtime", pin["bytes"], pin["sha256"])
    folder, image = BUILD / "AppDir", BUILD / "AppDir.squashfs"
    shutil.rmtree(folder, ignore_errors=True)
    copy_app(STAGE, folder)
    (folder / "AppRun").symlink_to(EXECUTABLE.name)
    (folder / ".DirIcon").symlink_to("scene-app.png")
    run("mksquashfs", folder, image, "-noappend", "-root-owned", "-no-xattrs", "-comp", "zstd", "-Xcompression-level", "22",
        "-b", "256K", "-quiet", "-no-progress")
    with APPIMAGE.open("wb") as output:
        for part in (runtime, image):
            with part.open("rb") as source:
                shutil.copyfileobj(source, output, length=1024 * 1024)
    APPIMAGE.chmod(0o755)
    write_checksum(APPIMAGE)


def find_inno() -> Path:
    candidates = [
        Path(os.environ[name]) / folder / "ISCC.exe" for name, folder in (
            ("ProgramFiles(x86)", "Inno Setup 7"), ("ProgramFiles", "Inno Setup 7"), ("LOCALAPPDATA", "Programs/Inno Setup 7"))
        if name in os.environ] + [shutil.which("ISCC.exe")]  # The search path may hold version 6.
    found = next((Path(path) for path in candidates if path and Path(path).is_file()), None)
    if found is None:
        raise FileNotFoundError("Inno Setup 7 이상을 설치하거나 --inno로 ISCC.exe 경로를 지정해 주세요.")
    return found


def build_installer(compiler: Path) -> None:
    run(compiler, f"/DAppVersion={VERSION}", f"/DStageDir={STAGE}", f"/DReleaseDir={DIST}", ROOT / "installer" / "sceneapp.iss",
        stdout=subprocess.DEVNULL)
    write_checksum(DIST / f"sceneapp-{VERSION}-windows-x64-setup.exe")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--installer", action="store_true", help="also create the Windows installer (Inno Setup 7)")
    parser.add_argument("--inno", type=Path, help="path of ISCC.exe")
    parser.add_argument("--skip-compile", action="store_true", help="pack the previous Nuitka result again")
    args = parser.parse_args()
    inno = (args.inno or find_inno()) if args.installer else None  # Missing tools stop the build before it compiles.
    for name in PROGRAMS:
        fetch_vendor.fetch(name)
    if not args.skip_compile:
        compile_app()
    dress()
    pack()
    if inno:
        build_installer(inno)


if __name__ == "__main__":
    main()
