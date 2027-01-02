"""
Point cloud conversion engine supporting dual-format export:
- COPC 1.0 (.copc.laz) via native C++20 + CUDA/CPU + laz-perf 3.4.0 (default)
- Potree 2.x octree via native CUDA engine (with automatic exit-42 CPU PotreeConverter 2.1.5 fallback)
- Single-pass 'both' mode writing Potree 2.x and COPC 1.0 from one disk read & Morton sort

Also provides:
- Multi-file & folder input collection (merged or separate batch queue)
- Local NVMe --chunkdir isolation (keeps multi-GB temp chunks out of OneDrive / cloud drives)
- Zero-copy non-ASCII path resolution (8.3 short path -> NTFS hardlink -> directory junction -> copy fallback)
- Safe attribute filtering (avoids PotreeConverter 2.1.5 duplicate-position JSON bug)
- Thread-safe cancellation, output directory safety guard, and Potree/COPC integrity verification
"""

from __future__ import annotations

import ctypes
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Callable, Sequence

from .downloader import ensure_potree_converter
from .hardware import get_cuda_converter_path, select_copc_backend, select_potree_backend
from .logging_utils import get_logger

SUPPORTED_EXTENSIONS = {".las", ".laz"}
KNOWN_POTREE_OUTPUTS = {"metadata.json", "octree.bin", "hierarchy.bin", "log.txt"}
VALID_METHODS = {"poisson", "poisson_average", "random"}
VALID_ENCODINGS = {"UNCOMPRESSED", "BROTLI"}
VALID_FORMATS = {"copc", "potree", "both"}
DEFAULT_FORMAT = "copc"
CUDA_FALLBACK_EXIT_CODE = 42

ATTRIBUTE_PRESETS: dict[str, list[str] | None] = {
    "all": None,
    "rgb": ["rgb"],
    "rgb_intensity": ["rgb", "intensity"],
    "classification": ["rgb", "classification"],
}

logger = get_logger("converter")


def is_supported_file(file_path: str | Path) -> bool:
    """Check if the given file has a supported point cloud extension."""
    path = Path(file_path)
    return path.is_file() and path.suffix.lower() in SUPPORTED_EXTENSIONS


def collect_pointcloud_files(paths: Sequence[str | Path]) -> list[Path]:
    """Expand files and folders into a deduplicated sorted list of supported point clouds."""
    collected: list[Path] = []
    seen: set[Path] = set()
    for raw in paths:
        p = Path(raw).resolve()
        if p.is_file() and p.suffix.lower() in SUPPORTED_EXTENSIONS:
            if p not in seen:
                seen.add(p)
                collected.append(p)
        elif p.is_dir():
            for child in sorted(p.rglob("*")):
                if child.is_file() and child.suffix.lower() in SUPPORTED_EXTENSIONS:
                    rc = child.resolve()
                    if rc not in seen:
                        seen.add(rc)
                        collected.append(rc)
    return collected


def get_default_output_dir(
    input_path: str | Path | Sequence[str | Path],
    source_root: str | Path | None = None,
) -> Path:
    """
    Calculate default in-place Potree output directory:
    - Single file scan.las -> scan_potree
    - Dropped folder site_A/ -> site_A_potree (beside folder)
    - Multiple files [a.las, b.las] -> a_merged_potree (beside first file)
    """
    if source_root is not None:
        sr = Path(source_root).resolve()
        if sr.is_dir():
            return sr.parent / f"{sr.name}_potree"

    if isinstance(input_path, (str, Path)):
        p = Path(input_path).resolve()
        return p.parent / f"{p.stem}_potree"

    items = [Path(x).resolve() for x in input_path]
    if not items:
        raise ValueError("At least one input file is required.")
    first = items[0]
    if len(items) == 1:
        return first.parent / f"{first.stem}_potree"
    return first.parent / f"{first.stem}_merged_potree"


def _strip_copc_stem(p: Path) -> tuple[str, bool]:
    """Return (base_stem, is_already_copc) for a point cloud path."""
    name_low = p.name.lower()
    if name_low.endswith(".copc.laz"):
        return p.name[:-9], True
    return p.stem, False


