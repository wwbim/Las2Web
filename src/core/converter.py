"""
Point cloud conversion engine wrapping PotreeConverter 2.x.
Provides in-place output path calculation, non-ASCII path virtualization,
subprocess management, and progress parsing.
"""

import os
import re
import json
import time
import shutil
import tempfile
import threading
import subprocess
from pathlib import Path
from typing import Callable, Any

from .downloader import ensure_potree_converter
from .logging_utils import get_logger

SUPPORTED_EXTENSIONS = {".las", ".laz"}
KNOWN_POTREE_OUTPUTS = {"metadata.json", "octree.bin", "hierarchy.bin", "log.txt"}
logger = get_logger("converter")


def _validate_safe_output_dir(target_dir: Path, staged_output: Path) -> None:
    """Refuse to overwrite a directory containing unrelated non-Potree files."""
    if not target_dir.exists():
        return
    if not target_dir.is_dir():
        raise NotADirectoryError(f"Output path exists and is not a directory: {target_dir}")

    allowed_names = KNOWN_POTREE_OUTPUTS | {item.name for item in staged_output.iterdir()}
    unexpected = sorted(item.name for item in target_dir.iterdir() if item.name not in allowed_names)
    if unexpected:
        preview = ", ".join(unexpected[:5])
        if len(unexpected) > 5:
            preview += f", ... (+{len(unexpected) - 5} more)"
        raise RuntimeError(
            f"Refusing to overwrite non-Potree files in existing output directory '{target_dir}': {preview}"
        )


def _validate_potree_outputs(output_dir: Path) -> None:
    """Verify core Potree 2.x output files exist, are non-empty, and metadata is valid JSON."""
    required = ("metadata.json", "octree.bin", "hierarchy.bin")
    missing_or_empty = []
    for name in required:
        p = output_dir / name
        if not p.is_file() or p.stat().st_size == 0:
            missing_or_empty.append(name)
    if missing_or_empty:
        raise RuntimeError(f"Incomplete Potree output in '{output_dir}': missing or empty {', '.join(missing_or_empty)}")

    metadata_path = output_dir / "metadata.json"
    try:
        json.loads(metadata_path.read_text(encoding="utf-8"))
    except Exception as e:
        raise RuntimeError(f"Invalid metadata.json in '{output_dir}': {e}") from e


def is_supported_file(file_path: str | Path) -> bool:
    """Check if the given file has a supported point cloud extension."""
    path = Path(file_path)
    return path.is_file() and path.suffix.lower() in SUPPORTED_EXTENSIONS


def get_default_output_dir(input_path: str | Path) -> Path:
    """
    Calculate default in-place output directory beside the source file:
    e.g., C:/data/scan.las -> C:/data/scan_potree
    """
    p = Path(input_path).resolve()
    return p.parent / f"{p.stem}_potree"


def _is_pure_ascii(text: str | Path) -> bool:
    """Check if path string contains only ASCII characters."""
    try:
        str(text).encode("ascii")
        return True
    except UnicodeEncodeError:
        return False


