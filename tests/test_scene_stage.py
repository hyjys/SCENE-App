"""Stage-workspace integration without external displays, network or user settings."""

from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

from support import QtCase
from PySide6.QtWidgets import QWidget

from i18n import set_language
from scene_library import TrackSettings
from scene_player import PcmPlayer
from scene_settings import DEFAULTS
import scene_stage as stage
from scene_stage import LOCAL, WEB

# Messages are asserted in Korean, whatever language the system displays.
set_language("ko")


def silent_projector():
    return Mock(running=False, path=None, held_black=False)


class StageWorkspaceTests(QtCase):
    def setUp(self):
        super().setUp()
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.folder = Path(self.temporary.name).resolve()
        self.settings = {**DEFAULTS, "audio_folder": "", "check_updates": False}
        self.errors = []
        self.projector = silent_projector()
        self.enterContext(patch.object(stage, "ProjectorController", return_value=self.projector))
        self.blackscreen_on = Mock()
        self.blackscreen_off = Mock()
        self.workspace = stage.StageWorkspace(self.settings, on_error=self.errors.append,
                                              blackscreen_on=self.blackscreen_on, blackscreen_off=self.blackscreen_off)
        self.addCleanup(self._close)

    def _close(self):
        self.workspace.close_workspace()
        self.workspace.deleteLater()
        self.assertEqual(self.errors, [])

    def sources(self):
        return self.workspace.left.source, self.workspace.right.source

    def test_each_side_can_independently_switch_local_and_web(self):
        self.assertEqual(self.sources(), (LOCAL, LOCAL))
        self.workspace.update_settings({**self.settings, "script_source": "web",
                                        "script_url": "https://docs.google.com/document/d/sample/edit"})
        self.assertEqual(self.sources(), (LOCAL, WEB))
        self.assertIn("sample", self.workspace.web_script.url.text())
        self.workspace.update_settings({**self.settings, "audio_source": "web"})
        self.assertEqual(self.sources(), (WEB, LOCAL))

    def test_transport_and_numeric_script_cues_reach_the_same_audio_panel(self):
        self.workspace.audio.deck.execute = Mock()
        for cue in (("fade_in", "2.5", None), ("volume", "2.5", 51), ("seek", "2.5", 12.25)):
            self.workspace.script.on_cue(*cue)
            self.workspace.audio.deck.execute.assert_called_with(*cue)

    def test_video_uses_same_per_track_volume_and_fade_settings(self):
        path = self.folder / "bgm3_영상.mp4"
        config = TrackSettings(default_volume=43, fade_in_seconds=4.5, fade_in_from=12, fade_in_to=75)
        self.workspace.audio.deck.settings = Mock(return_value=config)
        self.workspace.play_video(path)
        self.blackscreen_off.assert_called_once()
        self.projector.play.assert_called_once_with(path)
        self.projector.set_volume.assert_called_with(43)
        self.projector.running = True
        self.projector.path = path
        self.workspace.video_action("fade_in", path)
        self.projector.fade.assert_called_once_with(4.5, 12, 75)

    def test_blackscreen_stops_video_before_enabling_cover(self):
        order = []
        self.projector.stop.side_effect = lambda: order.append("stop_video")
        self.blackscreen_on.side_effect = lambda: order.append("blackout")
        self.workspace.blackscreen_on_button.click()
        self.assertEqual(order, ["stop_video", "blackout"])

    def test_switching_web_panel_to_local_disposes_hidden_browser_media(self):
        self.workspace.left.show_source(WEB)
        browser = self.workspace.web_audio.browser = Mock()
        self.workspace.left.switch.choose(LOCAL)
        browser.dispose.assert_called_once()
        self.assertIsNone(self.workspace.web_audio.browser)

    def test_google_import_downloads_text_off_thread_and_opens_local_annotations(self):
        class Response:
            headers = {"Content-Type": "text/plain; charset=utf-8"}

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

            def read(self, _limit):
                return "배우: 안녕!\n음악 시작".encode("utf-8")

        self.workspace.right.show_source(WEB)
        with patch.object(stage, "urlopen", return_value=Response()) as request, \
                patch.object(stage, "settings_path", return_value=self.folder / "settings.json"):
            self.workspace.import_google_script("https://docs.google.com/document/d/shared-id/edit")
            self.wait(lambda: self.workspace.script.document is not None)
        self.assertEqual(self.workspace.script.document.text, "배우: 안녕!\n음악 시작")
        self.assertEqual(self.workspace.script.document.path.parent, self.folder / "Google 대본")
        self.assertEqual(self.sources(), (LOCAL, LOCAL))
        self.assertEqual(request.call_count, 1)
        self.assertIn("/document/d/shared-id/export?format=txt", request.call_args.args[0].full_url)


