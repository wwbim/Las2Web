import io
import struct
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from src.core.converter import (
    CUDA_FALLBACK_EXIT_CODE,
    DEFAULT_FORMAT,
    ConversionTask,
    _normalize_potree_attributes,
    _validate_copc_output,
    _validate_potree_outputs,
    _validate_safe_output_dir,
    collect_pointcloud_files,
    get_default_copc_path,
    get_default_output_dir,
)
from src.core.hardware import GpuInfo, select_copc_backend, select_potree_backend


def _write_minimal_valid_copc(path: Path, points: int = 10, pdrf: int = 7) -> None:
    """Create a minimal structurally valid COPC 1.0 binary header + VLRs + EVLR for validator tests."""
    vlr_total = (54 + 160) + (54 + 46)
    offset_to_data = 375 + vlr_total
    evlr_offset = offset_to_data + 16
    root_off = evlr_offset + 60
    root_sz = 32

    hdr = bytearray(375)
    hdr[0:4] = b"LASF"
    struct.pack_into("<BB", hdr, 24, 1, 4)
    struct.pack_into("<HII", hdr, 94, 375, offset_to_data, 2)
    struct.pack_into("<BH", hdr, 104, pdrf | 0x80, 36 if pdrf == 7 else 30)
    struct.pack_into("<QIQ", hdr, 235, evlr_offset, 1, points)

    vlr0_hdr = bytearray(54)
    vlr0_hdr[2:6] = b"copc"
    struct.pack_into("<HH", vlr0_hdr, 18, 1, 160)
    copc_info = struct.pack("<5d2Q2d11Q", 0.0, 0.0, 0.0, 10.0, 0.15, root_off, root_sz, 0.0, 1.0, *([0] * 11))

    vlr1_hdr = bytearray(54)
    vlr1_hdr[2:16] = b"laszip encoded"
    struct.pack_into("<HH", vlr1_hdr, 18, 22204, 46)
    vlr1_data = b"\x00" * 46

    evlr_hdr = bytearray(60)
    evlr_hdr[2:6] = b"copc"
    struct.pack_into("<HQ", evlr_hdr, 18, 1000, root_sz)
    hier = struct.pack("<4iq2i", 0, 0, 0, 0, offset_to_data + 8, 8, points)

    path.write_bytes(bytes(hdr + vlr0_hdr + copc_info + vlr1_hdr + vlr1_data + (b"\x00" * 16) + evlr_hdr + hier))


