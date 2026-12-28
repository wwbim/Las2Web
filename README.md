# Las2Web ☁️

> 🌐 **配套网页端三维查看器 / Companion Web 3D Viewer**: [https://wwbim.github.io/BIM-Scope/](https://wwbim.github.io/BIM-Scope/)  
> 💾 **最新便携版发布 / Latest Release**: [Las2Web v1.2612290148](https://github.com/wwbim/Las2Web/releases/tag/v1.2612290148)  
> 📦 **基于 PotreeConverter 驱动的极简点云切片转换工具**  
> **A Minimal Point Cloud Octree Converter Powered by PotreeConverter for Web Viewers**  
> 即拖即转 • 就地另存 • 纯本地运行 • 中英双语一键无感切换  
> Instant Drag-and-Drop • In-Place Output • 100% Local Execution • Zero-Restart Bilingual Toggle

---

## 🌟 核心特色 / Key Highlights

### 1. 🎯 极简即拖即转交互 / Instant Drag-and-Drop Workflow
- 无需层层点击繁琐的配置弹窗，直接将 `.las` 或 `.laz` 点云文件拖入主窗口即可瞬间启动转换流水线。
- No complicated nested configuration wizards. Simply drag and drop `.las` or `.laz` point cloud files into the window to trigger the conversion pipeline immediately.

### 2. 📁 自动就地另存 / In-Place Output Beside Source File
- 默认在源文件同级目录下自动创建 `<原文件名>_potree` 文件夹，避免同名文件覆盖，同时省去手动挑选输出目录的繁琐步骤。
- Automatically generates a dedicated `<filename>_potree` folder alongside the original point cloud file, preventing accidental overwrites while eliminating manual directory picking.

### 3. 🌐 网页端规范适配 (Potree 2.x & potree-core) / Full Web Potree 2.x Standard
- 底层集成官方 PotreeConverter 2.1.5，输出包含 `metadata.json`、`octree.bin` 和 `hierarchy.bin` 的标准八叉树切片结构，天然无缝支持 `potree-core` 与 WebGL 渲染管线。
- Powered by official PotreeConverter 2.1.5, emitting standard octree chunk structures (`metadata.json`, `octree.bin`, `hierarchy.bin`) natively tailored for `potree-core` and WebGL streaming pipelines.

### 4. 🔗 无缝对接 BIM-Scope 网页查看器 / Seamless BIM-Scope Web Viewer Integration
- 转换完成后一键唤起内置支持跨域（CORS）与分块（HTTP 206 Range）的轻量本地文件服务器，自动调用系统默认浏览器打开 [BIM-Scope](https://wwbim.github.io/BIM-Scope/) 查看器载入模型。
- One-click integration with [BIM-Scope](https://wwbim.github.io/BIM-Scope/). Automatically launches an internal CORS & HTTP Range streaming file server and opens the web viewer in your default browser.

### 5. 🌏 中英双语与 Fluent 2 深浅色即时切换 / Zero-Restart Bilingual & Fluent 2 Theme Toggle
- 界面右上角提供深浅色主题与语言切换按钮，支持跟随 Windows 系统深浅色、在浅色/深色与简体中文/英文之间秒级切换，所有状态提示与配置文本即时更新，无需重启程序。
- Dedicated theme and language toggle buttons in the header. Automatically follows Windows Light/Dark preference and switches smoothly between Light/Dark and English/Simplified Chinese without restarting.

### 6. 💻 双模式分流 (GUI & CLI) / Dual Mode: GUI & Headless CLI
- 双击运行无参启动现代化 PyQt6 桌面界面；在终端或脚本中传参调用即可直接以无头 CLI 模式运行，完美契合批处理自动化工作流。
- Launch without arguments to enjoy a clean, modern PyQt6 desktop GUI, or supply command-line arguments to execute high-throughput headless batch conversions.

### 7. 🛡️ 客户机零运行时依赖 & 云盘全隔离打包 / Zero-Dependency Client & Isolated Temp Build
- 内置集成 Visual C++ 2015-2022 全套运行库，客户电脑无 Python、无 VC++ 也能直接解压运行；打包流水线 100% 在系统临时目录（`%TEMP%`）运行，彻底告别 Google Drive 云端硬盘实时同步带来的文件锁死隐患。
- Complete bundling of Visual C++ 2015-2022 runtime DLLs; client PCs require no Python or VC++ installations. Automated packaging runs 100% in `%TEMP%` to eliminate Google Drive file locking issues.

---

## 🚀 快速上手 / Quick Start

# 4. 运行自动化回归测试 / Run automated regression tests
python -m unittest discover -s tests -v
```

### 运行环境 / Requirements
- **操作系统 / OS**: Windows 10 / 11 (x64)
- **Python**: Python 3.10+ (推荐 3.13)
- **依赖库 / Dependencies**: `PyQt6`

### 安装与启动 / Installation & Launch
```powershell
# 1. 克隆或下载本代码库 / Clone or download repository
git clone https://github.com/wwbim/Las2Web.git
cd Las2Web

# 2. 安装 Python 依赖 / Install dependencies
python -m pip install -r requirements.txt

# 3. 启动图形界面 / Launch GUI
python main.py
```

### 命令行 CLI 使用示例 / CLI Usage Examples
```powershell
# 1. 基础转换（默认就地输出至 scan_potree 目录）
# Basic conversion (in-place output to scan_potree/)
python cli.py "C:\path\to\scan.las"

# 2. 指定输出目录与随机采样算法
# Specify custom output path and random sampling
python cli.py "C:\path\to\scan.las" -o "D:\output\potree" -m random

# 3. 开启 Brotli 压缩编码并在转换后自动打开网页查看器预览
# Enable Brotli chunk compression and auto-launch web viewer
python cli.py "C:\path\to\scan.laz" --encoding BROTLI --preview
```

---

## 🛠️ 打包独立单文件 / Standalone Build
使用内置打包脚本即可将 Las2Web 与 PotreeConverter 引擎一键封装为无需 Python 环境的独立 Windows 绿色软件：
```powershell
python -m pip install -r requirements-dev.txt
python build.py
```
构建产物将输出至 `Deliverables/Las2Web/` 目录及便携包 `Deliverables/Las2Web_win64.zip`。
Build artifacts are emitted to `Deliverables/Las2Web/` and `Deliverables/Las2Web_win64.zip`.

---

## 📄 开源与版权许可 / License
本项目遵循 GNU General Public License v3.0（GPL-3.0）开源，详见 [LICENSE](./LICENSE) 与第三方组件声明 [THIRD_PARTY_NOTICES.md](./THIRD_PARTY_NOTICES.md)。核心点云转换模块基于 [PotreeConverter](https://github.com/potree/PotreeConverter)（BSD 2-Clause 许可）与 LASzip（LGPL-2.1 许可）。
This project is licensed under the GNU General Public License v3.0 (GPL-3.0). See [LICENSE](./LICENSE) and [THIRD_PARTY_NOTICES.md](./THIRD_PARTY_NOTICES.md) for full details. Underlying converter engine is powered by [PotreeConverter](https://github.com/potree/PotreeConverter) (BSD 2-Clause License) and LASzip (LGPL-2.1 License).
