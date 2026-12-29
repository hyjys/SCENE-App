"""Pins and versions that a release depends on."""

import json
import re
import sys
import tomllib
import unittest

from support import ROOT
from ui_theme import VERSION


def manifest(name):
    return json.loads((ROOT / "vendor" / f"{name}.json").read_text(encoding="utf-8"))


class ReleaseTests(unittest.TestCase):
    def test_project_and_documents_name_the_current_version(self):
        project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
        self.assertEqual(project["version"], VERSION)
        for name in ("README.md", "THIRD_PARTY_SOURCES.md", "docs/README.en.md", "docs/SCENE-사용법.txt", "docs/FFMPEG-SOURCES.md"):
            with self.subTest(document=name):
                self.assertIn(f"v{VERSION}", (ROOT / name).read_text(encoding="utf-8")[:400])

    def test_every_download_is_pinned_for_the_three_systems(self):
        for name in ("ffmpeg", "deno"):
            self.assertEqual(set(manifest(name)["platforms"]), {"win32-x86_64", "darwin-arm64", "linux-x86_64"})
        self.assertEqual(set(manifest("fluidsynth")["platforms"]), {"win32-x86_64"})  # Compiled elsewhere.
        for name in ("ffmpeg", "deno", "fluidsynth"):
            for build in manifest(name)["platforms"].values():
                self.assertRegex(build["archive_sha256"], r"^[0-9a-f]{64}$")
                self.assertTrue(build["archive_url"].startswith("https://github.com/"))
                for entry in build["files"].values():
                    self.assertRegex(entry["sha256"], r"^[0-9a-f]{64}$")

    def test_qt_sources_match_the_locked_qt(self):
        lock = tomllib.loads((ROOT / "uv.lock").read_text(encoding="utf-8"))
        version = next(entry["version"] for entry in lock["package"] if entry["name"] == "pyside6-essentials")
        for entry in manifest("qt-sources"):
            self.assertIn(version, entry["filename"])

    def test_modules_that_only_the_bytecode_uses_are_included(self):
        sys.path.insert(0, str(ROOT / "tools"))
        self.addCleanup(sys.path.remove, str(ROOT / "tools"))
        import build
        folder, modules = build.site_modules()
        self.assertTrue((folder / "youtube").exists() or (folder / "youtube.py").exists())
        self.assertLessEqual({"xml.etree.ElementTree", "yt_dlp", "yt_dlp.jsinterp", "yt_dlp.networking.impersonate"}, set(modules))
        self.assertFalse([name for name in modules if name.startswith("yt_dlp.extractor")])
        self.assertFalse([name for name in modules if not re.fullmatch(r"[A-Za-z_][\w.]*", name)])


if __name__ == "__main__":
    unittest.main()
