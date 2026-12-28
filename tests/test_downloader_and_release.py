import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

import build
from scripts import publish_release as pr
from src.core import downloader


class DownloaderBuildReleaseTests(unittest.TestCase):
    def test_no_path_fallback(self):
        missing = Path(tempfile.gettempdir()) / "las2web_definitely_missing_dir"
        with patch("src.core.downloader.shutil.which", return_value=r"C:\evil\PotreeConverter.exe"), \
             patch("src.core.downloader.get_base_dir", return_value=missing), \
             patch("src.core.downloader.get_download_base_dir", return_value=missing):
            self.assertIsNone(downloader.get_converter_path())

    def test_zip_traversal_and_checksum_mismatch(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            bad_zip = root / "bad.zip"
            with zipfile.ZipFile(bad_zip, "w") as zf:
                zf.writestr("../escape.txt", "evil")
            with zipfile.ZipFile(bad_zip, "r") as zf:
                with self.assertRaisesRegex(ValueError, "Unsafe path"):
                    downloader._validate_zip_archive(zf, root / "extract")

            class FakeResp:
                headers = {"Content-Length": "4"}

                def __init__(self):
                    self._sent = False

                def read(self, _n):
                    if self._sent:
                        return b""
                    self._sent = True
                    return b"fake"

                def __enter__(self):
                    return self

                def __exit__(self, *args):
                    pass

            with patch("src.core.downloader.get_download_base_dir", return_value=root), \
                 patch("src.core.downloader.urllib.request.urlopen", return_value=FakeResp()):
                with self.assertRaisesRegex(ValueError, "checksum mismatch"):
                    downloader.download_potree_converter()
            self.assertFalse((root / "bin" / f"PotreeConverter_{downloader.POTREE_VERSION}.zip.part").exists())

    def test_publish_release_helpers(self):
        self.assertEqual(pr.decode_credential_blob(b"ghp_1234567890abcdef"), "ghp_1234567890abcdef")
        self.assertEqual(pr.decode_credential_blob("ghp_abc".encode("utf-16-le")), "ghp_abc")
        pr.validate_inputs("v1.2611061940", "wwbim/Las2Web")
        with self.assertRaises(ValueError):
            pr.validate_inputs("v1", "wwbim/Las2Web/../../x")
        with self.assertRaises(ValueError):
            pr.validate_inputs("bad tag", "wwbim/Las2Web")

    def test_build_stage_and_clean_deploy(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            fake_bin = root / "pc_src"
            (fake_bin / "licenses").mkdir(parents=True)
            (fake_bin / "resources" / "page_template").mkdir(parents=True)
            (fake_bin / "PotreeConverter.exe").write_bytes(b"exe")
            (fake_bin / "laszip.dll").write_bytes(b"dll")
            (fake_bin / "licenses" / "license_laszip.txt").write_text("LGPL", encoding="utf-8")
            (fake_bin / "resources" / "page_template" / "index.html").write_text("unused", encoding="utf-8")

            staged = root / "pc_dst"
            build.stage_potree_converter(fake_bin, staged)
            self.assertTrue((staged / "PotreeConverter.exe").is_file())
            self.assertTrue((staged / "licenses" / "license_laszip.txt").is_file())
            self.assertFalse((staged / "resources").exists())

            src_app = root / "src_app"
            dst_app = root / "dst_app"
            src_app.mkdir()
            dst_app.mkdir()
            (src_app / "Las2Web.exe").write_bytes(b"new")
            (dst_app / "Las2Web.exe").write_bytes(b"old")
            (dst_app / "stale.dll").write_bytes(b"stale")
            build.deploy_clean_directory(src_app, dst_app)
            self.assertEqual((dst_app / "Las2Web.exe").read_bytes(), b"new")
            self.assertFalse((dst_app / "stale.dll").exists())


if __name__ == "__main__":
    unittest.main()
