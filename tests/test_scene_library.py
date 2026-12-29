"""Cue tags, per-file settings and in-place replacement that never loses a source."""

import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from i18n import set_language
from backend import AppError
import scene_library as library

set_language("ko")


class CategoryTests(unittest.TestCase):
    def test_tag_is_guessed_from_name_then_folder(self):
        for path, expected in (("bgm1_오프닝.mp3", "bgm"), ("SFX 2_문.wav", "sfx"), ("se-3.wav", "sfx"),
                               ("효과음/bgm3_문.mp3", "sfx"), ("BGM/왈츠.mp3", "bgm"), ("sfx/종.mp3", "sfx"),
                               ("bgm/sfx1_종.mp3", "sfx"), ("왈츠.mp3", None), ("secret.mp3", None), ("bgmusic.mp3", None)):
            with self.subTest(path=path):
                self.assertEqual(library.guess_category(Path("공연") / path), expected)

    def test_chosen_tag_wins_and_damaged_tag_is_ignored(self):
        self.assertEqual(library.category_of("bgm1_a.mp3", {"category": "sfx"}), "sfx")
        self.assertEqual(library.category_of("bgm1_a.mp3", {"category": ["x"]}), "bgm")

    def test_sfx_numbers_follow_bgm_numbers(self):
        names = ["그밖.mp3", "sfx10_a.mp3", "bgm10_a.mp3", "sfx2_a.mp3", "bgm2.5_a.mp3", "bgm2_a.mp3"]
        self.assertEqual(sorted(names, key=library.cue_sort_key),
                         ["bgm2_a.mp3", "bgm2.5_a.mp3", "bgm10_a.mp3", "sfx2_a.mp3", "sfx10_a.mp3", "그밖.mp3"])


class FolderCase(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.folder = Path(self.temporary.name).resolve()

    def file(self, name, data=b"original"):
        path = self.folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return path

    def settings(self):
        path = self.folder / library.CUE_SETTINGS_FILE
        return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None


class TagStorageTests(FolderCase):
    def test_tag_is_added_beside_other_values_and_removed_for_automatic(self):
        path, other = self.file("a.mp3"), {"b.mp3": {"default_volume": 40}}
        (self.folder / library.CUE_SETTINGS_FILE).write_text(json.dumps({"a.mp3": {"amplification": 150}, **other}), encoding="utf-8")
        self.assertEqual(library.set_category(path, "sfx"), {"amplification": 150, "category": "sfx"})
        self.assertEqual(self.settings(), {"a.mp3": {"amplification": 150, "category": "sfx"}, **other})
        library.set_category(path, None)
        self.assertEqual(self.settings(), {"a.mp3": {"amplification": 150}, **other})

    def test_damaged_settings_file_is_not_overwritten(self):
        path = self.file("a.mp3")
        settings = self.folder / library.CUE_SETTINGS_FILE
        settings.write_text("{broken", encoding="utf-8")
        with self.assertRaises(AppError):
            library.set_category(path, "bgm")
        self.assertEqual(settings.read_text(encoding="utf-8"), "{broken")


class ReplacementTests(FolderCase):
    def test_wav_becomes_mp3_with_its_settings_and_can_be_restored(self):
        path, new = self.file("bgm1_a.wav"), self.file("work/new.mp3", b"converted")
        library.write_track_entry(path, {"amplification": 200, "category": "bgm"})
        change = library.replace_media(path, new, reset_amplification=True)
        self.assertEqual(change.output.name, "bgm1_a.mp3")
        self.assertEqual((change.output.read_bytes(), change.backup.read_bytes()), (b"converted", b"original"))
        self.assertFalse(path.exists())
        self.assertEqual(self.settings(), {"bgm1_a.mp3": {"category": "bgm"}})
        self.assertEqual(library.list_media(self.folder), [change.output])
        library.restore_media(change)
        self.assertEqual(path.read_bytes(), b"original")
        self.assertFalse(change.output.exists() or change.backup.exists())
        self.assertEqual(self.settings(), {"bgm1_a.wav": {"amplification": 200, "category": "bgm"}})

    def test_repeated_replacement_keeps_every_earlier_version(self):
        path = self.file("bgm1_a.mp3", b"1")
        for data in (b"2", b"3"):
            library.replace_media(path, self.file("work/new.mp3", data))
        backups = {p.read_bytes() for p in (self.folder / library.BACKUP_FOLDER).iterdir()}
        self.assertEqual((path.read_bytes(), backups), (b"3", {b"1", b"2"}))

    def test_other_cue_with_the_target_name_is_never_overwritten(self):
        path, other, new = self.file("a.wav"), self.file("a.mp3", b"other"), self.file("work/new.mp3")
        with self.assertRaisesRegex(AppError, "같은 이름"):
            library.replace_media(path, new)
        self.assertEqual((path.read_bytes(), other.read_bytes()), (b"original", b"other"))

    def test_failure_after_moving_the_original_puts_it_back(self):
        path, new = self.file("a.wav"), self.file("work/new.mp3", b"converted")
        with patch.object(library, "write_track_entry", side_effect=OSError("disk full")), self.assertRaises(OSError):
            library.replace_media(path, new)
        self.assertEqual((path.read_bytes(), new.read_bytes()), (b"original", b"converted"))
        self.assertFalse((self.folder / "a.mp3").exists())

    def test_file_edited_after_conversion_is_not_discarded_by_undo(self):
        path = self.file("a.mp3")
        change = library.replace_media(path, self.file("work/new.mp3", b"converted"))
        path.write_bytes(b"edited elsewhere")
        with self.assertRaisesRegex(AppError, "되돌리지"):
            library.restore_media(change)
        self.assertEqual((path.read_bytes(), change.backup.read_bytes()), (b"edited elsewhere", b"original"))

    @unittest.skipUnless(sys.platform == "win32", "Only Windows locks a file that is open")
    def test_locked_original_reports_and_stays(self):
        path, new = self.file("a.mp3"), self.file("work/new.mp3", b"converted")
        with patch.object(library.time, "sleep"), path.open("rb"), self.assertRaisesRegex(AppError, "사용 중"):
            library.replace_media(path, new)
        self.assertEqual(path.read_bytes(), b"original")

    def test_work_folder_leaves_nothing_behind(self):
        with self.assertRaises(RuntimeError), library.work_folder(self.folder) as work:
            (work / "partial.mp3").write_bytes(b"x")
            self.assertEqual(library.list_media(self.folder), [])
            raise RuntimeError
        self.assertEqual(list(self.folder.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