class ConverterTests(unittest.TestCase):
    def test_default_format_is_copc(self):
        self.assertEqual(DEFAULT_FORMAT, "copc")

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

            task = ConversionTask(src, output_dir=root / "中文输出_potree", output_format="potree")
            with patch("src.core.converter.ensure_potree_converter", return_value=Path("fake.exe")), \
                 patch("src.core.converter.tempfile.mkdtemp", side_effect=track_mkdtemp), \
                 patch("src.core.converter.subprocess.Popen", side_effect=OSError("spawn failed")):
                res = task.run()

            self.assertFalse(res["success"])
            self.assertIn("spawn failed", res["error"])
            self.assertGreaterEqual(len(created), 2)
            self.assertTrue(all(not p.exists() for p in created))

    def test_cancel_before_run_prevents_spawn(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            src = root / "scan.las"
            src.write_bytes(b"LASF")
            task = ConversionTask(src, output_dir=root / "out", output_format="potree")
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
            task = ConversionTask(src, output_dir=out, output_format="potree")
            with patch("src.core.converter.ensure_potree_converter", return_value=Path("fake.exe")), \
                 patch("src.core.converter.subprocess.Popen", return_value=FakeProc()):
                res = task.run(on_progress=lambda p, _m: pcts.append(p))

            self.assertTrue(res["success"])
            self.assertTrue(all(0 <= p <= 100 for p in pcts))
            self.assertEqual(pcts, sorted(pcts))

    def test_multi_file_collection_and_attribute_normalization(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            sub = root / "site_A"
            sub.mkdir()
            a = sub / "a.las"
            b = sub / "b.LAZ"
            c = sub / "readme.txt"
            a.write_bytes(b"LASF")
            b.write_bytes(b"LASF")
            c.write_text("ignore", encoding="utf-8")

            found = collect_pointcloud_files([sub, a])
            self.assertEqual(found, [a.resolve(), b.resolve()])
            self.assertEqual(get_default_output_dir(found, source_root=sub), root / "site_A_potree")
            self.assertEqual(get_default_output_dir(found), sub / "a_merged_potree")
            self.assertEqual(get_default_copc_path(found, source_root=sub), root / "site_A.copc.laz")
            self.assertEqual(get_default_copc_path(found), sub / "a_merged.copc.laz")

            # Must not overwrite an existing .copc.laz input in place
            src_copc = sub / "tower.copc.laz"
            src_copc.write_bytes(b"LASF")
            self.assertEqual(get_default_copc_path(src_copc), sub / "tower_copc.copc.laz")

        self.assertEqual(_normalize_potree_attributes(["position", "rgb", "RGB", "intensity"]), ["rgb", "intensity"])
        self.assertEqual(_normalize_potree_attributes(["position"]), [])

    def test_copc_validation_and_dispatch(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            src = root / "scan.las"
            src.write_bytes(b"LASF")
            copc_out = root / "scan.copc.laz"
            _write_minimal_valid_copc(copc_out, points=42, pdrf=7)
            info = _validate_copc_output(copc_out)
            self.assertEqual(info["points"], 42)
            self.assertEqual(info["point_format"], 7)

            # Corrupt COPC rejected
            bad = root / "bad.copc.laz"
            bad.write_bytes(b"NOT_LASF" * 100)
            with self.assertRaisesRegex(RuntimeError, "LASF"):
                _validate_copc_output(bad)

            seen_cmds: list[list[str]] = []

            class FakeProc:
                def __init__(self):
                    self.stdout = io.StringIO("COUNTING 100%\nCOPC COMPRESSING 50%\nCOPC WRITING 100%\n")

                def wait(self):
                    return 0

                def poll(self):
                    return 0

                def terminate(self):
                    pass

                def kill(self):
                    pass

            def fake_popen(cmd, *args, **kwargs):
                seen_cmds.append(cmd)
                return FakeProc()

            # No GPU -> native CPU fallback passes --cpu-only
            task = ConversionTask(src, output_format="copc", copc_output_path=copc_out, engine="auto")
            with patch("src.core.hardware.detect_nvidia_gpu", return_value=None), \
                 patch("src.core.hardware.get_cuda_converter_path", return_value=Path("Las2WebCudaConverter.exe")), \
                 patch("src.core.converter.get_cuda_converter_path", return_value=Path("Las2WebCudaConverter.exe")), \
                 patch("src.core.converter.subprocess.Popen", side_effect=fake_popen):
                backend, _ = select_copc_backend("auto")
                self.assertEqual(backend, "cpu_native")
                res = task.run()

            self.assertTrue(res["success"])
            self.assertEqual(res["output_format"], "copc")
            self.assertEqual(res["copc_path"], copc_out.resolve())
            self.assertEqual(res["preview_target"], copc_out.resolve())
            self.assertIn("--cpu-only", seen_cmds[0])
            self.assertIn("--format", seen_cmds[0])
            self.assertEqual(seen_cmds[0][seen_cmds[0].index("--format") + 1], "copc")

    def test_chunkdir_always_isolated_and_cuda_fallback_to_cpu(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            src = root / "scan.las"
            src.write_bytes(b"LASF")
            out = root / "out"
            out.mkdir()
            (out / "metadata.json").write_text('{"version":"2.0"}', encoding="utf-8")
            (out / "octree.bin").write_bytes(b"\x01")
            (out / "hierarchy.bin").write_bytes(b"\x01")

            seen_cmds: list[list[str]] = []

            class FakeProc:
                def __init__(self, rc: int):
                    self._rc = rc
                    self.stdout = io.StringIO("COUNTING 100%\n")

                def wait(self):
                    return self._rc

                def poll(self):
                    return self._rc

                def terminate(self):
                    pass

                def kill(self):
                    pass

            def fake_popen(cmd, *args, **kwargs):
                seen_cmds.append(cmd)
                if "Las2WebCudaConverter" in cmd[0]:
                    return FakeProc(CUDA_FALLBACK_EXIT_CODE)
                return FakeProc(0)

            fake_gpu = GpuInfo(name="NVIDIA RTX PRO 6000", vram_total_mib=98304, vram_free_mib=90000, driver_version="570.0")
            task = ConversionTask(
                src,
                output_dir=out,
                output_format="potree",
                attributes=["position", "rgb"],
                compress_chunks=True,
                engine="auto",
            )
            with patch("src.core.hardware.detect_nvidia_gpu", return_value=fake_gpu), \
                 patch("src.core.hardware.get_cuda_converter_path", return_value=Path("Las2WebCudaConverter.exe")), \
                 patch("src.core.converter.get_cuda_converter_path", return_value=Path("Las2WebCudaConverter.exe")), \
                 patch("src.core.converter.ensure_potree_converter", return_value=Path("PotreeConverter.exe")), \
                 patch("src.core.converter.subprocess.Popen", side_effect=fake_popen):
                backend, reason = select_potree_backend("auto")
                self.assertEqual(backend, "cuda")
                self.assertIn("RTX PRO 6000", reason)
                res = task.run()

            self.assertTrue(res["success"])
            self.assertEqual(len(seen_cmds), 2)
            for cmd in seen_cmds:
                self.assertIn("--chunkdir", cmd)
                self.assertIn("--attributes", cmd)
                attr_idx = cmd.index("--attributes")
                self.assertEqual(cmd[attr_idx + 1], "rgb")
                self.assertNotIn("position", cmd[attr_idx + 1 :])


if __name__ == "__main__":
    unittest.main()
