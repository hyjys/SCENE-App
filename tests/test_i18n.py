"""OS display-language detection and localized backend behavior."""

from __future__ import annotations

import ast
from pathlib import Path
import re
import string
import unittest
from unittest.mock import patch

import support  # noqa: F401 - chooses Qt's invisible platform
import backend
import i18n
import scene_backend


ROOT = Path(__file__).resolve().parents[1]


class LanguageDetectionTests(unittest.TestCase):
    def test_windows_display_language_takes_precedence_over_region(self):
        with patch.object(i18n.sys, "platform", "win32"), \
                patch.object(i18n, "_windows_ui_language", return_value=0x0409), \
                patch.object(i18n, "_system_language", return_value="ko-KR"):
            self.assertEqual(i18n.detect_language(), "en")

    def test_korean_primary_language_and_other_windows_languages(self):
        for langid, expected in [(0x0412, "ko"), (0x0812, "ko"), (0x0409, "en"), (0x0411, "en")]:
            with self.subTest(langid=langid), patch.object(i18n.sys, "platform", "win32"), \
                    patch.object(i18n, "_windows_ui_language", return_value=langid):
                self.assertEqual(i18n.detect_language(), expected)

    def test_interface_language_on_other_platforms(self):
        for languages, expected in [(["ko-Kore-KR", "en-US"], "ko"), (["ko"], "ko"), (["en-US", "ko-KR"], "en"), (["ja-JP"], "en"), ([], "en")]:
            with self.subTest(languages=languages), patch.object(i18n.sys, "platform", "darwin"), patch.object(i18n, "QLocale") as system:
                system.system.return_value.uiLanguages.return_value = languages
                self.assertEqual(i18n.detect_language(), expected)

    def test_missing_windows_api_falls_back(self):
        with patch.object(i18n.sys, "platform", "win32"), \
                patch.object(i18n, "_windows_ui_language", side_effect=OSError("unavailable")), \
                patch.object(i18n, "_system_language", return_value="ko-KR"):
            self.assertEqual(i18n.detect_language(), "ko")


