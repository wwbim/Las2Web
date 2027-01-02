"""
Dynamic hardware & backend capability detection for Las2Web.
Never hardcodes specific GPU models: queries NVIDIA GPUs dynamically via nvidia-smi
(supporting GeForce RTX, RTX PRO / Ada / Blackwell workstation cards, etc.)
with zero PyTorch/CUDA runtime dependency in the Python frontend.
"""

from __future__ import annotations

import os
import subprocess
import sys
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from .downloader import get_base_dir, get_download_base_dir


@dataclass(frozen=True)
class GpuInfo:
    name: str
    vram_total_mib: int
    vram_free_mib: int
    driver_version: str


@lru_cache(maxsize=1)
def detect_nvidia_gpu() -> GpuInfo | None:
    """Probe the primary NVIDIA GPU dynamically via nvidia-smi (zero Python GPU deps)."""
    creationflags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    try:
        res = subprocess.run(
            [
                "nvidia-smi",
                "--query-gpu=name,memory.total,memory.free,driver_version",
                "--format=csv,noheader,nounits",
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=5,
            creationflags=creationflags,
        )
        if res.returncode != 0 or not res.stdout.strip():
            return None
        first_line = res.stdout.strip().splitlines()[0]
        parts = [p.strip() for p in first_line.split(",")]
        if len(parts) < 4:
            return None
        return GpuInfo(
            name=parts[0],
            vram_total_mib=int(float(parts[1])),
            vram_free_mib=int(float(parts[2])),
            driver_version=parts[3],
        )
    except Exception:
        return None


def get_cuda_converter_path() -> Path | None:
    """Locate optional compiled native C++20 + CUDA/COPC converter executable."""
    base_dir = get_base_dir()
    exe_dir = Path(sys.executable).parent if getattr(sys, "frozen", False) else base_dir
    download_base = get_download_base_dir()
    candidates = [
        base_dir / "bin" / "Las2WebCudaConverter" / "Las2WebCudaConverter.exe",
        base_dir / "bin" / "Las2WebCudaConverter.exe",
        exe_dir / "bin" / "Las2WebCudaConverter" / "Las2WebCudaConverter.exe",
        exe_dir / "bin" / "Las2WebCudaConverter.exe",
        download_base / "bin" / "Las2WebCudaConverter" / "Las2WebCudaConverter.exe",
    ]
    for p in candidates:
        if p.is_file():
            return p
    return None


def select_potree_backend(engine_preference: str = "auto") -> tuple[str, str]:
    """
    Choose active Potree conversion backend ('cuda' or 'cpu') with a human-readable reason.
    Never hardcodes GPU model names; validates both GPU presence and compiled CUDA binary.
    """
    pref = (engine_preference or "auto").lower()
    if pref not in ("auto", "cuda", "cpu"):
        raise ValueError(f"Unsupported engine preference: {engine_preference}")

    if pref == "cpu":
        return "cpu", "CPU engine explicitly selected (PotreeConverter 2.1.5)"

    gpu = detect_nvidia_gpu()
    cuda_exe = get_cuda_converter_path()
    if gpu and cuda_exe:
        return "cuda", f"Native CUDA engine ready ({gpu.name}, {gpu.vram_total_mib // 1024} GB VRAM)"

    if pref == "cuda":
        if not gpu:
            return "cpu", "No NVIDIA GPU detected; falling back to PotreeConverter CPU"
        return "cpu", f"{gpu.name} detected, but native Las2WebCudaConverter.exe is not compiled yet; falling back to CPU"

    if gpu:
        return "cpu", f"PotreeConverter CPU ({os.cpu_count() or 1}T) • {gpu.name} detected (CUDA binary pending build)"
    return "cpu", f"PotreeConverter CPU ({os.cpu_count() or 1}T)"


def select_copc_backend(engine_preference: str = "auto") -> tuple[str, str]:
    """
    Choose active COPC (.copc.laz) conversion backend ('cuda' or 'cpu_native').
    Uses native Las2WebCudaConverter.exe with GPU acceleration when available,
    or its built-in multi-threaded C++20 CPU Morton engine otherwise.
    """
    pref = (engine_preference or "auto").lower()
    if pref not in ("auto", "cuda", "cpu"):
        raise ValueError(f"Unsupported engine preference: {engine_preference}")

    native_exe = get_cuda_converter_path()
    if native_exe is None:
        raise FileNotFoundError(
            "Native COPC engine (Las2WebCudaConverter.exe) is missing. "
            "Build native/cuda_potree or install the full Las2Web release package."
        )

    gpu = detect_nvidia_gpu()
    threads = os.cpu_count() or 1
    if pref == "cpu":
        return "cpu_native", f"Native COPC CPU engine explicitly selected ({threads}T)"

    if gpu:
        return "cuda", f"Native COPC CUDA engine ready ({gpu.name}, {gpu.vram_total_mib // 1024} GB VRAM)"

    if pref == "cuda":
        return "cpu_native", f"No NVIDIA GPU detected; using native COPC CPU engine ({threads}T)"
    return "cpu_native", f"Native COPC CPU engine ({threads}T)"


def format_hardware_badge(lang: str = "zh") -> str:
    """Short status badge string for the GUI console header."""
    threads = os.cpu_count() or 1
    gpu = detect_nvidia_gpu()
    cuda_exe = get_cuda_converter_path()
    if gpu and cuda_exe:
        vram_gb = round(gpu.vram_total_mib / 1024)
        return f"CUDA GPU: {gpu.name} ({vram_gb} GB)"
    if cuda_exe:
        return f"Native CPU ({threads}T) • COPC/Potree"
    if gpu:
        short_gpu = gpu.name.replace("NVIDIA GeForce ", "").replace("NVIDIA ", "")
        if lang == "zh":
            return f"CPU ({threads}T) • 检测到 {short_gpu}"
        return f"CPU ({threads}T) • {short_gpu} detected"
    return f"PotreeConverter CPU ({threads}T)"