class WebUrlTests(unittest.TestCase):
    def test_rejects_file_script_and_credentials_before_embedded_browser(self):
        for value in ("file:///C:/secret.txt", "javascript:alert(1)", "https://u:p@example.com", "not an address",
                      "http://[bad", "https://", "ftp://example.com"):
            with self.subTest(url=value), self.assertRaisesRegex(stage.AppError, "http"):
                stage.web_url(value)
        self.assertEqual(stage.web_url(" https://drive.google.com/drive/u/0/ "),
                         "https://drive.google.com/drive/u/0/")


class WebPanelTests(QtCase):
    def setUp(self):
        super().setUp()
        self.errors = []
        self.panel = stage.WebPanel("https://www.google.com/", self.errors.append)
        self.panel.show()
        self.addCleanup(self.panel.deleteLater)
        self.addCleanup(self.panel.close_page)

    @staticmethod
    def _browser(_parent=None):
        browser = Mock(widget=QWidget())
        browser.dispose.side_effect = browser.widget.deleteLater
        return browser

    def test_navigation_reuses_native_browser_for_google_pages(self):
        with patch.object(stage, "create_browser", side_effect=self._browser) as create:
            self.panel.load()
            browser = self.panel.browser
            browser.navigate.assert_called_once_with("https://www.google.com/")
            self.panel.url.setText("https://docs.google.com/")
            self.panel.load()
            create.assert_called_once_with(self.panel.host)
            browser.navigate.assert_called_with("https://docs.google.com/")
        self.assertEqual(self.errors, [])
        self.assertFalse(self.panel.placeholder.isVisible())

    def test_invalid_address_never_creates_browser(self):
        self.panel.url.setText("javascript:alert(1)")
        with patch.object(stage, "create_browser") as create:
            self.panel.load()
        create.assert_not_called()
        self.assertEqual(len(self.errors), 1)

    def test_missing_runtime_can_be_installed_and_retried(self):
        browser = self._browser()
        with patch.object(stage, "WINDOWS", True), \
                patch.object(stage, "create_browser", side_effect=[stage.AppError("WebView2 Runtime 필요"), browser]):
            self.panel.load()
            self.assertIsNone(self.panel.browser)
            self.assertTrue(self.panel.runtime_button.isVisible())
            self.assertTrue(self.panel.placeholder.isVisible())
            with patch.object(stage.webbrowser, "open") as external:
                self.panel.runtime_button.click()
            external.assert_called_once_with(stage.WEBVIEW2_DOWNLOAD_URL)
            self.panel.load()
        browser.navigate.assert_called_once_with("https://www.google.com/")
        self.assertFalse(self.panel.runtime_button.isVisible())
        self.assertEqual(len(self.errors), 1)

    def test_close_disposes_native_browser_once_and_blocks_later_navigation(self):
        with patch.object(stage, "create_browser", side_effect=self._browser) as create:
            self.panel.load()
            browser = self.panel.browser
            self.panel.close_page()
            self.panel.close_page()
            self.panel.load()
        self.assertIsNone(self.panel.browser)
        browser.dispose.assert_called_once()
        self.assertEqual(create.call_count, 1)

    def test_external_browser_remains_available_without_native_runtime(self):
        with patch.object(stage.webbrowser, "open") as external:
            self.panel.external()
        external.assert_called_once_with("https://www.google.com/")
        self.assertIsNone(self.panel.browser)

    def test_hidden_browser_is_disposed_and_can_be_reopened(self):
        with patch.object(stage, "create_browser", side_effect=self._browser) as create:
            self.panel.load()
            old_browser = self.panel.browser
            self.panel.suspend()
            old_browser.dispose.assert_called_once()
            self.assertIsNone(self.panel.browser)
            self.assertTrue(self.panel.placeholder.isVisible())
            self.panel.load()
            self.assertEqual(create.call_count, 2)
            self.assertIsNot(self.panel.browser, old_browser)
        self.assertEqual(self.errors, [])


