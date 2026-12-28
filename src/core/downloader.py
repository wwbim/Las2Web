"""
PotreeConverter binary dependency manager for Las2Web.
Detects, downloads, and extracts PotreeConverter 2.1.5 for Windows x64.
"""

import os
import sys
import hashlib
import shutil
import threading
import zipfile
import urllib.request
from pathlib import Path

from .logging_utils import get_logger

logger = get_logger("downloader")

POTREE_VERSION = "2.1.5"
POTREE_DOWNLOAD_URL = (
    f"https://github.com/potree/PotreeConverter/releases/download/{POTREE_VERSION}/"
    f"PotreeConverter_{POTREE_VERSION}_x64_windows.zip"
)
# Official SHA-256 digest from GitHub Releases API (potree/PotreeConverter tag 2.1.5)
POTREE_SHA256 = "a05bc3a936e41705649dc41b9ae4300ee5273ed23a3f1845e94690ca142e6248"
DOWNLOAD_TIMEOUT_SECONDS = 60
MAX_EXTRACTED_BYTES = 500 * 1024 * 1024  # 500 MiB zip-bomb guard

_download_lock = threading.Lock()


def get_base_dir() -> Path:
    """Get root directory of the application whether running from source or frozen binary."""
    if getattr(sys, "frozen", False):
        if hasattr(sys, "_MEIPASS"):
            return Path(sys._MEIPASS)
        return Path(sys.executable).parent
    return Path(__file__).resolve().parent.parent.parent


def get_download_base_dir() -> Path:
    """Get writable base directory for on-demand downloaded binaries."""
    if getattr(sys, "frozen", False):
        local_app_data = os.environ.get("LOCALAPPDATA")
        base = Path(local_app_data) if local_app_data else (Path.home() / "AppData" / "Local")
        return base / "Las2Web"
    return get_base_dir()


def get_converter_path() -> Path | None:
    """
    Search for PotreeConverter.exe in controlled local application directories only.
    Returns Path if found, else None.
    """
    base_dir = get_base_dir()
    exe_dir = Path(sys.executable).parent if getattr(sys, "frozen", False) else base_dir
    download_base = get_download_base_dir()
    candidate_paths = [
        base_dir / "bin" / "PotreeConverter" / "PotreeConverter.exe",
        base_dir / "bin" / "PotreeConverter.exe",
        exe_dir / "bin" / "PotreeConverter" / "PotreeConverter.exe",
        exe_dir / "bin" / "PotreeConverter.exe",
        exe_dir / "PotreeConverter.exe",
        download_base / "bin" / "PotreeConverter" / "PotreeConverter.exe",
    ]

    for p in candidate_paths:
        if p.is_file():
            return p

    return None


def _validate_zip_archive(zf: zipfile.ZipFile, dest_dir: Path) -> None:
    """Validate zip members against path traversal and excessive uncompressed size."""
    dest_resolved = dest_dir.resolve()
    total_size = 0
    for info in zf.infolist():
        member_target = (dest_resolved / info.filename).resolve()
        if not member_target.is_relative_to(dest_resolved):
            raise ValueError(f"Unsafe path in archive: {info.filename}")
        total_size += info.file_size
        if total_size > MAX_EXTRACTED_BYTES:
            raise ValueError(f"Archive exceeds maximum allowed extracted size ({MAX_EXTRACTED_BYTES} bytes).")


