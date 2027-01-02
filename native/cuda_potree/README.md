# Las2Web Native C++20 + CUDA 12 Potree Engine

高性能原生 CUDA 点云八叉树转换引擎，支持任意 NVIDIA CUDA 显卡（GeForce RTX 30/40/50、RTX PRO Ada/Blackwell 工作站专业卡），运行时通过 `cudaMemGetInfo` 动态计算显存预算，**零硬编码显卡型号**，静态链接 CUDA 运行库（终端用户仅需 NVIDIA 显卡驱动）。

## 特性与设计约定
- 与 `PotreeConverter.exe` 保持一致的 CLI 接口（`-i`、`-o`、`--chunkdir`、`-m`、`--encoding`、`--attributes`）。
- 若目标环境无 CUDA GPU、单批点数超出当前空闲显存预算、或遇到当前阶段未覆盖的参数（如 `BROTLI` 编码或 `.laz` 压缩流），自动以退出码 `42` 通知 `Las2Web` 无缝回退至已优化的 `PotreeConverter.exe`。
- 已完成基础骨架：动态多卡最优空闲显存择优、64-bit Morton Z-Order 核函数、`cub::DeviceRadixSort::SortPairs` 全局 GPU 排序、Potree 2.x 坐标量化与二进制写出。后续编译就绪后可在此基础上补齐多级八叉树 GPU LOD 分层采样与 `laz-perf` 16 核并行 LAZ 解码。

## Windows 本地编译指南

### 1. 安装编译工具链（仅首次）
```powershell
winget install Microsoft.VisualStudio.2022.BuildTools --override "--quiet --add Microsoft.VisualStudio.Workload.VCTools --includeRecommended"
winget install Kitware.CMake
winget install Nvidia.CUDA
```

### 2. 配置、编译并部署至 `bin/Las2WebCudaConverter/`
在 `x64 Native Tools Command Prompt for VS 2022`（或已加载 `vcvars64.bat` 的 PowerShell）中执行：

```powershell
cd native\cuda_potree
cmake -B build -G "Visual Studio 17 2022" -A x64
cmake --build build --config Release
cmake --install build --config Release
```

安装完成后，`bin/Las2WebCudaConverter/Las2WebCudaConverter.exe` 会自动被 `Las2Web` 的 `hardware.py` 与 `build.py` 识别并启用。