class ConversionTask:
    """Encapsulates a single conversion process with non-ASCII path support."""

    def __init__(
        self,
        input_file: str | Path,
        output_dir: str | Path | None = None,
        method: str = "poisson",
        encoding: str = "UNCOMPRESSED",
        extra_args: list[str] | None = None,
    ):
        self.input_file = Path(input_file).resolve()
        if not self.input_file.is_file():
            raise FileNotFoundError(f"Input file not found: {self.input_file}")

        self.output_dir = Path(output_dir).resolve() if output_dir else get_default_output_dir(self.input_file)
        self.method = method
        self.encoding = encoding
        self.extra_args = extra_args or []
        self.process: subprocess.Popen | None = None
        self._is_cancelled = False
        self._lock = threading.Lock()

    def cancel(self):
        """Cancel ongoing conversion subprocess safely."""
        with self._lock:
            self._is_cancelled = True
            proc = self.process
        if proc and proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=2)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass

    def run(
        self,
        on_progress: Callable[[int, str], None] | None = None,
        on_log: Callable[[str], None] | None = None,
    ) -> dict[str, Any]:
        """
        Execute conversion synchronously while streaming progress and logs.
        Handles non-ASCII paths transparently via temporary staging if needed.
        """
        start_time = time.time()
        staging_dir: Path | None = None

        try:
            converter_exe = ensure_potree_converter()

            # Check if paths need ASCII staging
            needs_staging = not (_is_pure_ascii(self.input_file) and _is_pure_ascii(self.output_dir))

            actual_input: Path = self.input_file
            actual_output: Path = self.output_dir

            if needs_staging:
                if on_log:
                    on_log("[Info] Non-ASCII characters detected in path. Preparing staging environment...")
                staging_dir = Path(tempfile.mkdtemp(prefix="las2web_"))

                staged_input = staging_dir / f"input{self.input_file.suffix}"
                staged_output = staging_dir / "output"

                # Try hardlink first (instant, 0 bytes disk cost)
                try:
                    os.link(str(self.input_file), str(staged_input))
                    if on_log:
                        on_log("[Info] Fast zero-copy link created for conversion.")
                except Exception:
                    if on_log:
                        on_log("[Info] Copying file to local staging buffer...")
                    shutil.copyfile(str(self.input_file), str(staged_input))

                actual_input = staged_input
                actual_output = staged_output

            actual_output.mkdir(parents=True, exist_ok=True)

            cmd = [
                str(converter_exe),
                str(actual_input),
                "-o",
                str(actual_output),
                "-m",
                self.method,
                "--encoding",
                self.encoding,
            ]
            if self.extra_args:
                cmd.extend(self.extra_args)

            if on_log:
                on_log(f"Starting PotreeConverter engine...")
            if on_progress:
                on_progress(5, "Initializing PotreeConverter...")

            creationflags = 0
            if os.name == "nt":
                creationflags = subprocess.CREATE_NO_WINDOW

            with self._lock:
                if self._is_cancelled:
                    return {
                        "success": False,
                        "output_dir": self.output_dir,
                        "metadata_path": None,
                        "elapsed_seconds": time.time() - start_time,
                        "error": "Conversion was cancelled by user.",
                    }
                proc = subprocess.Popen(
                    cmd,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    bufsize=1,
                    creationflags=creationflags,
                )
                self.process = proc

            progress = 5
            stage_weights = {
                "COUNTING": (5, 25),
                "CREATING CHUNKS": (25, 55),
                "INDEXING": (55, 90),
                "MERGING": (90, 98),
            }
            current_stage = "COUNTING"

            for raw_line in proc.stdout:
                with self._lock:
                    if self._is_cancelled:
                        break

                line = raw_line.strip()
                if not line:
                    continue

                if on_log:
                    on_log(line)

                upper_line = line.upper()
                for stage in stage_weights:
                    if stage in upper_line:
                        current_stage = stage
                        break

                pct_match = re.search(r"(\d{1,3})%", line)
                if pct_match:
                    pct = max(0, min(100, int(pct_match.group(1))))
                    start_p, end_p = stage_weights.get(current_stage, (10, 90))
                    computed = int(start_p + (end_p - start_p) * (pct / 100.0))
                    progress = max(progress, min(98, computed))
                else:
                    if progress < 95:
                        progress = min(95, progress + 1)

                if on_progress:
                    on_progress(progress, line)

            proc.wait()
            return_code = proc.poll()
            elapsed = time.time() - start_time

            with self._lock:
                cancelled = self._is_cancelled

            if cancelled:
                return {
                    "success": False,
                    "output_dir": self.output_dir,
                    "metadata_path": None,
                    "elapsed_seconds": elapsed,
                    "error": "Conversion was cancelled by user.",
                }

            staged_metadata = actual_output / "metadata.json"
            if return_code == 0 and staged_metadata.is_file():
                _validate_potree_outputs(actual_output)

                # If staging was used, safely copy Potree output files without deleting unrelated data
                if needs_staging and staging_dir:
                    if on_log:
                        on_log("[Info] Finalizing output files to destination...")
                    _validate_safe_output_dir(self.output_dir, actual_output)
                    self.output_dir.mkdir(parents=True, exist_ok=True)

                    for item in actual_output.iterdir():
                        dest = self.output_dir / item.name
                        if item.is_dir():
                            shutil.copytree(str(item), str(dest), dirs_exist_ok=True)
                        else:
                            shutil.copy2(str(item), str(dest))
                    _validate_potree_outputs(self.output_dir)

                final_metadata = self.output_dir / "metadata.json"
                if on_progress:
                    on_progress(100, "Conversion completed successfully!")
                return {
                    "success": True,
                    "output_dir": self.output_dir,
                    "metadata_path": final_metadata,
                    "elapsed_seconds": elapsed,
                    "error": None,
                }
            else:
                err_msg = f"PotreeConverter exited with code {return_code}. metadata.json not found."
                logger.warning("Conversion failed: %s", err_msg)
                return {
                    "success": False,
                    "output_dir": self.output_dir,
                    "metadata_path": None,
                    "elapsed_seconds": elapsed,
                    "error": err_msg,
                }

        except Exception as e:
            elapsed = time.time() - start_time
            logger.exception("Conversion error for %s", self.input_file)
            return {
                "success": False,
                "output_dir": self.output_dir,
                "metadata_path": None,
                "elapsed_seconds": elapsed,
                "error": str(e),
            }
        finally:
            with self._lock:
                proc = self.process
                self.process = None
            if proc:
                if proc.poll() is None:
                    try:
                        proc.terminate()
                        proc.wait(timeout=2)
                    except Exception:
                        try:
                            proc.kill()
                            proc.wait(timeout=2)
                        except Exception:
                            pass
                if proc.stdout:
                    try:
                        proc.stdout.close()
                    except Exception:
                        pass
            # Clean up staging directory
            if staging_dir and staging_dir.exists():
                try:
                    shutil.rmtree(staging_dir)
                except Exception as cleanup_err:
                    logger.warning("Failed to remove staging directory '%s': %s", staging_dir, cleanup_err)
                    if on_log:
                        on_log(f"[Warning] Failed to remove staging directory '{staging_dir}': {cleanup_err}")
