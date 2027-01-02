"""
Automated Build & Packaging Pipeline for Las2Web.
Performs 100% of compilation, asset collection, and PyInstaller bundling inside
Windows %TEMP% to prevent Google Drive I/O sync locks and conflicts.
Outputs a standalone portable folder and ZIP archive to Deliverables/.
"""

import os
import sys
import shutil
import zipfile
import tempfile
import subprocess
from pathlib import Path

# Ensure stdout handles UTF-8 gracefully on Windows console
if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

# Paths
PROJECT_ROOT = Path(__file__).resolve().parent
DELIVERABLES_DIR = PROJECT_ROOT / "Deliverables"
PYINSTALLER_TIMEOUT_SECONDS = 300

# VC++ Runtime DLLs to guarantee zero-dependency on target client machines
VC_RUNTIME_DLLS = [
    "msvcp140.dll",
    "msvcp140_1.dll",
    "msvcp140_2.dll",
    "msvcp140_atomic_wait.dll",
    "vcruntime140.dll",
    "vcruntime140_1.dll",
    "vcomp140.dll",
]


def _find_vc_runtime_dirs() -> list[Path]:
    """Locate official Visual Studio Redistributable CRT directories first, then System32."""
    dirs: list[Path] = []
    for env_key in ("ProgramFiles", "ProgramFiles(x86)"):
        pf = os.environ.get(env_key)
        if not pf:
            continue
        vs_root = Path(pf) / "Microsoft Visual Studio"
        if vs_root.is_dir():
            for crt in sorted(vs_root.rglob("Microsoft.VC*.CRT"), reverse=True):
                if crt.is_dir() and "x64" in str(crt).lower():
                    dirs.append(crt)

    sys_root = Path(os.environ.get("SystemRoot", "C:/Windows"))
    sys32 = sys_root / "System32"
    if sys32.is_dir():
        dirs.append(sys32)
    return dirs


def ensure_vc_runtimes_in_dir(target_dir: Path):
    """Copy missing VC++ runtime DLLs preferring official VS Redist over System32."""
    search_dirs = _find_vc_runtime_dirs()
    for dll in VC_RUNTIME_DLLS:
        dst = target_dir / dll
        if dst.is_file():
            continue
        for src_dir in search_dirs:
            src = src_dir / dll
            if src.is_file():
                shutil.copy2(str(src), str(dst))
                print(f"    + {dll} (from {src_dir})")
                break


def stage_potree_converter(src_dir: Path, dst_dir: Path) -> None:
    """
    Stage only runtime binaries, DLLs, and licenses for PotreeConverter.
    Intentionally excludes unused resources/page_template/ (~47.45 MiB, 401 files).
    """
    dst_dir.mkdir(parents=True, exist_ok=True)
    for item in src_dir.iterdir():
        if item.is_file():
            shutil.copy2(str(item), str(dst_dir / item.name))

    licenses_src = src_dir / "licenses"
    if licenses_src.is_dir():
        shutil.copytree(str(licenses_src), str(dst_dir / "licenses"), dirs_exist_ok=True)


def deploy_clean_directory(src_dir: Path, dst_dir: Path) -> None:
    """Deploy build output to dst_dir while pruning stale files from prior builds."""
    dst_dir.mkdir(parents=True, exist_ok=True)
    expected_rel = set()

    for root, dirs, files in os.walk(src_dir):
        rel_root = Path(root).relative_to(src_dir)
        target_root = dst_dir / rel_root
        target_root.mkdir(parents=True, exist_ok=True)
        for d in dirs:
            expected_rel.add(rel_root / d)
        for f in files:
            rel_file = rel_root / f
            expected_rel.add(rel_file)
            shutil.copy2(str(Path(root) / f), str(dst_dir / rel_file))

    # Prune obsolete files/directories left behind by previous versions
    for root, dirs, files in os.walk(dst_dir, topdown=False):
        rel_root = Path(root).relative_to(dst_dir)
        for f in files:
            rel_file = rel_root / f
            if rel_file not in expected_rel:
                try:
                    (dst_dir / rel_file).unlink()
                except OSError as e:
                    print(f"  ! Warning: failed to prune stale file {rel_file}: {e}", file=sys.stderr)
        for d in dirs:
            rel_d = rel_root / d
            if rel_d not in expected_rel:
                try:
                    (dst_dir / rel_d).rmdir()
                except OSError:
                    pass