def get_default_copc_path(
    input_path: str | Path | Sequence[str | Path],
    source_root: str | Path | None = None,
) -> Path:
    """
    Calculate default in-place COPC (.copc.laz) file path:
    - Folder site_A/ -> site_A.copc.laz (beside folder)
    - Single file scan.las -> scan.copc.laz
    - Single file scan.copc.laz -> scan_copc.copc.laz (never overwrite source file!)
    - Multiple files [a.las, b.las] -> a_merged.copc.laz (beside first file)
    """
    if source_root is not None:
        sr = Path(source_root).resolve()
        if sr.is_dir():
            return sr.parent / f"{sr.name}.copc.laz"

    if isinstance(input_path, (str, Path)):
        p = Path(input_path).resolve()
        base, is_copc = _strip_copc_stem(p)
        suffix = "_copc.copc.laz" if is_copc else ".copc.laz"
        return p.parent / f"{base}{suffix}"

    items = [Path(x).resolve() for x in input_path]
    if not items:
        raise ValueError("At least one input file is required.")
    first = items[0]
    if len(items) == 1:
        base, is_copc = _strip_copc_stem(first)
        suffix = "_copc.copc.laz" if is_copc else ".copc.laz"
        return first.parent / f"{base}{suffix}"
    base, _ = _strip_copc_stem(first)
    return first.parent / f"{base}_merged.copc.laz"


def _is_pure_ascii(text: str | Path) -> bool:
    """Check if path string contains only ASCII characters."""
    try:
        str(text).encode("ascii")
        return True
    except UnicodeEncodeError:
        return False


def _get_windows_short_path(path: Path) -> Path | None:
    """Query NTFS 8.3 short path on Windows (zero-copy ASCII alias when enabled on volume)."""
    if sys.platform != "win32":
        return None
    try:
        buf_size = ctypes.windll.kernel32.GetShortPathNameW(str(path), None, 0)
        if buf_size == 0:
            return None
        buf = ctypes.create_unicode_buffer(buf_size)
        written = ctypes.windll.kernel32.GetShortPathNameW(str(path), buf, buf_size)
        if written == 0:
            return None
        candidate = Path(buf.value)
        if _is_pure_ascii(candidate) and candidate.is_file():
            return candidate
    except Exception:
        return None
    return None


def _create_directory_junction(link_path: Path, target_dir: Path) -> bool:
    """Create an NTFS directory junction without requiring Administrator privileges."""
    if sys.platform != "win32":
        return False
    try:
        res = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(link_path), str(target_dir)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=subprocess.CREATE_NO_WINDOW,
            timeout=10,
        )
        return res.returncode == 0 and link_path.exists()
    except Exception:
        return False


def _remove_junction_safe(link_path: Path) -> None:
    """Remove an NTFS directory junction without touching files inside the target directory."""
    if not link_path.exists():
        return
    try:
        os.rmdir(str(link_path))
    except OSError:
        if sys.platform == "win32":
            subprocess.run(
                ["cmd", "/c", "rmdir", str(link_path)],
                capture_output=True,
                creationflags=subprocess.CREATE_NO_WINDOW,
                timeout=10,
            )


def _normalize_potree_attributes(attributes: Sequence[str] | None) -> list[str]:
    """
    Normalize requested attributes for PotreeConverter 2.1.5.
    IMPORTANT: PotreeConverter 2.1.5 implicitly prepends 'position'; passing 'position'
    explicitly duplicates it with [inf, inf, inf] bounds and corrupts metadata.json.
    """
    if not attributes:
        return []
    result: list[str] = []
    seen: set[str] = set()
    for raw in attributes:
        name = raw.strip()
        if not name:
            continue
        low = name.lower()
        if low == "position" or low in seen:
            continue
        seen.add(low)
        result.append(name)
    return result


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
        raise RuntimeError(
            f"Incomplete Potree output in '{output_dir}': missing or empty {', '.join(missing_or_empty)}"
        )

    metadata_path = output_dir / "metadata.json"
    try:
        json.loads(metadata_path.read_text(encoding="utf-8"))
    except Exception as e:
        raise RuntimeError(f"Invalid metadata.json in '{output_dir}': {e}") from e


