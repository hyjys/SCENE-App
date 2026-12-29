"""Both languages fit every mode at the smallest window, and nothing is cut off."""

from pathlib import Path
import unittest

from support import QtCase
from PySide6.QtWidgets import QLabel, QPushButton

from i18n import get_language, set_language
import scene_app as scene
import scene_editor
from ui_theme import LineLabel, NameLabel


class BilingualLayoutTests(QtCase):
    def setUp(self):
        super().setUp()
        self.addCleanup(set_language, get_language())

    def open(self, language, mode=scene.PREPARE, size=None):
        set_language(language)
        app = scene.SceneApp(show_dialogs=False)
        self.addCleanup(app.deleteLater)
        self.addCleanup(app.shut_down)
        app.show()
        app.select_mode(mode)
        app.showNormal()
        if size:
            app.resize(*size)
            self.settle()
            self.assertEqual((app.width(), app.height()), size)
        return app

    def assert_controls_fit(self, app, page):
        """Every shown button and label has room for its whole text, inside the window."""
        self.settle()
        for widget in page.findChildren(QPushButton) + page.findChildren(QLabel):
            if widget.isVisible() and not isinstance(widget, LineLabel):
                with self.subTest(text=widget.text()):
                    self.assert_inside(app, widget)
                    if widget.wordWrap() if isinstance(widget, QLabel) else False:
                        self.assertGreaterEqual(widget.height(), widget.heightForWidth(widget.width()) - 1)

    def test_english_scene_validation_modes_and_completion(self):
        app = self.open("en")
        self.assertEqual(app.action_button.text(), "Download + save MP3")
        app._begin()
        self.assertIn("cue number", app.status.text())
        app._mail.post("completed", Path("bgm1_Opening.mp3"))
        self.settle()
        self.assertEqual(app.status.text(), "Saved · bgm1_Opening.mp3")
        self.assertIn("Saved:", app.log.toPlainText())

    def test_window_fits_the_display_and_the_form_scrolls_below_a_fixed_header(self):
        for language in ("ko", "en"):
            with self.subTest(language=language):
                app = self.open(language)
                self.assertTrue(app.screen().availableGeometry().contains(app.geometry()))
                app.resize(600, 540)
                app.log_toggle.setChecked(True)
                self.settle()
                self.assertIsNone(app.stage)
                self.assertGreater(app.form.viewport().height(), 250)
                bar = app.form.verticalScrollBar()
                self.assertGreater(bar.maximum(), 0)
                self.assertEqual(app.form.horizontalScrollBar().maximum(), 0)
                before = app.mode_selector.pos()
                bar.setValue(bar.maximum())
                self.settle()
                self.assertEqual(app.mode_selector.pos(), before)
                self.assert_inside(app, app.log)

    def test_smallest_stage_shows_every_control_in_both_lists(self):
        for language in ("en", "ko"):
            with self.subTest(language=language):
                app = self.open(language, scene.STAGE, (1000, 620))
                app._handle_blackscreen_state("error", "no_secondary_monitor")
                stage = app.stage
                self.assertLessEqual(stage.layout().minimumSize().width(), 1000)
                for script in (False, True):
                    stage.audio.show_order(script)
                    self.assert_controls_fit(app, stage)
                    self.assertGreater((stage.audio.order if script else stage.audio.list).height(), 100)
                panel = stage.projector_panel
                corner = panel.mapTo(app, panel.rect().topLeft())
                self.assertGreaterEqual(corner.x(), app.width() // 2 - 5)
                self.assertGreater(corner.y(), app.height() * .6)
                self.assertGreater(stage.script.body.height(), 100)

    def test_smallest_editor_shows_every_control_of_every_tool(self):
        for language in ("ko", "en"):
            app = self.open(language, scene.EDIT, (1000, 620))
            editor = app.editor
            for tool in (scene_editor.MIX, scene_editor.LEVEL, scene_editor.CUT):
                with self.subTest(language=language, tool=tool):
                    editor.show_tool(tool)
                    self.assert_controls_fit(app, editor)
            for effect in scene_editor.EFFECT_NAMES:
                with self.subTest(language=language, effect=effect):
                    editor.cut.choose_effect(effect)
                    self.assert_controls_fit(app, editor)
                    self.assertGreater(editor.cut.view.height(), 80)
            self.assertLessEqual(app.minimumSizeHint().width(), 1000)

    def test_a_file_name_wraps_after_its_separators_and_loses_no_character(self):
        for name in ("bgm007.50_아주 긴 제목의 음원_리믹스.mp3", "x" * 90, "폴더 / " + "긴이름" * 20, ""):
            widget = NameLabel(name)
            for width in (40, 90, 200, 2000):
                lines = widget.lines(width)
                self.assertEqual("".join(lines).replace(" ", ""), name.replace(" ", ""))
                self.assertTrue(all(widget.fontMetrics().horizontalAdvance(line) <= width for line in lines), (name, width, lines))
                self.assertEqual(widget.heightForWidth(width), len(lines) * widget.fontMetrics().lineSpacing())
        self.assertEqual(len(NameLabel("bgm1_곡.mp3").lines(2000)), 1)


if __name__ == "__main__":
    unittest.main()