class AppModeIntegrationTests(QtCase):
    def setUp(self):
        super().setUp()
        import scene_app
        self.module = scene_app
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.folder = Path(self.temporary.name).resolve()
        self.enterContext(patch.object(stage, "ProjectorController", side_effect=lambda *_args: silent_projector()))
        # show_dialogs=False deliberately bypasses all per-user settings I/O and
        # automatic update checks; no test touches the operator's configuration.
        self.app = scene_app.SceneApp(show_dialogs=False)
        self.addCleanup(self._close)

    def _close(self):
        self.app._show_dialogs = False
        self.app.shut_down()
        self.app.deleteLater()

    def test_switching_reuses_stage_and_retains_open_script_and_preparation_inputs(self):
        self.app.number_entry.setText("13.5")
        self.app.title_entry.setText("커튼콜")
        self.app.select_mode("무대 모드")
        self.assertEqual(self.app.app_mode, "무대 모드")
        self.assertIsNotNone(self.app.stage)
        self.assertIs(self.app._stack.currentWidget(), self.app.stage)
        path = self.folder / "대본.txt"
        path.write_text("배우 대사\n음악 시작", encoding="utf-8")
        self.app.stage.script.open_file(path)
        workspace = self.app.stage
        workspace.audio.deck.stop_all = Mock(wraps=workspace.audio.deck.stop_all)
        self.app.select_mode("준비 모드")
        workspace.audio.deck.stop_all.assert_called_once()
        workspace.projector.stop.assert_called_once()
        self.assertIs(self.app._stack.currentWidget(), self.app.preparation)
        self.assertEqual(self.app.number_entry.text(), "13.5")
        self.assertEqual(self.app.title_entry.text(), "커튼콜")
        self.app.select_mode("무대 모드")
        self.assertIs(self.app.stage, workspace)
        self.assertEqual(workspace.script.document.path, path.resolve())

    def test_leaving_stage_with_empty_or_only_selected_audio_does_not_raise(self):
        self.app.select_mode("무대 모드")
        self.assertEqual(self.app.stage.audio.deck.tracks, [])
        self.app.select_mode("준비 모드")
        self.assertEqual(self.app.app_mode, "준비 모드")
        self.app.select_mode("무대 모드")
        path = self.folder / "bgm1_idle.mp3"
        path.touch()
        audio = self.app.stage.audio.deck
        audio.tracks = [path]
        audio.selected = path
        self.assertIsNone(audio.transport.path)
        self.app.select_mode("준비 모드")
        self.assertEqual(self.app.app_mode, "준비 모드")

    def test_leaving_stage_disposes_both_web_browsers_and_keeps_urls(self):
        self.app.select_mode("무대 모드")
        browsers = [Mock(), Mock()]
        for panel, browser in zip((self.app.stage.web_audio, self.app.stage.web_script), browsers):
            panel.browser = browser
            panel.url.setText("https://drive.google.com/")
        self.app.select_mode("준비 모드")
        for panel, browser in zip((self.app.stage.web_audio, self.app.stage.web_script), browsers):
            browser.dispose.assert_called_once()
            self.assertIsNone(panel.browser)
            self.assertEqual(panel.url.text(), "https://drive.google.com/")

    def test_script_body_keeps_more_room_than_compact_cue_list(self):
        self.app.show()
        self.app.select_mode("무대 모드")
        self.app.showNormal()
        self.app.resize(1000, 700)
        self.settle()
        viewer = self.app.stage.script
        self.assertGreater(viewer.body.height(), viewer.cue_card.height())
        self.assertGreaterEqual(viewer.cue_list.viewport().height(), 40)

    def test_saving_settings_keeps_an_open_web_page(self):
        self.app.select_mode("무대 모드")
        workspace = self.app.stage
        workspace.right.show_source(WEB)
        workspace.web_script.url.setText("https://example.com/typed")
        workspace.web_script.browser = browser = Mock()
        workspace.update_settings({**self.app.settings, "default_volume": 35})
        browser.dispose.assert_not_called()
        self.assertEqual(workspace.web_script.url.text(), "https://example.com/typed")
        self.assertEqual(workspace.audio.deck.defaults.default_volume, 35)
        workspace.web_script.browser = None

    def test_edit_mode_follows_the_stage_folder_and_stage_sees_new_tags(self):
        cue = self.folder / "bgm1_오프닝.wav"
        cue.touch()
        self.app.select_mode("무대 모드")
        self.app.stage.audio.load_folder(self.folder)
        self.app.select_mode("편집 모드")
        editor = self.app.editor
        self.assertIs(self.app._stack.currentWidget(), editor)
        self.assertEqual(editor.tracks, [cue])
        editor.tag(editor.tracks, "sfx")
        self.app.select_mode("무대 모드")
        self.assertIs(self.app._stack.currentWidget(), self.app.stage)
        self.assertEqual(self.app.stage.audio.deck.category(cue), "sfx")
        self.app.select_mode("준비 모드")
        self.assertIs(self.app._stack.currentWidget(), self.app.preparation)

    def test_replacing_files_blocks_mode_change_and_closing_waits(self):
        self.app.select_mode("편집 모드")
        editor = self.app.editor
        release = threading.Event()
        editor.start(lambda _runner: release.wait(5), lambda _result: None, "시험", critical=True)
        self.app.select_mode("무대 모드")
        self.assertEqual(self.app.app_mode, "편집 모드")
        self.app.close()
        self.settle()
        self.assertFalse(self.app._closed)
        release.set()
        self.wait(lambda: self.app._closed)

    def test_unsaved_cut_is_confirmed_before_closing(self):
        self.app.select_mode("편집 모드")
        self.app._show_dialogs = True
        with patch.object(type(self.app.editor), "has_unsaved", True), patch.object(self.module, "ask", return_value=False) as ask:
            self.app.close()
            ask.assert_called_once()
            self.assertFalse(self.app._closed)
            ask.return_value = True
            self.app.close()
            self.assertTrue(self.app._closed)

    def test_running_preparation_or_update_download_blocks_mode_change(self):
        self.app._update_release = Mock()
        for flag in ("_busy", "_update_busy"):
            with self.subTest(flag=flag):
                setattr(self.app, flag, True)
                self.app.select_mode("무대 모드")
                self.assertEqual(self.app.app_mode, "준비 모드")
                self.assertIsNone(self.app.stage)
                self.assertEqual(self.app.mode_selector.value(), "준비 모드")
                setattr(self.app, flag, False)

    def test_version_check_does_not_keep_the_show_waiting(self):
        self.app._update_busy = True
        self.app.select_mode("무대 모드")
        self.assertEqual(self.app.app_mode, "무대 모드")
        self.app._update_busy = False

    def test_stage_keyboard_submit_cannot_start_download_or_update(self):
        self.app.select_mode("무대 모드")
        with patch.object(self.app, "_start_job") as download, \
                patch.object(self.module, "check_for_update") as update:
            self.app._begin()
            self.app._check_updates()
            self.app._update_action()
        download.assert_not_called()
        update.assert_not_called()

    def test_video_toggle_changes_preview_and_action_while_audio_remains_default(self):
        self.app.number_entry.setText("4")
        self.app.title_entry.setText("막간")
        self.assertFalse(self.app.video_toggle.isChecked())
        self.assertEqual(self.app.filename_label.text(), "bgm4_막간.mp3")
        self.app.video_toggle.click()
        self.assertEqual(self.app.filename_label.text(), "bgm4_막간.mp4")
        self.assertIn("MP4", self.app.action_button.text())
        self.app.video_toggle.click()
        self.assertEqual(self.app.filename_label.text(), "bgm4_막간.mp3")

    def test_settings_refresh_stage_defaults_without_writing_user_profile(self):
        self.app.select_mode("무대 모드")
        with patch.object(self.module, "save_settings") as save:
            self.app._open_settings()
            dialog = self.app._settings_dialog
            dialog.fields["default_volume"].setText("142")
            dialog.save()
            self.assertIn("0~100", dialog.message.text())
            dialog.fields["default_volume"].setText("42")
            dialog.fields["audio_source"].setCurrentText("web")
            dialog.save()
        save.assert_not_called()
        self.assertEqual(self.app.settings["default_volume"], 42)
        self.assertEqual(self.app.stage.audio.deck.defaults.default_volume, 42)
        self.assertEqual((self.app.stage.left.source, self.app.stage.right.source), (WEB, LOCAL))


if __name__ == "__main__":
    unittest.main()