class TranslationTests(unittest.TestCase):
    def setUp(self):
        self.previous = i18n.get_language()

    def tearDown(self):
        i18n.set_language(self.previous)

    def test_korean_and_english_preserve_format_values(self):
        for language, expected in [("ko", "저장 완료: cue {1}.mp3"), ("en", "Saved: cue {1}.mp3")]:
            i18n.set_language(language)
            self.assertEqual(i18n.tr("저장 완료: {path}", path="cue {1}.mp3"), expected)

    def test_backend_error_and_cancel_are_english(self):
        i18n.set_language("en")
        with self.assertRaisesRegex(backend.AppError, "Enter a valid http"):
            backend._validate_url("not a URL")
        runner = backend.ProcessRunner(lambda *_args: None)
        runner.cancel()
        with self.assertRaisesRegex(backend.Cancelled, "Operation cancelled"):
            runner.check_cancelled()
        with self.assertRaisesRegex(backend.AppError, "cue number"):
            scene_backend.scene_output_name("bad", "Title")

    def test_decimal_cue_validation_guidance_in_both_languages(self):
        for language, message in [("ko", "소수점"), ("en", "decimal point")]:
            i18n.set_language(language)
            self.assertEqual(scene_backend.scene_output_name("007.50", "Title"), "bgm007.50_Title.mp3")
            with self.assertRaisesRegex(backend.AppError, message):
                scene_backend.scene_output_name(".5", "Title")

    def test_english_scene_selection_keeps_ids_and_bitrate(self):
        i18n.set_language("en")
        events = []
        runner = backend.ProcessRunner(lambda kind, payload: events.append((kind, payload)))
        best = backend.MediaFormat("best", "audio", raw={"abr": 192, "vcodec": "none"})
        info = backend.MediaInfo("https://example.com", "Title", 1, [best], [])
        self.assertIs(scene_backend._select_audio(info, runner), best)
        log = "\n".join(str(payload) for _, payload in events)
        self.assertIn("Auto-selected: audio-only ID best · 192 kbps", log)
        self.assertNotRegex(log, r"[가-힣]")

    def test_all_backend_korean_message_templates_have_translations(self):
        for filename in ("backend.py", "scene_backend.py"):
            tree = ast.parse((ROOT / filename).read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if isinstance(node, ast.Constant) and isinstance(node.value, str) and re.search(r"[가-힣]", node.value):
                    with self.subTest(filename=filename, line=node.lineno):
                        self.assertIn(node.value, i18n._english)

    def test_every_interface_text_is_translated(self):
        import scene_app, scene_editor, scene_script, scene_settings, scene_stage
        import scene_cue_panel
        import ui_translations  # noqa: F401 - registers the interface catalogue
        for path in sorted(ROOT.glob("*.py")):
            if path.name in {"i18n.py", "ui_translations.py"}:
                continue
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
                if not isinstance(node, ast.Call) or getattr(node.func, "id", getattr(node.func, "attr", "")) != "tr":
                    continue
                for text in ast.walk(node.args[0]):
                    if isinstance(text, ast.Constant) and isinstance(text.value, str) and re.search(r"[가-힣]", text.value):
                        with self.subTest(file=path.name, line=text.lineno):
                            self.assertIn(text.value, i18n._english)
        named = (*scene_app.MODES, scene_editor.CUT, scene_editor.MIX, scene_editor.LEVEL, *scene_editor.EFFECT_NAMES, scene_stage.LOCAL, scene_stage.WEB,
                 scene_cue_panel.NUMBERED, scene_cue_panel.SCRIPT, scene_app.LINK, scene_app.FILE,
                 *scene_script.ACTIONS.values(), *scene_settings.LABELS.values())
        for text in named:
            with self.subTest(text=text):
                self.assertIn(text, i18n._english)

    def test_no_message_is_written_without_translation(self):
        """Korean text passed straight to a widget or an exception stays Korean on English Windows."""
        for path in sorted(ROOT.glob("*.py")):
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
                if not isinstance(node, ast.Call) or getattr(node.func, "id", "") in {"tr", "frozenset"}:
                    continue
                for value in (*node.args, *(keyword.value for keyword in node.keywords)):
                    parts = value.values if isinstance(value, ast.JoinedStr) else [value]
                    for part in parts:
                        if isinstance(part, ast.Constant) and isinstance(part.value, str) and path.name != "ui_theme.py" and part.value != "Google 대본":
                            with self.subTest(file=path.name, line=value.lineno):
                                self.assertNotRegex(part.value, r"[가-힣]")

    def test_no_translation_is_left_without_its_message(self):
        import ui_translations  # noqa: F401 - registers the interface catalogue
        used = {node.value for path in ROOT.glob("*.py") if path.name not in {"i18n.py", "ui_translations.py"}
                for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
                if isinstance(node, ast.Constant) and isinstance(node.value, str)}
        self.assertEqual([text for text in i18n._english if text not in used], [])

    def test_every_symbol_is_in_the_bundled_font(self):
        """A system without another Korean or symbol font would show empty buttons."""
        from ui_theme import QFontMetrics, font, prepare_ui
        prepare_ui()
        metrics = QFontMetrics(font())
        for path in ROOT.glob("*.py"):
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
                if isinstance(node, ast.Constant) and isinstance(node.value, str):
                    missing = {char for char in node.value if ord(char) > 126 and char != "\u200b" and not metrics.inFontUcs4(ord(char))}
                    self.assertEqual(missing, set(), (path.name, node.lineno))

    def test_registered_translations_preserve_placeholder_names(self):
        formatter = string.Formatter()
        for korean, english in i18n._english.items():
            fields = lambda template: {field for _, field, _, _ in formatter.parse(template) if field is not None}
            with self.subTest(template=korean):
                self.assertEqual(fields(korean), fields(english))

    def test_unknown_messages_and_invalid_language(self):
        i18n.set_language("en")
        self.assertEqual(i18n.tr("Unchanged {value}", value="text"), "Unchanged text")
        with self.assertRaises(ValueError):
            i18n.set_language("fr")


if __name__ == "__main__":
    unittest.main()