def build_package():
    print("========================================================")
    print("🚀 Las2Web Standalone Build & Packaging Pipeline")
    print("========================================================")
    print(f"Project Source: {PROJECT_ROOT}")

    DELIVERABLES_DIR.mkdir(parents=True, exist_ok=True)

    # 1. Ensure PotreeConverter and native CUDA/COPC engine are ready
    print("\n[Step 1/5] Checking PotreeConverter & native CUDA/COPC binaries...")
    from src.core.downloader import ensure_potree_converter
    converter_exe = ensure_potree_converter()
    ensure_vc_runtimes_in_dir(converter_exe.parent)
    print(f"  ✓ PotreeConverter ready at: {converter_exe}")

    cuda_bin_src = PROJECT_ROOT / "bin" / "Las2WebCudaConverter"
    cuda_exe = cuda_bin_src / "Las2WebCudaConverter.exe"
    if not cuda_exe.is_file():
        raise FileNotFoundError(
            f"Required native COPC/CUDA engine missing at: {cuda_exe}. "
            "Build native/cuda_potree before packaging v2.0.0."
        )
    print(f"  ✓ Native CUDA/COPC engine ready at: {cuda_exe}")

    # 2. Setup isolated build environment in %TEMP%
    temp_build_root = Path(tempfile.mkdtemp(prefix="las2web_build_"))
    print(f"\n[Step 2/5] Creating isolated build environment in %TEMP%...")
    print(f"  ✓ Working directory: {temp_build_root}")

    try:
        staging_src = temp_build_root / "src_project"
        staging_src.mkdir(parents=True, exist_ok=True)

        print("  ✓ Staging source code and minimal runtime assets...")
        shutil.copytree(str(PROJECT_ROOT / "src"), str(staging_src / "src"), dirs_exist_ok=True)
        (staging_src / "assets").mkdir(parents=True, exist_ok=True)
        shutil.copy2(str(PROJECT_ROOT / "assets" / "las2web.ico"), str(staging_src / "assets" / "las2web.ico"))
        stage_potree_converter(
            PROJECT_ROOT / "bin" / "PotreeConverter",
            staging_src / "bin" / "PotreeConverter",
        )
        shutil.copytree(
            str(cuda_bin_src),
            str(staging_src / "bin" / "Las2WebCudaConverter"),
            dirs_exist_ok=True,
        )
        print("  ✓ Native CUDA/COPC converter binary staged.")
        shutil.copy2(str(PROJECT_ROOT / "main.py"), str(staging_src / "main.py"))
        shutil.copy2(str(PROJECT_ROOT / "cli.py"), str(staging_src / "cli.py"))

        dist_path = temp_build_root / "dist"
        work_path = temp_build_root / "build"
        spec_path = temp_build_root / "spec"

        # 3. Execute PyInstaller completely within %TEMP%
        print("\n[Step 3/5] Executing PyInstaller in isolated temp workspace...")
        converter_data = f"{staging_src / 'bin' / 'PotreeConverter'}{os.pathsep}bin/PotreeConverter"
        assets_data = f"{staging_src / 'assets'}{os.pathsep}assets"

        cmd = [
            sys.executable,
            "-m",
            "PyInstaller",
            "--noconfirm",
            "--clean",
            "--onedir",
            "--windowed",
            "--name=Las2Web",
            "--hidden-import=cli",
            "--exclude-module=torch",
            "--exclude-module=numpy",
            "--exclude-module=scipy",
            f"--icon={staging_src / 'assets' / 'las2web.ico'}",
            f"--distpath={dist_path}",
            f"--workpath={work_path}",
            f"--specpath={spec_path}",
            f"--add-data={converter_data}",
            f"--add-data={assets_data}",
        ]
        cuda_data = f"{staging_src / 'bin' / 'Las2WebCudaConverter'}{os.pathsep}bin/Las2WebCudaConverter"
        cmd.append(f"--add-data={cuda_data}")
        cmd.append(str(staging_src / "main.py"))

        print("  Running PyInstaller command...")
        res = subprocess.run(
            cmd,
            cwd=str(staging_src),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=PYINSTALLER_TIMEOUT_SECONDS,
        )
        if res.returncode != 0:
            print("  ❌ PyInstaller Compilation Error:", file=sys.stderr)
            print(res.stdout, file=sys.stderr)
            print(res.stderr, file=sys.stderr)
            sys.exit(res.returncode)

        built_app_dir = dist_path / "Las2Web"
        if not built_app_dir.is_dir():
            raise FileNotFoundError(f"Expected build output not found at: {built_app_dir}")

        # Inject VC++ runtimes and license compliance documents into application root
        ensure_vc_runtimes_in_dir(built_app_dir)
        for legal_file in ("LICENSE", "THIRD_PARTY_NOTICES.md"):
            src_legal = PROJECT_ROOT / legal_file
            if src_legal.is_file():
                shutil.copy2(str(src_legal), str(built_app_dir / legal_file))
        lazperf_lic = PROJECT_ROOT / "native" / "cuda_potree" / "licenses" / "license_lazperf.txt"
        if lazperf_lic.is_file():
            (built_app_dir / "licenses").mkdir(parents=True, exist_ok=True)
            shutil.copy2(str(lazperf_lic), str(built_app_dir / "licenses" / "license_lazperf.txt"))
        print("  ✓ Standalone executable compiled successfully with runtimes & licenses bundled.")

        # 4. Create and verify ZIP distribution archive
        print("\n[Step 4/5] Creating distribution ZIP package...")
        zip_temp_path = temp_build_root / "Las2Web_win64.zip"
        with zipfile.ZipFile(zip_temp_path, "w", zipfile.ZIP_DEFLATED) as zf:
            for root, _, files in os.walk(built_app_dir):
                for file in files:
                    full_p = Path(root) / file
                    rel_p = Path("Las2Web") / full_p.relative_to(built_app_dir)
                    zf.write(full_p, str(rel_p))

        with zipfile.ZipFile(zip_temp_path, "r") as zf:
            bad_member = zf.testzip()
            if bad_member is not None:
                raise RuntimeError(f"Distribution ZIP integrity check failed on member: {bad_member}")

        zip_size_mb = zip_temp_path.stat().st_size / (1024 * 1024)
        print(f"  ✓ Distribution archive created & verified: {zip_size_mb:.2f} MB")

        # 5. Copy final deliverables to Deliverables/ (pruning stale files)
        print("\n[Step 5/5] Deploying deliverables to project Deliverables/ folder...")
        target_app_dir = DELIVERABLES_DIR / "Las2Web"
        target_zip = DELIVERABLES_DIR / "Las2Web_win64.zip"

        deploy_clean_directory(built_app_dir, target_app_dir)
        shutil.copy2(str(zip_temp_path), str(target_zip))

        print(f"  ✓ Standalone App Folder: {target_app_dir}")
        print(f"  ✓ Portable ZIP Archive:  {target_zip} ({zip_size_mb:.2f} MB)")

    finally:
        print("\n🧹 Cleaning up temporary build workspace in %TEMP%...")
        try:
            shutil.rmtree(temp_build_root)
            print("  ✓ Cleanup complete.")
        except OSError as e:
            print(f"  ! Warning: failed to remove temp build dir '{temp_build_root}': {e}", file=sys.stderr)

    print("\n========================================================")
    print("✅ Build Finished Successfully! Deliverables ready for distribution.")
    print("========================================================")


if __name__ == "__main__":
    build_package()