def _validate_copc_output(copc_path: Path) -> dict[str, Any]:
    """Binary-validate COPC 1.0 (.copc.laz) header, CopcInfo VLR #0, and hierarchy EVLR."""
    if not copc_path.is_file():
        raise RuntimeError(f"COPC output file not found: {copc_path}")
    file_size = copc_path.stat().st_size
    if file_size < 375 + 54 + 160:
        raise RuntimeError(f"COPC output file is too small ({file_size} bytes): {copc_path}")

    with open(copc_path, "rb") as f:
        hdr = f.read(375)
        if len(hdr) != 375 or hdr[:4] != b"LASF":
            raise RuntimeError(f"Invalid LASF signature in COPC output: {copc_path}")

        ver_major, ver_minor = struct.unpack_from("<BB", hdr, 24)
        header_size, offset_to_data, num_vlrs = struct.unpack_from("<HII", hdr, 94)
        pdrf, rec_len = struct.unpack_from("<BH", hdr, 104)
        evlr_offset, num_evlrs, ext_pts = struct.unpack_from("<QIQ", hdr, 235)

        if (ver_major, ver_minor) != (1, 4) or header_size != 375:
            raise RuntimeError(f"Expected LAS 1.4 header (375 B), got {ver_major}.{ver_minor} ({header_size} B)")
        if (pdrf & 0x80) == 0 or (pdrf & 0x3F) not in (6, 7, 8):
            raise RuntimeError(f"Expected compressed LAS 1.4 format 6/7/8, got PDRF={pdrf}")
        if ext_pts == 0:
            raise RuntimeError("COPC output contains 0 points.")
        if num_vlrs < 2:
            raise RuntimeError(f"Expected at least 2 VLRs (copc + laszip), got {num_vlrs}")

        # VLR #0 MUST be copc info VLR (record_id=1, len=160)
        vlr0_hdr = f.read(54)
        if len(vlr0_hdr) != 54:
            raise RuntimeError("Truncated VLR #0 header in COPC output.")
        v0_uid = vlr0_hdr[2:18].split(b"\x00", 1)[0].decode("ascii", errors="ignore")
        v0_rec_id, v0_len = struct.unpack_from("<HH", vlr0_hdr, 18)
        if v0_uid != "copc" or v0_rec_id != 1 or v0_len != 160:
            raise RuntimeError(f"Invalid COPC VLR #0: user_id={v0_uid!r}, record_id={v0_rec_id}, len={v0_len}")

        info_raw = f.read(160)
        _cx, _cy, _cz, halfsize, spacing, root_off, root_sz = struct.unpack_from("<5d2Q", info_raw, 0)
        if halfsize <= 0 or spacing <= 0 or root_sz == 0 or root_off + root_sz > file_size:
            raise RuntimeError("Invalid CopcInfo bounds or root hierarchy offset/size.")

        if num_evlrs < 1 or evlr_offset == 0 or evlr_offset + 60 > file_size:
            raise RuntimeError("Missing or out-of-bounds COPC hierarchy EVLR.")
        f.seek(evlr_offset)
        evlr_hdr = f.read(60)
        ev_uid = evlr_hdr[2:18].split(b"\x00", 1)[0].decode("ascii", errors="ignore")
        ev_rec_id, ev_len = struct.unpack_from("<HQ", evlr_hdr, 18)
        if ev_uid != "copc" or ev_rec_id != 1000 or evlr_offset + 60 + ev_len > file_size:
            raise RuntimeError(f"Invalid COPC EVLR: user_id={ev_uid!r}, record_id={ev_rec_id}, len={ev_len}")
        if root_off != evlr_offset + 60:
            raise RuntimeError("CopcInfo root_hier_offset does not match EVLR payload start.")

    return {
        "points": int(ext_pts),
        "file_size": int(file_size),
        "point_format": int(pdrf & 0x3F),
        "record_length": int(rec_len),
        "offset_to_data": int(offset_to_data),
    }


