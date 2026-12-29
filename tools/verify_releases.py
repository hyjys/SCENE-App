"""Verify the packed SCENE App for this system without using the system's own Python, Node or FFmpeg.

The archive is unpacked into a new folder. Its files are compared with the
manifest, and the real program then runs its self-tests with a restricted PATH.
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
from functools import partial
import hashlib
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import plistlib
import re
import shutil
import subprocess
import tarfile
import threading
import time
import traceback
import uuid
import xml.etree.ElementTree as ET
import zipfile

from release import APPIMAGE, ARCHIVE, BUILD, DIST, LINUX, MACOS, ROOT, STAGE, VERSION, WINDOWS, app_sources, digest


NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
RETIRED = ("tkinter", "customtkinter", "tkwebview", "_tk", "tcl", "yt-dlp.exe")


def require(condition: bool, message: str) -> None:
    if not condition:
        raise RuntimeError(message)


def portable_environment() -> dict[str, str]:
    environment = os.environ.copy()
    if WINDOWS:
        windows = Path(environment.get("SystemRoot", r"C:\Windows"))
        environment["PATH"] = os.pathsep.join((str(windows / "System32"), str(windows)))
    else:
        environment["PATH"] = "/usr/bin:/bin"
    environment["DENO_NO_UPDATE_CHECK"] = "1"
    for name in ("PYTHONPATH", "PYTHONHOME", "NODE_PATH", "LD_LIBRARY_PATH", "DYLD_LIBRARY_PATH", "VIRTUAL_ENV"):
        environment.pop(name, None)
    return environment


def run(command: list[str], *, cwd: Path, environment: dict[str, str], timeout: int = 120,
        check: bool = True) -> subprocess.CompletedProcess:
    result = subprocess.run(command, cwd=cwd, env=environment, capture_output=True,
                            text=True, encoding="utf-8", errors="replace",
                            creationflags=NO_WINDOW, timeout=timeout, check=False)
    if check and result.returncode:
        detail = (result.stdout + "\n" + result.stderr).strip()[-6000:]
        raise RuntimeError(f"{Path(command[0]).name} failed ({result.returncode})\n{detail}")
    return result


def unpack(target: Path) -> Path:
    """Unpack the archive as a user would; return the application folder."""
    require(ARCHIVE.is_file(), f"Build the release first; archive is missing: {ARCHIVE}")
    expected = ARCHIVE.with_name(ARCHIVE.name + ".sha256").read_text(encoding="ascii").split()[0]
    require(digest(ARCHIVE) == expected, f"SHA-256 mismatch: {ARCHIVE}")
    if WINDOWS:
        with zipfile.ZipFile(ARCHIVE) as archive:
            require(archive.testzip() is None, f"Corrupt ZIP: {ARCHIVE}")
            for member in archive.infolist():
                require((target / member.filename).resolve().is_relative_to(target.resolve()), f"Unsafe ZIP member: {member.filename}")
            archive.extractall(target)
    elif MACOS:
        mount = target / "volume"
        subprocess.run(["hdiutil", "attach", "-nobrowse", "-readonly", "-mountpoint", str(mount), str(ARCHIVE)], check=True)
        try:
            subprocess.run(["ditto", str(mount / STAGE.name), str(target / STAGE.name)], check=True)
        finally:
            subprocess.run(["hdiutil", "detach", str(mount)], check=True)
        subprocess.run(["codesign", "--verify", "--deep", "--strict", str(target / STAGE.name)], check=True)
    else:
        with tarfile.open(ARCHIVE) as archive:
            archive.extractall(target, filter="data")
    return target / STAGE.name


def verify_archive(app_root: Path) -> dict:
    resources = app_root / "Contents" / "Resources" if MACOS else app_root
    manifest = json.loads((resources / "manifest.json").read_text(encoding="utf-8"))
    require(manifest["application"] == "SCENE App" and manifest["version"] == VERSION, f"Wrong application or version: {ARCHIVE}")
    require(manifest["app_sources"] == app_sources(), "The program was built from other sources than the current ones")
    prefix = resources.relative_to(app_root).as_posix() + "/" if MACOS else ""
    ffmpeg = "vendor/ffmpeg/ffmpeg.exe" if WINDOWS else "vendor/ffmpeg/bin/ffmpeg"
    required = {manifest["executable"], *(prefix + name for name in (
        ffmpeg, "vendor/fluidsynth/FluidR3_GM.sf3", "licenses/FFmpeg/LICENSING.md", "LICENSE", "THIRD_PARTY_SOURCES.md",
        "licenses/DENO-LICENSE.txt", "THIRD-PARTY.txt",
        "assets/fonts/NanumGothic-Regular.ttf", "assets/fonts/NanumGothic-Bold.ttf", "assets/fonts/OFL.txt", "사용법.txt"))}
    require(required <= set(manifest["files"]), f"Incomplete file manifest: {sorted(required - set(manifest['files']))}")
    signed = {manifest["executable"]} if MACOS else set()  # Signing the bundle changes its main program last.
    for name, expected in manifest["files"].items():
        path = app_root / name
        require(path.resolve().is_relative_to(app_root.resolve()) and path.is_file(), f"Manifest file missing: {path}")
        if name not in signed:
            require(path.stat().st_size == expected["bytes"] and digest(path) == expected["sha256"], f"File differs from the manifest: {path}")
    present = [path.relative_to(app_root).as_posix() for path in app_root.rglob("*") if path.is_file()]
    chromium = [name for name in present if "webengine" in Path(name).name.lower() and not name.startswith("licenses/")]
    retired = [name for name in present if Path(name).name.lower().startswith(RETIRED)] + ([] if LINUX else chromium)
    require(not retired, f"Retired or forbidden components are included: {retired}")
    if LINUX:
        for part in ("QtWebEngineProcess", "libQt6WebEngineCore.so.6", "qtwebengine_resources.pak", "ko.pak", "icudtl.dat"):
            require(any(Path(name).name == part for name in present), f"Part of Qt WebEngine is missing: {part}")
    return {"archive": str(ARCHIVE), "bytes": ARCHIVE.stat().st_size, "sha256": digest(ARCHIVE), "files": len(present),
            "unpacked_bytes": sum((app_root / name).stat().st_size for name in present), "manifest": manifest}


def verify_icon(app_root: Path, manifest: dict) -> None:
    if WINDOWS:
        import ctypes
        count = ctypes.windll.shell32.ExtractIconExW(str(app_root / manifest["executable"]), -1, None, None, 0)
        require(count > 0, "The program has no icon")
    elif MACOS:
        information = plistlib.loads((app_root / "Contents" / "Info.plist").read_bytes())
        name = information.get("CFBundleIconFile", "")
        require(bool(name) and any((app_root / "Contents" / "Resources").glob(name + "*")), f"The bundle has no icon: {name}")
    else:
        require("scene-app.png" in manifest["files"], "The icon is missing")


def check_app(app_root: Path, manifest: dict, arguments: list[str], report_path: Path, environment: dict[str, str]) -> dict:
    executable = app_root / manifest["executable"]
    result = run([str(executable), *arguments, str(report_path)], cwd=report_path.parent, environment=environment, check=False)
    require(report_path.is_file(), f"The program wrote no report ({result.returncode}): {executable}\n{result.stdout}\n{result.stderr}")
    report = json.loads(report_path.read_text(encoding="utf-8"))
    require(result.returncode == 0 and report.get("ok") is True, f"Self-test failed ({result.returncode}):\n{report.get('error', result.stderr)}")
    require(report["compiled"] is True, "The check did not run the built program")
    require(Path(report["app_dir"]).resolve().is_relative_to(app_root.resolve()), f"Wrong application directory: {report['app_dir']}")
    require(report["version"] == VERSION and report["fonts"]["family"] == "NanumGothic", "Wrong version or font")
    if "--self-test" in arguments:
        dependencies = manifest["dependencies"]
        require(report["modes_available"] and report["pdf_available"], "Part of the interface is missing")
        require(report["pyside"] == dependencies["pyside6-essentials"], "Unexpected Qt for Python version")
        require(report["web_javascript"] is True, "The web view did not run JavaScript")
        require(report["python_api"] == "YoutubeDL" and report["yt_dlp"] == dependencies["yt-dlp"], "Unexpected yt-dlp")
        require(Path(report["runtime"]).resolve().is_relative_to(app_root.resolve()), "The bundled Deno was not used")
    return report


def verify_mp3(path: Path, ffmpeg: str, environment: dict[str, str]) -> dict:
    require(path.is_file() and path.stat().st_size > 0, f"No MP3 output: {path}")
    result = run([ffmpeg, "-hide_banner", "-nostdin", "-i", str(path), "-map", "0:a:0", "-af", "volumedetect", "-f", "null", "-"],
                 cwd=path.parent, environment=environment, timeout=20)
    streams = [line for line in re.split("Stream mapping:|Output #", result.stderr)[0].splitlines() if line.strip().startswith("Stream #")]
    require(len(streams) == 1 and "Audio: mp3" in streams[0], f"Expected one MP3 audio stream: {path}\n{result.stderr}")
    peak = re.search(r"max_volume:\s+(-?\d+(?:\.\d+)?) dB", result.stderr)
    require(peak is not None and float(peak[1]) > -60, f"Silent output: {path}")
    return {"path": str(path), "bytes": path.stat().st_size, "sha256": digest(path), "stream": streams[0].strip(), "peak_dbfs": float(peak[1])}


class QuietHandler(SimpleHTTPRequestHandler):
    def log_message(self, format, *args):
        pass


def verify_workflows(app_root: Path, manifest: dict, work_dir: Path, environment: dict[str, str]) -> dict:
    """Download, convert and render MIDI with the built program and only its own tools."""
    resources = app_root / "Contents" / "Resources" if MACOS else app_root
    ffmpeg = str(resources / ("vendor/ffmpeg/ffmpeg.exe" if WINDOWS else "vendor/ffmpeg/bin/ffmpeg"))
    fixtures = work_dir / "fixtures"
    fixtures.mkdir()
    wav, midi = fixtures / "외부 원본.wav", fixtures / "학교 방송 MIDI.midi"
    run([ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin", "-f", "lavfi", "-i",
         "sine=frequency=440:sample_rate=44100", "-t", "0.8", str(wav)], cwd=fixtures, environment=environment, timeout=30)
    run([ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin", "-i", str(wav),
         "-map", "0:a:0", "-map", "0:a:0", "-c:a", "aac", "-b:a:0", "64k", "-b:a:1", "160k",
         "-f", "dash", "sample.mpd"], cwd=fixtures, environment=environment, timeout=30)
    # Format 0, one piano note, 96 ticks at 120 BPM.
    track = bytes.fromhex("00 ff5103 07a120 00 c000 00 903c64 60 803c00 00 ff2f00")
    midi.write_bytes(bytes.fromhex("4d546864 00000006 0000 0001 0060") + b"MTrk" + len(track).to_bytes(4, "big") + track)
    originals = {path: digest(path) for path in (wav, midi)}
    representations = [node.attrib for node in ET.parse(fixtures / "sample.mpd").iter() if node.tag.rsplit("}", 1)[-1] == "Representation"]
    require(len(representations) == 2, f"The fixture must contain two audio-only representations: {representations}")
    highest = max(representations, key=lambda item: int(item["bandwidth"]))["id"]
    server = ThreadingHTTPServer(("127.0.0.1", 0), partial(QuietHandler, directory=str(fixtures)))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    results = {}
    try:
        for name, kind, source, number, title, expected in (
                ("download", "download", f"http://127.0.0.1:{server.server_port}/sample.mpd", "7", "다운로드검증", "bgm7_다운로드검증"),
                ("convert", "convert", str(wav), "007.50", "외부음원검증", "bgm007.50_외부음원검증"),
                ("midi", "convert", str(midi), "008", "미디검증", "bgm008_미디검증")):
            report = check_app(app_root, manifest, [f"--self-test-{kind}", source, number, title], work_dir / f"{name}.json", environment)
            output = Path(report["output"])
            require(re.fullmatch(re.escape(expected) + r"( \(\d+\))?\.mp3", output.name) is not None, f"Incorrect cue filename: {output}")
            require(not WINDOWS or output.parent == app_root / "Downloads", f"Incorrect output folder: {output}")
            require(not list(output.parent.glob(".gui-yt-dlp-*")), "A successful job left its working directory behind")
            results[name] = {"report": report, "media": verify_mp3(output, ffmpeg, environment)}
            output.unlink()
    finally:
        server.shutdown()
        server.server_close()
    log = results["download"]["report"]["log"]
    require(any(f"{text} ID {highest} ·" in log for text in ("오디오 전용", "audio-only")), f"The highest bitrate was not selected:\n{log}")
    require("FFmpeg: MP3 (libmp3lame, VBR 2)" in results["convert"]["report"]["log"], "The conversion did not use the MP3 settings")
    require(originals == {path: digest(path) for path in originals}, "A source file was modified")
    return results


def verify_installer(previous: Path, manifest: dict, work_dir: Path, environment: dict[str, str]) -> dict:
    """Install the previous version, then this one over it, run it and remove it."""
    require(WINDOWS and os.environ.get("GITHUB_ACTIONS") == "true", "This would replace an installed SCENE App: only for GitHub Actions")
    folder, setup = work_dir / "설치 SCENE App", DIST / f"sceneapp-{VERSION}-windows-x64-setup.exe"
    silent = ["/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART"]
    for number, program in enumerate((previous, setup)):
        run([str(program), *silent, "/SP-", f"/DIR={folder}"], cwd=work_dir, environment=dict(os.environ), timeout=600)
        require((folder / "sceneapp.exe").is_file(), f"Nothing was installed: {program}")
        if not number:
            own = folder / "Downloads" / "bgm1_내 음원.mp3"
            own.parent.mkdir(exist_ok=True)
            own.write_bytes(b"mine")
    for name, expected in manifest["files"].items():
        require(digest(folder / name) == expected["sha256"], f"The installed file differs: {name}")
    left = [name for path in folder.rglob("*") if path.is_file()
            and (name := path.relative_to(folder).as_posix()) not in manifest["files"]
            and not name.startswith(("Downloads/", "unins", "manifest"))]
    tested = check_app(folder, manifest, ["--self-test-language", "ko", "--self-test"], work_dir / "installed.json", environment)
    run([str(folder / "unins000.exe"), *silent], cwd=work_dir, environment=dict(os.environ), timeout=300)
    deadline = time.monotonic() + 60  # The uninstaller hands over to a copy of itself.
    while (folder / "sceneapp.exe").exists() and time.monotonic() < deadline:
        time.sleep(.5)
    require(not (folder / "sceneapp.exe").exists() and own.read_bytes() == b"mine", "Uninstalling kept the program or removed the user's files")
    return {"previous": previous.name, "installer": setup.name, "sha256": digest(setup), "left_from_previous": left, "self_test": tested}


def verify_appimage(manifest: dict, work_dir: Path, environment: dict[str, str]) -> dict:
    """Compare the files inside the AppImage and start it. Containers cannot mount it; it unpacks itself here."""
    require(digest(APPIMAGE) == APPIMAGE.with_name(APPIMAGE.name + ".sha256").read_text(encoding="ascii").split()[0], "AppImage SHA-256 mismatch")
    folder = work_dir / "appimage"
    folder.mkdir()
    run([str(APPIMAGE), "--appimage-extract"], cwd=folder, environment=environment)
    inside = folder / "squashfs-root"
    for name, expected in manifest["files"].items():
        require(digest(inside / name) == expected["sha256"], f"The AppImage differs from the archive: {name}")
    require((inside / "AppRun").resolve() == (inside / manifest["executable"]).resolve(), "AppRun does not start the program")
    path = folder / "report.json"
    result = run([str(APPIMAGE), "--appimage-extract-and-run", "--self-test-language", "ko", "--self-test", str(path)],
                 cwd=folder, environment=environment, check=False)
    require(path.is_file(), f"The AppImage wrote no report ({result.returncode}):\n{result.stdout}\n{result.stderr}")
    report = json.loads(path.read_text(encoding="utf-8"))
    require(result.returncode == 0 and report["ok"] and report["web_javascript"], f"AppImage self-test failed:\n{report.get('error', result.stderr)}")
    return {"file": APPIMAGE.name, "bytes": APPIMAGE.stat().st_size, "sha256": digest(APPIMAGE), "self_test": report}


def verify_source_archive() -> dict | None:
    path = DIST / f"SCENE-App-v{VERSION}-source.zip"
    if not path.is_file():
        return None
    require(digest(path) == path.with_name(path.name + ".sha256").read_text(encoding="ascii").split()[0], "Source archive SHA-256 mismatch")
    with zipfile.ZipFile(path) as archive:
        require(archive.testzip() is None, "Corrupt source archive")
        prefix = f"SCENE-App-v{VERSION}/"
        manifest = json.loads(archive.read(prefix + "SOURCE-MANIFEST.json"))
        for name, expected in manifest["files"].items():
            require(hashlib.sha256(archive.read(prefix + name)).hexdigest() == expected["sha256"] == digest(ROOT / name),
                    f"Stale or damaged source archive entry: {name}")
    return {"archive": str(path), "sha256": digest(path), "files_match_current_sources": len(manifest["files"])}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--upgrade-from", type=Path, metavar="SETUP", help="on GitHub Actions: install this version, then the new one over it")
    args = parser.parse_args()
    work_dir = BUILD / ("release-check-" + uuid.uuid4().hex[:12])
    work_dir.mkdir(parents=True)
    environment = portable_environment()
    report = {"ok": False, "started_utc": datetime.now(timezone.utc).isoformat(), "workspace": str(work_dir), "restricted_path": environment["PATH"]}
    try:
        app_root = unpack(work_dir)
        report["archive"] = verify_archive(app_root)
        manifest = report["archive"]["manifest"]
        verify_icon(app_root, manifest)
        for language in ("ko", "en"):
            tested = check_app(app_root, manifest, ["--self-test-language", language, "--self-test"], work_dir / f"self-test-{language}.json", environment)
            require(tested["language"] == language, f"The self-test did not use {language}")
            report[f"self_test_{language}"] = tested
        print("Verified: archive, interface in both languages, web view, Deno, yt-dlp, FFmpeg and FluidSynth", flush=True)
        report["workflows"] = verify_workflows(app_root, manifest, work_dir, environment)
        print("Verified: highest-bitrate download and local audio/MIDI conversion", flush=True)
        if LINUX:
            report["appimage"] = verify_appimage(manifest, work_dir, environment)
            print("Verified: AppImage contents and start", flush=True)
        if args.upgrade_from:
            report["installer"] = verify_installer(args.upgrade_from.resolve(), manifest, work_dir, environment)
            print("Verified: upgrade, installed program and removal. Left from the previous version:", report["installer"]["left_from_previous"], flush=True)
        report["source_archive"] = verify_source_archive()
        report["ok"] = True
        shutil.rmtree(work_dir, ignore_errors=True)
    except Exception:
        report["error"] = traceback.format_exc()
        print(report["error"], flush=True)
    report["completed_utc"] = datetime.now(timezone.utc).isoformat()
    destination = BUILD / "release-verification.json"
    destination.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"Verification report: {destination}", flush=True)
    if not report["ok"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
