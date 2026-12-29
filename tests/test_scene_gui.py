"""SCENE's one-step GUI workflow, validation and worker controls."""

from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch

from support import QtCase, touch_ffmpeg
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from backend import AppError
from i18n import get_language, set_language
import scene_app as scene
from ui_theme import font_report


class SceneGuiTests(QtCase):
    def setUp(self):
        super().setUp()
        self.addCleanup(set_language, get_language())
        set_language("ko")
        self.app = scene.SceneApp(show_dialogs=False)
        self.addCleanup(self.close_app)
        self.app.number_entry.setText("13")
        self.app.title_entry.setText("오프닝")

    def close_app(self):
        worker = self.app._worker
        self.app.shut_down()
        self.app.deleteLater()
        if worker is not None:
            worker.join(timeout=3)

    def wait_for_job(self):
        self.wait(lambda: not self.app._busy, 3)

    def choose_file(self, path):
        self.app._select_source(scene.FILE)
        self.app.file_entry.setText(str(path))

    def open_stage(self):
        self.app.select_mode(scene.STAGE)
        self.assertEqual(self.app.app_mode, scene.STAGE)
        return self.app.stage

    def test_preparation_has_no_blackscreen_or_projector_panel(self):
        self.assertEqual(self.app.app_mode, "준비 모드")
        self.assertIsNone(self.app.stage)

    def test_bundled_korean_font_is_used(self):
        self.assertEqual(font_report()["family"], "NanumGothic")
        self.assertEqual(self.app.title_entry.font().family(), "NanumGothic")

    def test_keyboard_source_switch_changes_action_and_respects_busy_state(self):
        self.app._switch_source()
        self.assertEqual(self.app.source_selector.value(), scene.FILE)
        self.assertIn("변환", self.app.action_button.text())
        self.app._busy = True
        self.app._switch_source()
        self.assertEqual(self.app.source_selector.value(), scene.FILE)
        self.app._busy = False

    def test_enter_in_a_field_starts_and_enter_on_a_button_presses_only_that_button(self):
        self.app.show()
        with patch.object(self.app, "_start_job") as start:
            self.app.url_entry.setText("https://example.com/audio")
            QTest.keyClick(self.app.url_entry, Qt.Key.Key_Return)
            start.assert_called_once()
            self.app.paste_button.setFocus()
            QApplication.clipboard().setText(" https://example.com/other ")
            QTest.keyClick(self.app.paste_button, Qt.Key.Key_Return)
            start.assert_called_once()
        self.assertEqual(self.app.url_entry.text(), "https://example.com/other")

    def test_preview_uses_number_and_title(self):
        self.assertEqual(self.app.filename_label.text(), "bgm13_오프닝.mp3")
        self.app.number_entry.setText("001")
        self.assertEqual(self.app.filename_label.text(), "bgm001_오프닝.mp3")
        self.app.number_entry.setText("007.50")
        self.assertEqual(self.app.filename_label.text(), "bgm007.50_오프닝.mp3")

    def test_sfx_tag_names_the_file_and_reaches_the_worker(self):
        self.app._select_category("sfx")
        self.assertEqual(self.app.filename_label.text(), "sfx13_오프닝.mp3")
        self.app.number_entry.setText("")
        self.assertIn("sfx번호", self.app.filename_label.text())
        self.app.number_entry.setText("13")
        self.app.url_entry.setText("https://example.com/audio")
        with patch.object(scene, "download_scene_audio", return_value=Path("sfx13_오프닝.mp3")) as download:
            self.app._begin()
            self.app._select_category("bgm")  # Later input belongs to the next file.
            self.wait_for_job()
        self.assertEqual(download.call_args.kwargs, {"category": "sfx"})

    def test_one_failing_event_does_not_stop_the_app_from_responding(self):
        with patch.object(self.app, "_handle_update_event", side_effect=RuntimeError("시험")):
            self.app._mail.post("update_progress", (1, 2))
            self.app._mail.post("status", "계속 동작")
            self.wait(lambda: self.app.status.text() == "계속 동작")
        self.assertEqual([str(error) for error in self.slot_errors], ["시험"])
        self.slot_errors.clear()

    def test_preparation_shortcuts_do_nothing_in_other_modes(self):
        self.app._select_source(scene.FILE)
        self.open_stage()
        self.app._switch_source()
        self.app._focus_url()
        self.assertEqual(self.app.source_selector.value(), scene.FILE)

    def test_stage_blackscreen_controls_follow_native_state(self):
        stage = self.open_stage()
        controller = Mock(running=False)
        controller.start.side_effect = lambda: setattr(controller, "running", True)
        self.app._blackscreen = controller
        self.assertTrue(stage.blackscreen_on_button.isEnabled())
        stage.blackscreen_on_button.click()
        controller.start.assert_called_once()
        self.app._turn_blackscreen_on()
        controller.start.assert_called_once()
        self.app._mail.post("blackscreen", ("on", r"\\.\DISPLAY2"))
        self.settle()
        self.assertIn("ON", stage.blackscreen_status.text())
        self.assertTrue(stage.blackscreen_off_button.isEnabled())
        stage.blackscreen_off_button.click()
        controller.stop.assert_called_once()
        self.app._mail.post("blackscreen", ("on", r"\\.\DISPLAY2"))
        self.settle()
        self.assertEqual(self.app._blackscreen_state, "stopping")
        self.assertFalse(stage.blackscreen_off_button.isEnabled())
        self.app._mail.post("blackscreen", ("off", ""))
        self.settle()
        self.assertIn("OFF", stage.blackscreen_status.text())
        self.assertTrue(stage.blackscreen_on_button.isEnabled())

    def test_blackscreen_reconnect_and_alt_f4_off_leave_app_open(self):
        stage = self.open_stage()
        audio_status = self.app.status.text()
        for state in ("on", "waiting", "on", "off"):
            self.app._mail.post("blackscreen", (state, r"\\.\DISPLAY2" if state == "on" else ""))
            self.settle()
        self.assertFalse(self.app._closing)
        self.assertEqual(self.app.status.text(), audio_status)
        self.assertFalse(stage.blackscreen_off_button.isEnabled())

    def test_blackscreen_startup_error_is_inline_and_allows_retry(self):
        stage = self.open_stage()
        self.app._mail.post("blackscreen", ("error", "no_secondary_monitor"))
        self.settle()
        self.assertIn("확장", stage.blackscreen_status.text())
        self.assertTrue(stage.blackscreen_on_button.isEnabled())
        self.assertFalse(stage.blackscreen_off_button.isEnabled())
        self.assertIsNone(self.app.last_error)
        self.assertIn("보조 모니터", self.app.log.toPlainText())

    def test_close_during_audio_cancellation_waits_and_stops_the_cover(self):
        self.app._blackscreen = Mock(running=True)
        release = threading.Event()
        self.app.url_entry.setText("https://example.com/audio")

        def operation(_url, _number, _title, runner, **_options):
            release.wait(5)
            runner.check_cancelled()

        with patch.object(scene, "download_scene_audio", side_effect=operation):
            self.app._begin()
            self.app.close()
            self.app._blackscreen.stop.assert_called_once()
            self.assertTrue(self.app._runner.cancelled)
            self.settle()
            self.assertEqual((self.app._closing, self.app._closed), (True, False))
            release.set()
            self.wait(lambda: self.app._closed)
        self.app._blackscreen.close.assert_called_once()

    def test_updates_download_on_windows_and_open_the_release_page_elsewhere(self):
        update = Mock(version="2.1", release_url="https://github.com/hyjys/SCENE-App/releases/tag/v2.1")
        self.app._handle_update_event("update_checked", update)
        self.assertIn("2.1", self.app.update_status.text())
        with patch.object(scene, "WINDOWS", True), patch.object(scene, "download_update", side_effect=AppError("시험")) as download:
            self.app._update_action()
            self.wait(lambda: not self.app._update_busy)
        download.assert_called_once()
        with patch.object(scene, "WINDOWS", False), patch.object(scene.QDesktopServices, "openUrl") as browser:
            self.app._update_action()
        self.assertEqual(browser.call_args.args[0].toString(), update.release_url)

    def test_missing_number_is_rejected_before_worker(self):
        self.app.number_entry.setText("")
        self.app.url_entry.setText("https://example.com/audio")
        with patch.object(scene, "download_scene_audio") as download:
            self.app._begin()
        download.assert_not_called()
        self.assertFalse(self.app._busy)
        self.assertIsNotNone(self.app.last_error)

    def test_invalid_link_is_rejected_before_worker(self):
        self.app.url_entry.setText("not a link")
        with patch.object(scene, "download_scene_audio") as download:
            self.app._begin()
        download.assert_not_called()
        self.assertFalse(self.app._busy)

    def test_link_one_action_calls_download_and_publishes_result(self):
        self.app.url_entry.setText("https://example.com/audio")
        result = Path("Downloads") / "bgm13_오프닝.mp3"
        with patch.object(scene, "download_scene_audio", return_value=result) as download:
            self.app._begin()
            self.wait_for_job()
        self.assertEqual(download.call_count, 1)
        self.assertEqual(download.call_args.args[:3], ("https://example.com/audio", "13", "오프닝"))
        self.assertEqual(self.app.last_output, result)
        self.assertIn("저장 완료", self.app.status.text())

    def test_file_conversion_does_not_require_yt_dlp(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            source = folder / "음원.wav"
            source.write_bytes(b"source")
            ffmpeg = touch_ffmpeg(folder)
            self.choose_file(source)
            result = folder / "bgm13_오프닝.mp3"
            with patch.object(scene, "ffmpeg_path", return_value=ffmpeg), patch.object(scene, "convert_scene_file", return_value=result) as convert, patch.object(scene, "download_scene_audio") as download:
                self.app._begin()
                self.wait_for_job()
            convert.assert_called_once()
            download.assert_not_called()
            self.assertEqual(convert.call_args.args[:3], (source.resolve(), "13", "오프닝"))
            self.assertEqual(self.app.last_output, result)

    def test_midi_preview_can_play_before_naming_and_releases_its_wav(self):
        self.app.number_entry.setText("")
        self.app.title_entry.setText("")
        self.app.video_toggle.setChecked(True)
        player = self.app._midi_player = Mock(path=None)
        player.open.side_effect = lambda path: setattr(player, "path", path)
        player.close.side_effect = lambda: setattr(player, "path", None)
        player.mode.return_value = "playing"

        def render(_source, destination, _runner):
            destination.write_bytes(b"preview")
            return destination

        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "방송.MIDI"
            source.touch()
            self.choose_file(source)
            self.assertFalse(self.app.video_toggle.isChecked())
            self.assertFalse(self.app.video_toggle.isEnabled())
            with patch.object(scene, "render_midi_preview", side_effect=render) as synthesize:
                self.app.midi_preview_button.click()
                self.wait_for_job()
            self.assertEqual(synthesize.call_args.args[0], source)
            self.assertIsNone(self.app.last_output)
            wav = player.path
            self.assertTrue(wav.is_file())
            player.play.assert_called_once()
            self.assertEqual(self.app.midi_preview_button.text(), "미리듣기 정지")
            self.app.file_entry.setText(str(source.with_name("다른.mid")))
            self.assertFalse(wav.parent.exists())
            self.assertIsNone(player.path)

    def test_midi_preview_that_ends_by_itself_is_cleaned_up(self):
        player = self.app._midi_player = Mock(path=Path("preview.wav"))
        player.close.side_effect = lambda: setattr(player, "path", None)
        player.mode.return_value = "stopped"
        self.app._midi_watch.start()
        self.wait(lambda: player.path is None)
        self.assertIn("마쳤습니다", self.app.status.text())
        self.assertFalse(self.app._midi_watch.isActive())

    def test_cancelled_preview_does_not_play_when_render_has_just_completed(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "preview.mid"
            source.touch()
            self.choose_file(source)
            with patch.object(scene, "render_midi_preview", side_effect=lambda _source, destination, _runner: destination), \
                    patch.object(self.app._midi_player, "open") as open_audio:
                self.app._toggle_midi_preview()
                work_dir = Path(self.app._midi_preview_dir.name)
                self.app._worker.join(timeout=1)
                self.assertFalse(self.app._worker.is_alive())
                self.app._toggle_midi_preview()
                self.wait_for_job()
                open_audio.assert_not_called()
                self.assertFalse(work_dir.exists())
                self.assertIn("취소", self.app.status.text())

    def test_busy_disables_form_and_rejects_duplicate_start(self):
        started = threading.Event()
        release = threading.Event()

        def operation(*_args, **_options):
            started.set()
            release.wait(2)
            return Path("bgm13_오프닝.mp3")

        self.app.url_entry.setText("https://example.com/audio")
        with patch.object(scene, "download_scene_audio", side_effect=operation) as download:
            self.app._begin()
            self.assertTrue(started.wait(1))
            for widget in (self.app.number_entry, self.app.title_entry, self.app.url_entry, self.app.file_entry, self.app.browse_button, self.app.action_button):
                self.assertFalse(widget.isEnabled())
            self.assertTrue(self.app.cancel_button.isEnabled())
            self.assertFalse(self.app.source_selector.isEnabled())
            self.app._begin()
            self.assertEqual(download.call_count, 1)
            release.set()
            self.wait_for_job()
        self.assertTrue(self.app.action_button.isEnabled())
        self.assertEqual(self.app.source_selector.value(), scene.LINK)

    def test_failed_worker_restores_controls_and_shows_log(self):
        self.app.url_entry.setText("https://example.com/audio")
        with patch.object(scene, "download_scene_audio", side_effect=AppError("시험 오류")):
            self.app._begin()
            self.wait_for_job()
        self.assertEqual(self.app.last_error, "시험 오류")
        self.assertTrue(self.app.log_toggle.isChecked())
        self.assertTrue(self.app.action_button.isEnabled())

    def test_cancel_is_delivered_to_runner_and_controls_recover(self):
        started = threading.Event()

        def operation(_url, _number, _title, runner, **_options):
            started.set()
            while not runner.cancelled:
                time.sleep(0.01)
            runner.check_cancelled()

        self.app.url_entry.setText("https://example.com/audio")
        with patch.object(scene, "download_scene_audio", side_effect=operation):
            self.app._begin()
            self.assertTrue(started.wait(1))
            self.app._request_cancel()
            self.wait_for_job()
        self.assertIn("취소", self.app.status.text())
        self.assertIsNone(self.app.last_output)
        self.assertTrue(self.app.action_button.isEnabled())


if __name__ == "__main__":
    unittest.main()
