# Las2Web

> **配套网页端三维查看器 / Companion Web 3D Viewer**: [https://wwbim.github.io/BIM-Scope/](https://wwbim.github.io/BIM-Scope/)  
> **最新便携版发布 / Latest Release**: [Las2Web v2.0.0](https://github.com/wwbim/Las2Web/releases/tag/v2.0.0)  
> **支持 COPC 1.0 (`.copc.laz`) 与 Potree 2.x 双格式的极简点云转换工具**  
> **A Minimal Dual-Format Point Cloud Converter for COPC 1.0 (`.copc.laz`) & Potree 2.x**  
> 即拖即转 • 双格式单次直出 • 原生 CUDA/CPU 加速 • 中英双语与 Fluent 2 深浅色切换  
> Instant Drag-and-Drop • Single-Pass Dual Export • Native CUDA/CPU Acceleration • Bilingual Fluent 2 UI

---

## 核心特色 / Key Highlights

### 1. COPC 1.0 与 Potree 2.x 双格式输出 / Dual-Format Export (COPC 1.0 + Potree 2.x)
- 默认输出云原生单文件 **COPC 1.0（`.copc.laz`）**，兼容 **BIM-Scope**、**QGIS**、**CloudCompare** 及 `copc.js`，同时保留 **Potree 2.x**（`metadata.json` / `octree.bin` / `hierarchy.bin`）与 **双格式（Both）** 选项。
- Defaults to cloud-native single-file **COPC 1.0 (`.copc.laz`)** compatible with **BIM-Scope**, **QGIS**, **CloudCompare**, and `copc.js`, while retaining **Potree 2.x** and single-pass **Both** export.
- 选择 **Both** 且编码为 `UNCOMPRESSED` 时，原生引擎仅读盘一次、仅排序一次，同时生成 `.copc.laz` 与 `_potree/`。
- When **Both** is selected with `UNCOMPRESSED`, the native engine reads disk once and sorts once to emit both `.copc.laz` and `_potree/`.

### 2. 原生 C++20 + CUDA GPU 加速与并行 LAZ 解码 / Native CUDA/CPU Engine & Parallel LAZ
- 内置 `Las2WebCudaConverter.exe`（基于 C++20、CUDA 13.4 与静态链接 `laz-perf 3.4.0`），动态识别任意 NVIDIA GPU（Ampere / Ada RTX 40 / Hopper / Blackwell RTX PRO 系列），无独显时自动切换至位精确的多线程 CPU 兜底引擎。
- Bundles `Las2WebCudaConverter.exe` (C++20, CUDA 13.4, statically linked `laz-perf 3.4.0`). Dynamically detects any NVIDIA GPU (Ampere / Ada RTX 40 / Hopper / Blackwell RTX PRO) and automatically falls back to a bit-exact multi-threaded CPU Morton engine when no GPU is present.
- 支持 `.las` 与 `.laz`（含现有 `.copc.laz`）16 线程并行解码；对 Google Drive / OneDrive 等云盘虚拟目录自动切换顺序流式读取，并自动避免覆盖源 `.copc.laz` 文件。
- Supports 16-thread parallel decoding of `.las` and `.laz` (including existing `.copc.laz`), switches to sequential streaming for cloud/virtual drives (Google Drive / OneDrive), and guards against overwriting source `.copc.laz` files in place.

### 3. 即拖即转、多文件合并/队列与本地高速盘隔离 / Drag-and-Drop, Batching & NVMe Isolation
- 支持直接拖入单个或多个 `.las`/`.laz` 文件或整个文件夹，可选合并为单一八叉树或按队列逐个独立转换；临时分块强制隔离至本地 `%TEMP%`，中文路径优先走零拷贝 8.3 短路径、NTFS 硬链接或目录联接。
- Drop single or multiple `.las`/`.laz` files or entire folders to merge into one octree or run as a separate batch queue. Temporary chunks are isolated in local `%TEMP%`, and non-ASCII paths use zero-copy 8.3 short paths, NTFS hardlinks, or directory junctions whenever possible.

### 4. 无缝预览与 QGIS 三维查看 / BIM-Scope & QGIS Compatibility
- 内置支持 CORS、Private Network Access（PNA）与 HTTP `206 Range` 的轻量本地服务器，可同时托管 Potree 2.x 目录与单个 `.copc.laz` 文件，一键在 [BIM-Scope](https://wwbim.github.io/BIM-Scope/) 中打开。
- Built-in local HTTP server with origin-restricted CORS, Private Network Access (PNA), and HTTP `206 Range` byte streaming serves both Potree 2.x directories and single `.copc.laz` files for one-click preview in [BIM-Scope](https://wwbim.github.io/BIM-Scope/).
- 导出的 `.copc.laz` 支持 QGIS 原生 LOD 分级加载；在 QGIS 中可通过「视图 → 3D 地图视图 → 新建 3D 地图视图（`Ctrl+Alt+M`）」查看三维效果（若源数据无 CRS，请先指定投影坐标系并将 3D 渲染模式设为 RGB 或高程）。
- Exported `.copc.laz` loads natively in QGIS with LOD streaming. To inspect in 3D inside QGIS, open **View → 3D Map Views → New 3D Map View** (`Ctrl+Alt+M`); assign a projected CRS if missing and set 3D symbology to RGB or elevation.

### 5. Fluent 2 双语桌面端与无头 CLI / Fluent 2 Bilingual GUI & Headless CLI
- 遵循 Fluent 2 设计规范，跟随 Windows 系统深浅色，支持浅色/深色与简体中文/英文零重启切换；双击无参启动桌面 GUI，带参运行即切换为无头 CLI。
- Built on Fluent 2 design tokens with automatic Windows Light/Dark detection and zero-restart Light/Dark & ZH/EN switching. Launch with no arguments for GUI or pass arguments for headless CLI automation.

### 6. 零依赖便携包 / Zero-Dependency Portable Package
- 集成 `PotreeConverter 2.1.5`、`Las2WebCudaConverter.exe` 与 VC++ 2015-2022 运行库，客户机无需安装 Python 或 Conda；打包流程完全在 `%TEMP%` 隔离运行。
- Bundles `PotreeConverter 2.1.5`, `Las2WebCudaConverter.exe`, and VC++ 2015-2022 runtimes with no Python or Conda required on client PCs. Packaging runs 100% inside `%TEMP%`.

---

## 快速上手 / Quick Start

### 运行环境 / Requirements
- **操作系统 / OS**: Windows 10 / 11 (x64)
- **GPU（可选 / Optional）**: 支持任意 NVIDIA CUDA 显卡动态加速；无独显时自动使用多线程 CPU 引擎
- **源码运行 / From Source**: Python 3.10+（推荐 3.13）及 `PyQt6`

### 安装与启动 / Installation & Launch
```powershell
# 1. 克隆代码库 / Clone repository
git clone https://github.com/wwbim/Las2Web.git
cd Las2Web

# 2. 安装运行依赖 / Install dependencies
python -m pip install -r requirements.txt

# 3. 启动图形界面 / Launch GUI
python main.py

# 4. 运行自动化回归测试 / Run automated regression tests
python -m unittest discover -s tests -v
```

### 命令行 CLI 示例 / CLI Examples
```powershell
# 默认导出 COPC 1.0（就地生成 scan.copc.laz）
# Default COPC 1.0 export (in-place scan.copc.laz)
python cli.py "C:\path\to\scan.las"

# 导出 Potree 2.x 并仅保留坐标 + RGB 属性
# Export Potree 2.x keeping Position + RGB only
python cli.py "C:\path\to\scan.las" --format potree --attributes rgb

# 单次双格式输出（COPC + Potree）并在转换后拉起本地预览服务
# Single-pass dual export (COPC + Potree) with local preview server
python cli.py "C:\path\to\scan.laz" --format both --preview

# 多文件独立队列转换并强制使用 CPU 引擎
# Batch convert multiple files separately using native CPU engine
python cli.py "C:\scans_folder" --separate --engine cpu -o "D:\output"
```

---

## 打包独立便携版 / Standalone Build
```powershell
python -m pip install -r requirements-dev.txt
python build.py
```
构建产物输出至 `Deliverables/Las2Web/` 目录及便携包 `Deliverables/Las2Web_win64.zip`。  
Build artifacts are emitted to `Deliverables/Las2Web/` and `Deliverables/Las2Web_win64.zip`.

如需从源码重新编译原生 C++20/CUDA 引擎（可选）：  
Optional native C++20/CUDA engine rebuild from source (`native/cuda_potree/`): requires Visual Studio 2022 Build Tools (C++), CMake 3.24+, Ninja, and CUDA Toolkit 12/13; CMake automatically fetches `laz-perf 3.4.0` via `FetchContent`.

---

## 开源与许可 / License
本项目采用 **GNU General Public License v3.0（GPL-3.0）** 许可开源，详见 [LICENSE](./LICENSE) 与第三方组件声明 [THIRD_PARTY_NOTICES.md](./THIRD_PARTY_NOTICES.md)。核心依赖包括 [laz-perf](https://github.com/HobuInc/laz-perf)（Apache-2.0）、[PotreeConverter](https://github.com/potree/PotreeConverter)（BSD-2-Clause）、LASzip（LGPL-2.1）与 PyQt6（GPL-3.0-only）。  
This project is licensed under the **GNU General Public License v3.0 (GPL-3.0)**. See [LICENSE](./LICENSE) and [THIRD_PARTY_NOTICES.md](./THIRD_PARTY_NOTICES.md) for details. Key components include [laz-perf](https://github.com/HobuInc/laz-perf) (Apache-2.0), [PotreeConverter](https://github.com/potree/PotreeConverter) (BSD-2-Clause), LASzip (LGPL-2.1), and PyQt6 (GPL-3.0-only).
