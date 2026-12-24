"""Verify the SCENE App ZIP and frozen GUI without a system Python/Node dependency."""

from __future__ import annotations

from datetime import datetime, timezone
from functools import partial
import hashlib
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import json
import marshal
import os
from pathlib import Path
import re
import subprocess
import threading
import traceback
import types
import uuid
import xml.etree.ElementTree as ET
import zipfile


ROOT = Path(__file__).resolve().parents[1]
VERSION = "1.2"
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
VARIANTS = {
    "scene": ("scene-app.zip", "SCENE-App", "sceneapp.exe"),
}
LEGACY_WEB_PACKAGES = frozenset({
    "tkinterweb", "tkinterweb-tkhtml", "tkinterweb-tkhtml-extras", "pythonmonkey", "pminit",
    "aiohttp", "aiohappyeyeballs", "aiosignal", "attrs", "frozenlist", "multidict",
    "propcache", "pyreadline3", "yarl",
})


def require(condition: bool, message: str) -> None:
    if not condition:
        raise RuntimeError(message)


def sha256(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _code_signature(value):
    """Compare compiled behavior while ignoring source paths and line tables."""
    if isinstance(value, types.CodeType):
        fields = ("co_name", "co_qualname", "co_argcount", "co_posonlyargcount", "co_kwonlyargcount",
                  "co_nlocals", "co_stacksize", "co_flags", "co_code", "co_names", "co_varnames",
                  "co_freevars", "co_cellvars", "co_exceptiontable")
        return tuple(getattr(value, name) for name in fields) + (tuple(_code_signature(item) for item in value.co_consts),)
    if isinstance(value, tuple):
        return tuple(_code_signature(item) for item in value)
    return value


def verify_embedded_sources(executable: Path) -> dict:
    from PyInstaller.archive.readers import CArchiveReader
    archive = CArchiveReader(str(executable))
    pyz = archive.open_embedded_archive("PYZ.pyz")
    retired_modules = {name.replace("-", "_") for name in LEGACY_WEB_PACKAGES}
    require(not any(name.split(".", 1)[0] in retired_modules for name in pyz.toc),
            "Frozen executable still contains retired browser modules")
    native_libraries = {name.replace("\\", "/").lower() for name in archive.toc}
    require("tkwebview/platform/win32/x64/webview.dll" in native_libraries,
            "Frozen executable is missing the tkwebview native browser library")
    require(any(name.rsplit("/", 1)[-1] == "msvcp140.dll" for name in native_libraries),
            "Frozen executable is missing the native browser's MSVC runtime")
    require(not any("mozjs" in name or name.startswith(("tkinterweb/", "pythonmonkey/", "pminit/"))
                    for name in native_libraries),
            "Frozen executable still contains retired browser libraries")
    paths = set(ROOT.glob("scene_*.py"))
    paths.update(ROOT / name for name in ("backend.py", "ui_theme.py", "ui_translations.py", "i18n.py"))
    checked = {}
    for path in sorted(paths):
        name = path.stem
        embedded = marshal.loads(archive.extract(name)) if name == "scene_app" else pyz.extract(name)
        expected = compile(path.read_bytes(), str(path), "exec", dont_inherit=True, optimize=0)
        require(_code_signature(embedded) == _code_signature(expected), f"Stale frozen module: {path.name}")
        checked[path.name] = {"source_sha256": sha256(path), "compiled_behavior_matches": True}
    return checked


def verify_source_archive() -> dict:
    path = ROOT / "dist" / f"SCENE-App-v{VERSION}-source.zip"
    expected_sha = path.with_suffix(".zip.sha256").read_text(encoding="ascii").split()[0]
    require(sha256(path) == expected_sha, "Source archive SHA-256 mismatch")
    with zipfile.ZipFile(path) as archive:
        require(archive.testzip() is None, "Corrupt source archive")
        prefix = f"SCENE-App-v{VERSION}/"
        manifest = json.loads(archive.read(prefix + "SOURCE-MANIFEST.json"))
        require(manifest.get("version") == VERSION, "Stale source archive version")
        for name, expected in manifest["files"].items():
            source = (ROOT / name).resolve()
            require(source.is_relative_to(ROOT.resolve()), f"Unsafe source manifest path: {name}")
            content = archive.read(prefix + name)
            require(len(content) == expected["bytes"] and hashlib.sha256(content).hexdigest() == expected["sha256"],
                    f"Source archive entry integrity mismatch: {name}")
            require(source.is_file() and sha256(source) == expected["sha256"], f"Stale source archive entry: {name}")
    return {"archive": str(path), "bytes": path.stat().st_size, "sha256": expected_sha,
            "files_match_current_sources": len(manifest["files"])}


def portable_environment() -> dict[str, str]:
    environment = os.environ.copy()
    windows = Path(environment.get("SystemRoot", r"C:\Windows"))
    environment["PATH"] = os.pathsep.join((str(windows / "System32"), str(windows)))
    environment["DENO_NO_UPDATE_CHECK"] = "1"
    for name in ("PYTHONPATH", "PYTHONHOME", "NODE_PATH"):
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


def verify_archive(variant: str, work_dir: Path) -> tuple[Path, dict]:
    archive_name, folder, executable = VARIANTS[variant]
    source = ROOT / "dist" / archive_name
    require(source.is_file(), f"Build the release first; archive is missing: {source}")
    checksum_file = source.with_suffix(".zip.sha256")
    expected_zip_sha = checksum_file.read_text(encoding="ascii").split()[0]
    actual_zip_sha = sha256(source)
    require(actual_zip_sha == expected_zip_sha, f"ZIP SHA-256 mismatch: {source}")
    extraction_root = work_dir / variant
    extraction_root.mkdir()
    with zipfile.ZipFile(source) as archive:
        require(archive.testzip() is None, f"Corrupt ZIP: {source}")
        for member in archive.infolist():
            destination = (extraction_root / member.filename).resolve()
            require(destination.is_relative_to(extraction_root.resolve()),
                    f"ZIP member escapes extraction directory: {member.filename}")
            require((member.external_attr >> 16) & 0o170000 != 0o120000,
                    f"Unexpected symbolic link in ZIP: {member.filename}")
        archive.extractall(extraction_root)
    app_root = extraction_root / folder
    manifest = json.loads((app_root / "manifest.json").read_text(encoding="utf-8"))
    require(manifest["variant"] == variant and manifest["executable"] == executable,
            f"Incorrect variant manifest: {source}")
    required = {executable, "vendor/ffmpeg/ffmpeg.exe", "vendor/ffmpeg/avcodec-63.dll", "licenses/FFmpeg/LICENSING.md", "LICENSE", "THIRD_PARTY_SOURCES.md", "licenses/DENO-LICENSE.txt",
                "licenses/CTkPDFViewer-LICENSE.txt", "licenses/WEBVIEW-LICENSE.txt",
                "vendor/fluidsynth.json", "vendor/fluidsynth/fluidsynth.exe", "vendor/fluidsynth/FluidR3_GM.sf3",
                "assets/fonts/NanumGothic-Regular.ttf", "assets/fonts/NanumGothic-Bold.ttf", "assets/fonts/OFL.txt"}
    require(required.issubset(manifest["files"]), f"Incomplete file manifest: {source}")
    require(manifest.get("application") == "SCENE App", f"Wrong application: {source}")
    require(manifest.get("version") == VERSION, f"Wrong release version: {source}")
    dependencies = {name.lower().replace("_", "-"): version
                    for name, version in manifest.get("dependencies", {}).items()}
    require(dependencies.get("tkwebview") == "0.3.0", "tkwebview was not included in the release manifest")
    require(not LEGACY_WEB_PACKAGES.intersection(dependencies),
            "Release manifest still includes retired browser dependencies")
    require(not any(name.startswith("licenses/" + package + "/")
                    for name in manifest["files"] for package in LEGACY_WEB_PACKAGES),
            "Release archive still includes retired browser licenses")
    require(not any((app_root / name).exists() for name in ("gui-yt-dlp.exe", "sceneaudiodown.exe")),
            "Legacy applications must not be included in SCENE App")
    require(not (app_root / "yt-dlp.exe").exists(), "SCENE App must use the embedded Python module")
    require(not any(name.lower().endswith(".sf2") for name in manifest["files"]),
            "Only the compressed SF3 SoundFont may be included in the portable runtime")
    for name, expected in manifest["files"].items():
        path = (app_root / name).resolve()
        require(path.is_relative_to(app_root.resolve()), f"Unsafe manifest filename: {name}")
        require(path.is_file(), f"Manifest file missing: {path}")
        require(path.stat().st_size == expected["bytes"], f"File size mismatch: {path}")
        require(sha256(path) == expected["sha256"], f"File SHA-256 mismatch: {path}")
    return app_root, {"archive": str(source), "bytes": source.stat().st_size,
                      "sha256": actual_zip_sha, "manifest": manifest, "extracted_to": str(app_root)}


def frozen_check(executable: Path, arguments: list[str], report_path: Path,
                 environment: dict[str, str]) -> dict:
    result = run([str(executable), *arguments, str(report_path)], cwd=executable.parent,
                 environment=environment, check=False)
    require(report_path.is_file(),
            f"Frozen executable wrote no report ({result.returncode}): {executable}\n{result.stderr}")
    report = json.loads(report_path.read_text(encoding="utf-8"))
    require(result.returncode == 0 and report.get("ok") is True,
            f"Frozen check failed: {executable}\n{report.get('error', result.stderr)}")
    require(report.get("frozen") is True, f"Check did not run a frozen executable: {executable}")
    require(Path(report["app_dir"]).resolve() == executable.parent.resolve(),
            f"Frozen executable uses the wrong application directory: {report['app_dir']}")
    require(report.get("version") == VERSION, "Frozen app has the wrong version")
    require(report.get("variant") == "SCENE App", "Frozen app has the wrong product identity")
    require(report.get("blackscreen_available") is True, "Integrated blackscreen controls are missing")
    require(report.get("fonts", {}).get("family") == "NanumGothic", "Bundled Korean font was not applied")
    require(report.get("customtkinter") == "6.0.0", "CustomTkinter was not bundled")
    if "--self-test" in arguments or "--self-test-language" in arguments:
        require(report.get("stage_available") is True, "Stage audio controls were not bundled")
        require(report.get("editor_available") is True, "Edit mode was not bundled")
        require(report.get("script_available") is True, "Local script viewer was not bundled")
        require(report.get("pdf_available") is True, "PDF renderer was not bundled")
        require(report.get("web_engine") == "tkwebview", "Frozen app is using the wrong browser engine")
        require(report.get("webview2_runtime") is True, "Microsoft Edge WebView2 Runtime was not available")
        require(report.get("web_javascript") is True, "Embedded WebView2 JavaScript runtime did not run")
        require(report.get("python_api") == "YoutubeDL", "The embedded yt_dlp API was not exercised")
        require(report.get("yt_dlp") == "2026.12.12", "Unexpected yt_dlp version")
        require(report.get("ejs_scripts", 0) >= 2, "Bundled EJS challenge scripts are missing")
    return report


def verify_mp3(path: Path, app_root: Path, environment: dict[str, str]) -> dict:
    require(path.is_file() and path.stat().st_size > 0, f"No MP3 output: {path}")
    result = run([str(app_root / "vendor" / "ffmpeg" / "ffmpeg.exe"), "-hide_banner", "-i", str(path)],
                 cwd=app_root, environment=environment, timeout=20, check=False)
    streams = re.findall(r"^\s*Stream #.*$", result.stderr, re.MULTILINE)
    require(sum("Audio: mp3" in stream for stream in streams) == 1,
            f"Expected one MP3 audio stream: {path}\n{result.stderr}")
    require(not any("Video:" in stream for stream in streams), f"Unexpected video stream: {path}")
    run([str(app_root / "vendor" / "ffmpeg" / "ffmpeg.exe"), "-hide_banner", "-loglevel", "error", "-nostdin",
         "-i", str(path), "-map", "0:a:0", "-f", "null", "-"],
        cwd=app_root, environment=environment, timeout=20)
    return {"path": str(path), "bytes": path.stat().st_size, "sha256": sha256(path), "streams": streams}


class QuietHandler(SimpleHTTPRequestHandler):
    def log_message(self, format, *args):
        pass


def verify_midi_workflow(app_root: Path, fixtures: Path, work_dir: Path, environment: dict[str, str]) -> dict:
    midi = fixtures / "학교 방송 MIDI.midi"
    # Format 0, one piano note, 96 ticks at 120 BPM.
    header = bytes.fromhex("4d546864 00000006 0000 0001 0060")
    track = bytes.fromhex("00 ff5103 07a120 00 c000 00 903c64 60 803c00 00 ff2f00")
    midi.write_bytes(header + b"MTrk" + len(track).to_bytes(4, "big") + track)
    original_sha = sha256(midi)
    converted = frozen_check(app_root / "sceneapp.exe",
                             ["--self-test-convert", str(midi), "008", "미디검증"],
                             work_dir / "scene-midi.json", environment)
    output = Path(converted["output"])
    require(output == app_root / "Downloads" / "bgm008_미디검증.mp3",
            f"Incorrect MIDI cue filename: {output}")
    require(sha256(midi) == original_sha, "MIDI source file was modified")
    media = verify_mp3(output, app_root, environment)
    result = run([str(app_root / "vendor" / "ffmpeg" / "ffmpeg.exe"), "-hide_banner", "-nostdin", "-i", str(output),
                  "-af", "volumedetect", "-f", "null", "-"],
                 cwd=app_root, environment=environment, timeout=20)
    peak = re.search(r"max_volume:\s+(-?\d+(?:\.\d+)?) dB", result.stderr)
    require(peak is not None and float(peak.group(1)) > -60, "FluidR3 rendered a silent MIDI preview tone")
    return {"conversion": converted, "media": media, "peak_dbfs": float(peak.group(1)), "source_preserved": True}


def verify_scene_workflows(app_root: Path, work_dir: Path, environment: dict[str, str]) -> dict:
    fixtures = work_dir / "fixtures"
    fixtures.mkdir()
    wav = fixtures / "외부 원본.wav"
    ffmpeg = str(app_root / "vendor" / "ffmpeg" / "ffmpeg.exe")
    executable = app_root / "sceneapp.exe"
    run([ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin", "-f", "lavfi", "-i",
         "sine=frequency=440:sample_rate=44100", "-t", "0.8", str(wav)],
        cwd=fixtures, environment=environment, timeout=30)
    original_wav_sha = sha256(wav)
    run([ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin", "-i", str(wav),
         "-map", "0:a:0", "-map", "0:a:0", "-c:a", "aac", "-b:a:0", "64k", "-b:a:1", "160k",
         "-f", "dash", "sample.mpd"], cwd=fixtures, environment=environment, timeout=30)
    xml = ET.parse(fixtures / "sample.mpd")
    representations = [node.attrib for node in xml.iter() if node.tag.rsplit("}", 1)[-1] == "Representation"]
    require(len(representations) == 2 and all(item.get("mimeType", "").startswith("audio/") for item in representations),
            f"Fixture must contain two audio-only representations: {representations}")
    highest = max(representations, key=lambda item: int(item["bandwidth"]))
    expected_id = highest["id"]
    expected_kbps = int(highest["bandwidth"]) / 1000
    server = ThreadingHTTPServer(("127.0.0.1", 0), partial(QuietHandler, directory=str(fixtures)))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        url = f"http://127.0.0.1:{server.server_port}/sample.mpd"
        download = frozen_check(executable, ["--self-test-download", url, "7", "다운로드검증"],
                                work_dir / "scene-download.json", environment)
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
    downloaded = Path(download["output"])
    require(downloaded.parent == app_root / "Downloads" and downloaded.name == "bgm7_다운로드검증.mp3",
            f"Incorrect downloaded cue filename: {downloaded}")
    expected_selections = (f"오디오 전용 ID {expected_id} · {expected_kbps:g} kbps",
                           f"audio-only ID {expected_id} · {expected_kbps:g} kbps")
    require(any(text in download["log"] for text in expected_selections), f"Highest bitrate was not selected:\n{download['log']}")
    require(any(text in download["log"] for text in (f"오디오 다운로드 · {expected_id} /", f"Downloading Audio · {expected_id} /")),
            f"The selected format ID was not downloaded:\n{download['log']}")
    downloaded_media = verify_mp3(downloaded, app_root, environment)
    require(not (app_root / "yt-dlp.exe").exists(), "No yt-dlp sidecar may be shipped")
    converted = frozen_check(executable, ["--self-test-convert", str(wav), "007.50", "외부음원검증"],
                             work_dir / "scene-convert.json", environment)
    converted_path = Path(converted["output"])
    require(converted_path.parent == app_root / "Downloads" and converted_path.name == "bgm007.50_외부음원검증.mp3",
            f"Incorrect converted cue filename: {converted_path}")
    require(sha256(wav) == original_wav_sha, "External source file was modified during conversion")
    require("FFmpeg: MP3 (libmp3lame, VBR 2)" in converted["log"], "External conversion did not report Make MP3 settings")
    midi = verify_midi_workflow(app_root, fixtures, work_dir, environment)
    require(not list((app_root / "Downloads").glob(".gui-yt-dlp-*")), "Successful workflows left working directories behind")
    converted_media = verify_mp3(converted_path, app_root, environment)
    return {"fixture": {"representations": representations, "selected_id": expected_id,
                         "selected_kbps": expected_kbps},
            "download": download, "download_media": downloaded_media,
            "convert_without_yt_dlp": converted, "converted_media": converted_media,
            "midi_conversion": midi,
            "external_source_preserved": True}


def main() -> None:
    (ROOT / "build").mkdir(exist_ok=True)
    work_dir = ROOT / "build" / ("release-check-" + uuid.uuid4().hex[:12])
    work_dir.mkdir()
    report = {"ok": False, "started_utc": datetime.now(timezone.utc).isoformat(), "workspace": str(work_dir),
              "variants": {}}
    environment = portable_environment()
    report["restricted_path"] = environment["PATH"]
    try:
        roots = {}
        for variant in VARIANTS:
            app_root, archive = verify_archive(variant, work_dir)
            roots[variant] = app_root
            executable = app_root / VARIANTS[variant][2]
            embedded_sources = verify_embedded_sources(executable)
            self_test = frozen_check(executable, ["--self-test"], work_dir / f"{variant}-self-test.json", environment)
            english_test = frozen_check(executable, ["--self-test-language", "en", "--self-test"], work_dir / f"{variant}-english.json", environment)
            require(english_test.get("language") == "en", "English diagnostic did not select English")
            report["variants"][variant] = {"archive": archive, "self_test": self_test, "english_test": english_test,
                                           "embedded_sources": embedded_sources}
            print(f"Verified {variant}: ZIP manifest, CustomTkinter/NanumGothic/yt_dlp/Deno, restricted PATH", flush=True)
        report["scene_workflows"] = verify_scene_workflows(roots["scene"], work_dir, environment)
        report["source_archive"] = verify_source_archive()
        report["ok"] = True
        print("Verified SCENE: highest-bitrate audio download and local audio/MIDI conversion", flush=True)
    except Exception:
        report["error"] = traceback.format_exc()
        print(report["error"], flush=True)
    report["completed_utc"] = datetime.now(timezone.utc).isoformat()
    destination = ROOT / "build" / "release-verification.json"
    destination.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"Verification report: {destination}", flush=True)
    if not report["ok"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
