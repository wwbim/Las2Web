import os
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import QApplication
from src.gui.i18n import i18n
from src.gui.main_window import ConversionWorker, MainWindow
from src.gui.theme import DARK_TOKENS, LIGHT_TOKENS, build_stylesheet, theme

ROOT = Path(__file__).resolve().parent.parent


def _luminance(hex_color: str) -> float:
    h = hex_color.lstrip("#")
    rgb = [int(h[i : i + 2], 16) / 255.0 for i in (0, 2, 4)]
    lin = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in rgb]
    return 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2]


def _contrast_ratio(fg: str, bg: str) -> float:
    l1, l2 = _luminance(fg), _luminance(bg)
    return (max(l1, l2) + 0.05) / (min(l1, l2) + 0.05)


class GuiAndThemeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        i18n.set_language("zh")
        theme.set_theme("light")
        self.app.setStyleSheet(build_stylesheet("light"))
        self.win = MainWindow()

    def tearDown(self):
        self.win.close()

    def test_zero_inline_stylesheets_in_gui_package(self):
        for rel in ("src/gui/drop_zone.py", "src/gui/main_window.py", "src/gui/i18n.py", "src/gui/icons.py"):
            content = (ROOT / rel).read_text(encoding="utf-8")
            self.assertNotIn("setStyleSheet(", content, rel)

    def test_wcag_aa_contrast_light_and_dark(self):
        for mode, tok in (("light", LIGHT_TOKENS), ("dark", DARK_TOKENS)):
            text_pairs = [
                (tok["text_primary"], tok["surface_canvas"]),
                (tok["text_primary"], tok["surface_header"]),
                (tok["text_primary"], tok["surface_card"]),
                (tok["text_secondary"], tok["surface_card"]),
                (tok["text_muted"], tok["surface_card"]),
                (tok["text_on_brand"], tok["brand_primary"]),
                (tok["text_on_brand"], tok["danger_primary"]),
                (tok["brand_accent"], tok["surface_card"]),
                (tok["success_fg"], tok["surface_card"]),
                (tok["warning_fg"], tok["surface_card"]),
                (tok["danger_fg"], tok["surface_card"]),
                (tok["danger_fg"], tok["danger_tint"]),
                (tok["console_fg"], tok["console_bg"]),
            ]
            for fg, bg in text_pairs:
                self.assertGreaterEqual(_contrast_ratio(fg, bg), 4.5, f"{mode} {fg} on {bg}")
            self.assertGreaterEqual(_contrast_ratio(tok["stroke_strong"], tok["surface_card"]), 3.0)

    def test_hover_error_state_and_language_persistence(self):
        self.assertIn('#dropZone[hover="true"]', build_stylesheet("light"))
        self.win.drop_zone._set_hover(True)
        self.assertTrue(self.win.drop_zone.property("hover"))
        self.win.drop_zone._set_hover(False)
        self.assertFalse(self.win.drop_zone.property("hover"))

        self.win.drop_zone._set_error(True)
        self.assertFalse(self.win.drop_zone.feedback_label.isHidden())
        self.win.drop_zone._set_error(False)

        self.win.current_output_dir = Path(r"C:\Data\scan_potree")
        self.win._render_output_dir()
        self.win.btn_cancel.setEnabled(False)
        self.win._on_worker_finished({"success": True, "elapsed_seconds": 2.5})
        self.assertTrue(self.win.btn_cancel.isEnabled())

        i18n.set_language("en")
        self.assertIn("Conversion Completed", self.win.label_status.text())
        self.assertIn("2.5s", self.win.label_status.text())
        self.assertIn("Output:", self.win.label_output_dir.text())
        self.assertEqual(
            [self.win.combo_method.itemData(i) for i in range(self.win.combo_method.count())],
            ["poisson", "poisson_average", "random"],
        )
        self.assertEqual(
            [self.win.combo_attributes.itemData(i) for i in range(self.win.combo_attributes.count())],
            ["all", "rgb", "rgb_intensity", "classification"],
        )
        self.assertEqual(
            [self.win.combo_multi_mode.itemData(i) for i in range(self.win.combo_multi_mode.count())],
            ["merge", "separate"],
        )

    def test_format_segment_default_copc_and_option_states(self):
        # Default format is COPC; Potree-only combos disabled
        self.assertEqual(self.win._selected_format(), "copc")
        self.assertFalse(self.win.combo_encoding.isEnabled())
        self.assertFalse(self.win.combo_attributes.isEnabled())
        self.assertTrue(self.win.combo_method.isEnabled())
        self.assertTrue(self.win.combo_multi_mode.isEnabled())

        # Switching to Potree or Both re-enables Potree options
        self.win.btn_fmt_potree.setChecked(True)
        self.win._sync_format_option_states()
        self.assertEqual(self.win._selected_format(), "potree")
        self.assertTrue(self.win.combo_encoding.isEnabled())
        self.assertTrue(self.win.combo_attributes.isEnabled())

        self.win.btn_fmt_both.setChecked(True)
        self.win._sync_format_option_states()
        self.assertEqual(self.win._selected_format(), "both")
        self.assertTrue(self.win.combo_encoding.isEnabled())
        self.assertTrue(self.win.combo_attributes.isEnabled())

        self.win.btn_fmt_copc.setChecked(True)
        self.win._sync_format_option_states()
        self.assertFalse(self.win.combo_encoding.isEnabled())
        self.assertFalse(self.win.combo_attributes.isEnabled())

    def test_worker_exception_and_close_event(self):
        class BoomTask:
            output_dir = Path("dummy")

            def run(self, on_progress=None, on_log=None):
                raise RuntimeError("boom")

        worker = ConversionWorker(BoomTask())
        captured = []
        worker.finished_result.connect(captured.append)
        worker.run()
        self.assertEqual(len(captured), 1)
        self.assertFalse(captured[0]["success"])
        self.assertIn("boom", captured[0]["error"])

        calls = []

        class DummyWorker:
            def isRunning(self):
                return True

            def cancel(self):
                calls.append("cancel")

            def wait(self, ms):
                calls.append(f"wait:{ms}")

        self.win.worker = DummyWorker()
        with patch("src.gui.main_window.stop_pointcloud_server") as mock_stop:
            self.win.close()
        self.assertEqual(calls, ["cancel", "wait:3000"])
        self.assertEqual(mock_stop.call_count, 1)


if __name__ == "__main__":
    unittest.main()
