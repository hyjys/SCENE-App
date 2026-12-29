"""Choosing a GPU encoder without depending on the computer that runs the tests."""

from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from support import FFMPEG  # Chooses Qt's invisible platform too.
import scene_gpu as gpu
from scene_gpu import AMD, INTEL, NVIDIA, Choice, Gpu


class EncoderChoiceTests(unittest.TestCase):
    def setUp(self):
        gpu.best_encoder.cache_clear()
        self.addCleanup(gpu.best_encoder.cache_clear)

    def candidates(self, found, *, windows=True, macos=False):
        with patch.multiple(gpu, WINDOWS=windows, MACOS=macos, _windows_gpus=lambda: found, _linux_gpus=lambda: found):
            return [(choice.encoder, choice.node) for choice in gpu.candidates()]

    def test_each_maker_gets_its_own_encoder_and_separate_cards_come_first(self):
        found = [Gpu(INTEL, "Iris"), Gpu(0x1414, "Basic"), Gpu(AMD, "Radeon"), Gpu(NVIDIA, "GeForce")]
        self.assertEqual(self.candidates(found), [("h264_nvenc", ""), ("h264_amf", ""), ("h264_qsv", "")])

    def test_linux_uses_the_render_device_of_each_card(self):
        found = [Gpu(INTEL, "Intel", "/dev/dri/renderD128"), Gpu(AMD, "AMD", "/dev/dri/renderD129")]
        self.assertEqual(self.candidates(found, windows=False)[:1], [("h264_vaapi", "/dev/dri/renderD129")])
        self.assertIn(("h264_vaapi", "/dev/dri/renderD128"), self.candidates(found, windows=False))

    def test_macos_uses_videotoolbox(self):
        self.assertEqual(self.candidates([], windows=False, macos=True), [("h264_videotoolbox", "")])

    def test_only_an_encoder_that_really_works_is_chosen_and_only_tried_once(self):
        choices = [Choice("h264_nvenc", "GeForce"), Choice("h264_qsv", "Iris")]
        with patch.object(gpu, "candidates", return_value=choices), patch.object(gpu, "works", side_effect=[False, True]) as works:
            self.assertEqual(gpu.best_encoder(), choices[1])
            self.assertEqual(gpu.best_encoder(), choices[1])
        self.assertEqual(works.call_count, 2)
        gpu.best_encoder.cache_clear()
        with patch.object(gpu, "candidates", return_value=choices), patch.object(gpu, "works", return_value=False):
            self.assertEqual(gpu.best_encoder(), Choice("libx264"))

    def test_a_system_without_adapter_information_uses_the_processor(self):
        with patch.multiple(gpu, WINDOWS=True, MACOS=False), patch.object(gpu, "_windows_gpus", side_effect=OSError("denied")):
            self.assertEqual(gpu.candidates(), [])

    def test_linux_adapters_are_read_from_the_kernel(self):
        with tempfile.TemporaryDirectory() as folder:
            for node, maker in (("renderD128", "0x8086\n"), ("renderD129", "0x1002\n"), ("renderD130", "broken")):
                device = Path(folder) / node / "device"
                device.mkdir(parents=True)
                (device / "vendor").write_text(maker, encoding="ascii")
            found = gpu._linux_gpus(Path(folder))
        self.assertEqual([(item.maker, item.node) for item in found if item.node],
                         [(INTEL, "/dev/dri/renderD128"), (AMD, "/dev/dri/renderD129")])

    def test_vaapi_uploads_frames_and_names_the_device_before_the_input(self):
        before, options = gpu.encoder_arguments("h264_vaapi", "veryslow", "/dev/dri/renderD129")
        self.assertEqual(before, ["-vaapi_device", "/dev/dri/renderD129"])
        self.assertTrue(options[options.index("-vf") + 1].endswith("format=nv12,hwupload"))
        self.assertNotIn("-pix_fmt", options)

    @unittest.skipUnless(FFMPEG.is_file(), "Bundled FFmpeg is required")
    def test_the_check_tells_a_working_encoder_from_a_missing_one(self):
        self.assertTrue(gpu.works(Choice("libx264")))
        self.assertFalse(gpu.works(Choice("h264_no_such_encoder")))


if __name__ == "__main__":
    unittest.main()
