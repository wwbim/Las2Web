import io
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from src.core.converter import ConversionTask, _validate_potree_outputs, _validate_safe_output_dir


class ConverterTests(unittest.TestCase):
    def test_refuses_to_overwrite_non_potree_directory(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            staged = root / "staged"
            staged.mkdir()
            (staged / "metadata.json").write_text("{}", encoding="utf-8")

            unsafe = root / "unsafe_out"
            unsafe.mkdir()
            keep = unsafe / "important_notes.txt"
            keep.write_text("do not delete", encoding="utf-8")

            with self.assertRaisesRegex(RuntimeError, "important_notes.txt"):
                _validate_safe_output_dir(unsafe, staged)
            self.assertEqual(keep.read_text(encoding="utf-8"), "do not delete")

    def test_allows_overwriting_potree_only_directory(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            staged = root / "staged"
            staged.mkdir()
            (staged / "metadata.json").write_text("{}", encoding="utf-8")

            safe = root / "safe_out"
            safe.mkdir()
            (safe / "metadata.json").write_text("{}", encoding="utf-8")
            (safe / "octree.bin").write_bytes(b"\x01")
            _validate_safe_output_dir(safe, staged)

    def test_popen_failure_caught_and_staging_cleaned(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            src = root / "中文测试.las"
            src.write_bytes(b"LASF")
            created: list[Path] = []
            orig_mkdtemp = tempfile.mkdtemp

            def track_mkdtemp(*args, **kwargs):
                p = orig_mkdtemp(*args, **kwargs)
                created.append(Path(p))
                return p

            task = ConversionTask(src, output_dir=root / "中文输出_potree")
            with patch("src.core.converter.ensure_potree_converter", return_value=Path("fake.exe")), \
                 patch("src.core.converter.tempfile.mkdtemp", side_effect=track_mkdtemp), \
                 patch("src.core.converter.subprocess.Popen", side_effect=OSError("spawn failed")):
                res = task.run()

            self.assertFalse(res["success"])
            self.assertIn("spawn failed", res["error"])
            self.assertEqual(len(created), 1)
            self.assertFalse(created[0].exists())

    def test_cancel_before_run_prevents_spawn(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            src = root / "scan.las"
            src.write_bytes(b"LASF")
            task = ConversionTask(src, output_dir=root / "out")
            task.cancel()
            with patch("src.core.converter.ensure_potree_converter", return_value=Path("fake.exe")), \
                 patch("src.core.converter.subprocess.Popen") as mock_popen:
                res = task.run()
            self.assertFalse(res["success"])
            self.assertIn("cancelled", res["error"].lower())
            self.assertEqual(mock_popen.call_count, 0)

    def test_output_integrity_and_progress_monotonic_clamp(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            out = root / "out"
            out.mkdir()
            (out / "metadata.json").write_text("{bad", encoding="utf-8")
            (out / "octree.bin").write_bytes(b"")
            with self.assertRaisesRegex(RuntimeError, "octree.bin"):
                _validate_potree_outputs(out)

            (out / "octree.bin").write_bytes(b"\x01")
            (out / "hierarchy.bin").write_bytes(b"\x01")
            with self.assertRaisesRegex(RuntimeError, "Invalid metadata.json"):
                _validate_potree_outputs(out)

            (out / "metadata.json").write_text('{"version":"2.0"}', encoding="utf-8")
            _validate_potree_outputs(out)

            src = root / "scan.las"
            src.write_bytes(b"LASF")

            class FakeProc:
                def __init__(self):
                    self.stdout = io.StringIO("COUNTING 50%\nCOUNTING 999%\nCOUNTING 10%\n")

                def wait(self):
                    return 0

                def poll(self):
                    return 0

                def terminate(self):
                    pass

                def kill(self):
                    pass

            pcts: list[int] = []
            task = ConversionTask(src, output_dir=out)
            with patch("src.core.converter.ensure_potree_converter", return_value=Path("fake.exe")), \
                 patch("src.core.converter.subprocess.Popen", return_value=FakeProc()):
                res = task.run(on_progress=lambda p, _m: pcts.append(p))

            self.assertTrue(res["success"])
            self.assertTrue(all(0 <= p <= 100 for p in pcts))
            self.assertEqual(pcts, sorted(pcts))


if __name__ == "__main__":
    unittest.main()