def download_potree_converter(progress_callback=None) -> Path:
    """
    Download, verify SHA-256, and atomically extract PotreeConverter to bin/PotreeConverter/.
    Optional progress_callback receives (percent: int, message: str).
    Returns absolute Path to PotreeConverter.exe upon success.
    """
    if sys.platform != "win32":
        raise RuntimeError("Automatic PotreeConverter download is only supported on Windows x64.")

    base_dir = get_download_base_dir()
    bin_dir = base_dir / "bin"
    potree_dir = bin_dir / "PotreeConverter"
    bin_dir.mkdir(parents=True, exist_ok=True)

    zip_path = bin_dir / f"PotreeConverter_{POTREE_VERSION}.zip"
    part_path = bin_dir / f"PotreeConverter_{POTREE_VERSION}.zip.part"
    temp_extract = bin_dir / "_temp_extract"
    backup_dir = bin_dir / "PotreeConverter.bak"

    headers = {"User-Agent": "Las2Web/1.0 (PotreeConverter-Downloader)"}
    req = urllib.request.Request(POTREE_DOWNLOAD_URL, headers=headers)

    if progress_callback:
        progress_callback(0, f"Connecting to {POTREE_DOWNLOAD_URL}...")

    hasher = hashlib.sha256()
    try:
        with urllib.request.urlopen(req, timeout=DOWNLOAD_TIMEOUT_SECONDS) as resp, open(part_path, "wb") as out_file:
            total_size = int(resp.headers.get("Content-Length", 0))
            downloaded = 0
            chunk_size = 64 * 1024

            while True:
                chunk = resp.read(chunk_size)
                if not chunk:
                    break
                out_file.write(chunk)
                hasher.update(chunk)
                downloaded += len(chunk)
                if total_size > 0 and progress_callback:
                    percent = int(downloaded * 100 / total_size)
                    mb_down = downloaded / (1024 * 1024)
                    mb_total = total_size / (1024 * 1024)
                    progress_callback(percent, f"Downloading: {mb_down:.1f} MB / {mb_total:.1f} MB ({percent}%)")

        actual_sha256 = hasher.hexdigest().lower()
        if actual_sha256 != POTREE_SHA256:
            raise ValueError(
                f"Downloaded archive checksum mismatch! Expected {POTREE_SHA256}, got {actual_sha256}"
            )

        os.replace(part_path, zip_path)

        if progress_callback:
            progress_callback(100, "Extracting PotreeConverter files...")

        if temp_extract.exists():
            shutil.rmtree(temp_extract, ignore_errors=True)
        temp_extract.mkdir(parents=True, exist_ok=True)

        with zipfile.ZipFile(zip_path, "r") as zf:
            _validate_zip_archive(zf, temp_extract)
            zf.extractall(temp_extract)

        # Locate PotreeConverter.exe inside extracted structure
        found_exe = None
        for root, _, files in os.walk(temp_extract):
            if "PotreeConverter.exe" in files:
                found_exe = Path(root) / "PotreeConverter.exe"
                break

        if not found_exe:
            raise FileNotFoundError("PotreeConverter.exe was not found inside downloaded archive.")

        exe_dir = found_exe.parent
        if backup_dir.exists():
            shutil.rmtree(backup_dir, ignore_errors=True)

        moved_old = False
        if potree_dir.exists():
            shutil.move(str(potree_dir), str(backup_dir))
            moved_old = True

        try:
            shutil.move(str(exe_dir), str(potree_dir))
        except Exception:
            if moved_old and backup_dir.exists() and not potree_dir.exists():
                shutil.move(str(backup_dir), str(potree_dir))
            raise
        else:
            if moved_old and backup_dir.exists():
                shutil.rmtree(backup_dir, ignore_errors=True)

        target_exe = potree_dir / "PotreeConverter.exe"
        if not target_exe.is_file():
            raise FileNotFoundError(f"Failed to set up PotreeConverter at {target_exe}")

        if progress_callback:
            progress_callback(100, f"PotreeConverter {POTREE_VERSION} ready.")

        return target_exe
    finally:
        for p in (part_path, zip_path):
            if p.exists():
                try:
                    p.unlink()
                except Exception as e:
                    logger.warning("Failed to delete temporary file '%s': %s", p, e)
        if temp_extract.exists():
            try:
                shutil.rmtree(temp_extract)
            except Exception as e:
                logger.warning("Failed to remove temp extract dir '%s': %s", temp_extract, e)


def ensure_potree_converter(progress_callback=None) -> Path:
    """Ensure PotreeConverter.exe is available; downloads safely if not present."""
    existing = get_converter_path()
    if existing:
        return existing
    with _download_lock:
        existing = get_converter_path()
        if existing:
            return existing
        return download_potree_converter(progress_callback)