def _prepare_ascii_input(
    src_file: Path,
    index: int,
    staging_dir: Path,
    junctions_out: list[Path],
    on_log: Callable[[str], None] | None = None,
) -> Path:
    """
    Obtain a pure-ASCII path for src_file while minimizing disk I/O:
    1. Already ASCII -> zero copy.
    2. Windows 8.3 short path -> zero copy.
    3. Same-volume NTFS hardlink -> zero copy.
    4. Cross-volume ASCII filename in non-ASCII folder -> NTFS directory junction -> zero copy.
    5. Fallback -> check free space and copy to local NVMe staging.
    """
    if _is_pure_ascii(src_file):
        return src_file

    short_p = _get_windows_short_path(src_file)
    if short_p is not None:
        if on_log:
            on_log(f"[Info] Zero-copy 8.3 short path resolved for '{src_file.name}'.")
        return short_p

    staged_input = staging_dir / f"input_{index}{src_file.suffix.lower()}"
    try:
        os.link(str(src_file), str(staged_input))
        if on_log:
            on_log(f"[Info] Zero-copy NTFS hardlink created for '{src_file.name}'.")
        return staged_input
    except Exception:
        pass

    if _is_pure_ascii(src_file.name):
        junc_dir = staging_dir / f"junc_{index}"
        if _create_directory_junction(junc_dir, src_file.parent):
            junctions_out.append(junc_dir)
            candidate = junc_dir / src_file.name
            if candidate.is_file() and _is_pure_ascii(candidate):
                if on_log:
                    on_log(f"[Info] Zero-copy directory junction created for '{src_file.name}'.")
                return candidate

    needed_bytes = src_file.stat().st_size
    free_bytes = shutil.disk_usage(staging_dir).free
    if free_bytes < int(needed_bytes * 1.15):
        raise OSError(
            f"Insufficient free space in '{staging_dir}' to stage '{src_file.name}' "
            f"(need ~{needed_bytes / (1024**3):.2f} GB, free {free_bytes / (1024**3):.2f} GB)."
        )
    if on_log:
        on_log(f"[Info] Copying '{src_file.name}' ({needed_bytes / (1024**2):.1f} MB) to local NVMe staging...")
    shutil.copyfile(str(src_file), str(staged_input))
    return staged_input


class ConversionTask:
    """Encapsulates single-file or merged multi-file COPC 1.0 / Potree 2.x conversion."""

    def __init__(
        self,
        input_file: str | Path | Sequence[str | Path],
        output_dir: str | Path | None = None,
        method: str = "poisson",
        encoding: str = "UNCOMPRESSED",
        extra_args: list[str] | None = None,
        attributes: Sequence[str] | None = None,
        compress_chunks: bool = False,
        engine: str = "auto",
        source_root: str | Path | None = None,
        output_format: str = DEFAULT_FORMAT,
        copc_output_path: str | Path | None = None,
    ):
        if isinstance(input_file, (str, Path)):
            raw_list = [Path(input_file).resolve()]
        else:
            raw_list = [Path(p).resolve() for p in input_file]

        if not raw_list:
            raise ValueError("At least one input file must be provided.")
        for p in raw_list:
            if not p.is_file():
                raise FileNotFoundError(f"Input file not found: {p}")

        fmt = (output_format or DEFAULT_FORMAT).lower()
        if fmt not in VALID_FORMATS:
            raise ValueError(f"Unsupported output format '{output_format}'. Expected one of {sorted(VALID_FORMATS)}")
        if method not in VALID_METHODS:
            raise ValueError(f"Unsupported sampling method '{method}'. Expected one of {sorted(VALID_METHODS)}")
        if encoding not in VALID_ENCODINGS:
            raise ValueError(f"Unsupported encoding '{encoding}'. Expected one of {sorted(VALID_ENCODINGS)}")

        self.input_files: list[Path] = raw_list
        self.input_file: Path = raw_list[0]
        self.output_format = fmt
        self.method = method
        self.encoding = encoding
        self.extra_args = list(extra_args) if extra_args else []
        self.attributes = _normalize_potree_attributes(attributes)
        self.compress_chunks = bool(compress_chunks)
        self.engine = engine
        self.process: subprocess.Popen | None = None
        self._is_cancelled = False
        self._lock = threading.Lock()

        # Resolve output paths per format
        if fmt == "copc":
            if copc_output_path:
                self.copc_output_path: Path | None = Path(copc_output_path).resolve()
            elif output_dir:
                cand = Path(output_dir).resolve()
                if cand.name.lower().endswith(".laz"):
                    self.copc_output_path = cand
                else:
                    default_name = get_default_copc_path(raw_list, source_root=source_root).name
                    self.copc_output_path = cand / default_name
            else:
                self.copc_output_path = get_default_copc_path(raw_list, source_root=source_root)
            self.output_dir = self.copc_output_path.parent
        elif fmt == "potree":
            self.output_dir = (
                Path(output_dir).resolve()
                if output_dir
                else get_default_output_dir(raw_list, source_root=source_root)
            )
            self.copc_output_path = None
        else:  # both
            self.output_dir = (
                Path(output_dir).resolve()
                if output_dir
                else get_default_output_dir(raw_list, source_root=source_root)
            )
            if copc_output_path:
                self.copc_output_path = Path(copc_output_path).resolve()
            else:
                self.copc_output_path = get_default_copc_path(raw_list, source_root=source_root)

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

    def _build_potree_cmd(
        self,
        exe_path: Path,
        actual_inputs: list[Path],
        actual_output: Path,
        chunk_dir: Path,
    ) -> list[str]:
        cmd = [
            str(exe_path),
            "-i",
            *[str(p) for p in actual_inputs],
            "-o",
            str(actual_output),
            "--chunkdir",
            str(chunk_dir),
            "-m",
            self.method,
            "--encoding",
            self.encoding,
        ]
        if self.attributes:
            cmd.append("--attributes")
            cmd.extend(self.attributes)
        if self.compress_chunks:
            cmd.append("--compress-chunks")
        if self.extra_args:
            cmd.extend(self.extra_args)
        return cmd

    def _build_native_cmd(
        self,
        exe_path: Path,
        fmt: str,
        actual_inputs: list[Path],
        actual_potree_dir: Path | None,
        actual_copc_file: Path | None,
        chunk_dir: Path,
        cpu_only: bool = False,
    ) -> list[str]:
        cmd = [
            str(exe_path),
            "-i",
            *[str(p) for p in actual_inputs],
            "--format",
            fmt,
            "--chunkdir",
            str(chunk_dir),
            "-m",
            self.method,
            "--encoding",
            self.encoding,
        ]
        if actual_potree_dir is not None:
            cmd.extend(["-o", str(actual_potree_dir)])
        if actual_copc_file is not None:
            cmd.extend(["--copc-out", str(actual_copc_file)])
        if fmt in ("potree", "both") and self.attributes:
            cmd.append("--attributes")
            cmd.extend(self.attributes)
        if cpu_only:
            cmd.append("--cpu-only")
        if self.extra_args:
            cmd.extend(self.extra_args)
        return cmd

    def _run_subprocess(
        self,
        cmd: list[str],
        on_progress: Callable[[int, str], None] | None,
        on_log: Callable[[str], None] | None,
    ) -> tuple[int | None, bool]:
        creationflags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
        with self._lock:
            if self._is_cancelled:
                return None, True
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
            "GPU SORTING": (25, 50),
            "INDEXING": (50, 70),
            "COPC COMPRESSING": (70, 95),
            "COPC WRITING": (95, 99),
            "MERGING": (70, 98),
        }
        current_stage = "COUNTING"

        try:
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
        finally:
            with self._lock:
                self.process = None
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

        with self._lock:
            cancelled = self._is_cancelled
        return return_code, cancelled

    def _result(
        self,
        success: bool,
        elapsed: float,
        error: str | None = None,
        metadata_path: Path | None = None,
        copc_path: Path | None = None,
        copc_info: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        preview_target: Path | None = None
        if success:
            preview_target = copc_path if self.output_format == "copc" else self.output_dir
        return {
            "success": success,
            "output_format": self.output_format,
            "output_dir": self.output_dir,
            "copc_path": copc_path,
            "metadata_path": metadata_path,
            "preview_target": preview_target,
            "copc_info": copc_info,
            "elapsed_seconds": elapsed,
            "error": error,
        }

    def run(
        self,
        on_progress: Callable[[int, str], None] | None = None,
        on_log: Callable[[str], None] | None = None,
    ) -> dict[str, Any]:
        """Execute conversion synchronously while streaming progress and logs."""
        start_time = time.time()
        staging_dir: Path | None = None
        chunk_dir: Path | None = None
        junctions: list[Path] = []

        try:
            with self._lock:
                if self._is_cancelled:
                    return self._result(False, time.time() - start_time, "Conversion was cancelled by user.")

            want_potree = self.output_format in ("potree", "both")
            want_copc = self.output_format in ("copc", "both")

            chunk_dir = Path(tempfile.mkdtemp(prefix="las2web_chunks_"))

            needs_potree_staging = want_potree and not _is_pure_ascii(self.output_dir)
            needs_copc_staging = want_copc and self.copc_output_path is not None and not _is_pure_ascii(self.copc_output_path)
            needs_any_input_staging = any(not _is_pure_ascii(p) for p in self.input_files)
            if needs_potree_staging or needs_copc_staging or needs_any_input_staging:
                staging_dir = Path(tempfile.mkdtemp(prefix="las2web_"))

            actual_inputs: list[Path] = []
            for idx, src in enumerate(self.input_files):
                if staging_dir is not None:
                    actual_inputs.append(_prepare_ascii_input(src, idx, staging_dir, junctions, on_log))
                else:
                    actual_inputs.append(src)

            actual_potree: Path | None = None
            if want_potree:
                actual_potree = (staging_dir / "output_potree") if (needs_potree_staging and staging_dir) else self.output_dir
                actual_potree.mkdir(parents=True, exist_ok=True)

            actual_copc: Path | None = None
            if want_copc and self.copc_output_path is not None:
                actual_copc = (staging_dir / "output.copc.laz") if (needs_copc_staging and staging_dir) else self.copc_output_path
                actual_copc.parent.mkdir(parents=True, exist_ok=True)

            if on_progress:
                on_progress(5, "Initializing converter engine...")

            return_code: int | None = None
            cancelled = False
            potree_done = False
            copc_done = False

            if self.output_format == "copc":
                backend, reason = select_copc_backend(self.engine)
                if on_log:
                    on_log(f"[Engine] {reason}")
                logger.info("Selected COPC backend=%s (%s)", backend, reason)
                native_exe = get_cuda_converter_path()
                assert native_exe is not None and actual_copc is not None
                cmd = self._build_native_cmd(
                    native_exe, "copc", actual_inputs, None, actual_copc, chunk_dir,
                    cpu_only=(backend == "cpu_native"),
                )
                return_code, cancelled = self._run_subprocess(cmd, on_progress, on_log)
                copc_done = (return_code == 0 and actual_copc.is_file())

            elif self.output_format == "potree":
                backend, reason = select_potree_backend(self.engine)
                if on_log:
                    on_log(f"[Engine] {reason}")
                logger.info("Selected Potree backend=%s (%s)", backend, reason)
                assert actual_potree is not None

                if backend == "cuda":
                    cuda_exe = get_cuda_converter_path()
                    if cuda_exe is not None:
                        if on_log:
                            on_log(f"Starting native CUDA engine ({cuda_exe.name})...")
                        cuda_cmd = self._build_native_cmd(
                            cuda_exe, "potree", actual_inputs, actual_potree, None, chunk_dir,
                        )
                        return_code, cancelled = self._run_subprocess(cuda_cmd, on_progress, on_log)
                        if not cancelled and return_code == CUDA_FALLBACK_EXIT_CODE:
                            if on_log:
                                on_log("[Info] CUDA engine requested CPU fallback; switching to PotreeConverter...")
                            backend = "cpu"
                    else:
                        backend = "cpu"

                if not cancelled and backend == "cpu":
                    converter_exe = ensure_potree_converter()
                    if on_log:
                        file_note = f"{len(actual_inputs)} files" if len(actual_inputs) > 1 else actual_inputs[0].name
                        on_log(f"Starting PotreeConverter engine ({file_note}, local NVMe chunks)...")
                    cmd = self._build_potree_cmd(converter_exe, actual_inputs, actual_potree, chunk_dir)
                    return_code, cancelled = self._run_subprocess(cmd, on_progress, on_log)

                potree_done = (return_code == 0 and (actual_potree / "metadata.json").is_file())

            else:  # both
                assert actual_potree is not None and actual_copc is not None
                native_exe = get_cuda_converter_path()
                if native_exe is None:
                    raise FileNotFoundError(
                        "Native COPC engine (Las2WebCudaConverter.exe) is missing; required for --format both."
                    )
                copc_backend, reason = select_copc_backend(self.engine)
                if on_log:
                    on_log(f"[Engine] Dual-format mode ({reason})")
                logger.info("Selected dual-format backend=%s encoding=%s", copc_backend, self.encoding)

                if self.encoding == "UNCOMPRESSED":
                    cmd = self._build_native_cmd(
                        native_exe, "both", actual_inputs, actual_potree, actual_copc, chunk_dir,
                        cpu_only=(copc_backend == "cpu_native"),
                    )
                    return_code, cancelled = self._run_subprocess(cmd, on_progress, on_log)
                    if not cancelled and return_code == 0:
                        potree_done = (actual_potree / "metadata.json").is_file()
                        copc_done = actual_copc.is_file()
                    elif not cancelled and return_code == CUDA_FALLBACK_EXIT_CODE:
                        if on_log:
                            on_log("[Info] Running split fallback (PotreeConverter + Native COPC)...")
                        cmd_c = self._build_native_cmd(
                            native_exe, "copc", actual_inputs, None, actual_copc, chunk_dir, cpu_only=True,
                        )
                        rc_c, cancelled = self._run_subprocess(cmd_c, on_progress, on_log)
                        copc_done = (rc_c == 0 and actual_copc.is_file())
                        if not cancelled and copc_done:
                            converter_exe = ensure_potree_converter()
                            cmd_p = self._build_potree_cmd(converter_exe, actual_inputs, actual_potree, chunk_dir)
                            return_code, cancelled = self._run_subprocess(cmd_p, on_progress, on_log)
                            potree_done = (return_code == 0 and (actual_potree / "metadata.json").is_file())
                        else:
                            return_code = rc_c
                else:
                    # BROTLI is Potree-only -> run COPC natively first, then PotreeConverter for BROTLI
                    if on_log:
                        on_log("[Info] BROTLI encoding applies to Potree only; running COPC pass then BROTLI Potree pass.")
                    cmd_c = self._build_native_cmd(
                        native_exe, "copc", actual_inputs, None, actual_copc, chunk_dir,
                        cpu_only=(copc_backend == "cpu_native"),
                    )
                    rc_c, cancelled = self._run_subprocess(cmd_c, on_progress, on_log)
                    copc_done = (rc_c == 0 and actual_copc.is_file())
                    if not cancelled and copc_done:
                        converter_exe = ensure_potree_converter()
                        cmd_p = self._build_potree_cmd(converter_exe, actual_inputs, actual_potree, chunk_dir)
                        return_code, cancelled = self._run_subprocess(cmd_p, on_progress, on_log)
                        potree_done = (return_code == 0 and (actual_potree / "metadata.json").is_file())
                    else:
                        return_code = rc_c

            elapsed = time.time() - start_time
            if cancelled:
                return self._result(False, elapsed, "Conversion was cancelled by user.")

            if (want_potree and not potree_done) or (want_copc and not copc_done):
                err_msg = f"Converter exited with code {return_code}. Expected output missing."
                logger.warning("Conversion failed: %s", err_msg)
                return self._result(False, elapsed, err_msg)

            final_metadata: Path | None = None
            if want_potree and actual_potree is not None:
                _validate_potree_outputs(actual_potree)
                if needs_potree_staging and staging_dir:
                    if on_log:
                        on_log("[Info] Finalizing Potree output files to destination...")
                    _validate_safe_output_dir(self.output_dir, actual_potree)
                    self.output_dir.mkdir(parents=True, exist_ok=True)
                    for item in actual_potree.iterdir():
                        dest = self.output_dir / item.name
                        if item.is_dir():
                            shutil.copytree(str(item), str(dest), dirs_exist_ok=True)
                        else:
                            shutil.copy2(str(item), str(dest))
                    _validate_potree_outputs(self.output_dir)
                final_metadata = self.output_dir / "metadata.json"

            final_copc: Path | None = None
            copc_info: dict[str, Any] | None = None
            if want_copc and actual_copc is not None and self.copc_output_path is not None:
                copc_info = _validate_copc_output(actual_copc)
                if needs_copc_staging and staging_dir:
                    if on_log:
                        on_log("[Info] Finalizing COPC file to destination...")
                    self.copc_output_path.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(str(actual_copc), str(self.copc_output_path))
                    copc_info = _validate_copc_output(self.copc_output_path)
                final_copc = self.copc_output_path
                total_in_bytes = sum(p.stat().st_size for p in self.input_files)
                copc_info["input_size"] = total_in_bytes
                if total_in_bytes > 0:
                    copc_info["ratio_pct"] = 100.0 * copc_info["file_size"] / total_in_bytes

            if on_progress:
                on_progress(100, "Conversion completed successfully!")
            return self._result(
                True,
                elapsed,
                error=None,
                metadata_path=final_metadata,
                copc_path=final_copc,
                copc_info=copc_info,
            )

        except Exception as e:
            elapsed = time.time() - start_time
            logger.exception("Conversion error for %s", self.input_files)
            return self._result(False, elapsed, str(e))
        finally:
            for junc in junctions:
                _remove_junction_safe(junc)
            for tmp_dir in (chunk_dir, staging_dir):
                if tmp_dir and tmp_dir.exists():
                    try:
                        shutil.rmtree(tmp_dir)
                    except Exception as cleanup_err:
                        logger.warning("Failed to remove temp directory '%s': %s", tmp_dir, cleanup_err)
                        if on_log:
                            on_log(f"[Warning] Failed to remove temp directory '{tmp_dir}': {cleanup_err}")
