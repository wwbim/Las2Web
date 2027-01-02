# Third-Party Notices / 第三方组件许可声明

Las2Web is licensed under the **GNU General Public License v3.0 (GPL-3.0)**; see [LICENSE](./LICENSE) for the full text.  
Las2Web 本体采用 **GNU General Public License v3.0（GPL-3.0）** 许可发布，全文见 [LICENSE](./LICENSE)。

The source distribution and standalone Windows bundle (`Las2Web_win64.zip`) include or depend on the following third-party components:  
源码及 Windows 独立分发包（`Las2Web_win64.zip`）包含或依赖以下第三方组件：

| Component / 组件 | Version / 版本 | License / 许可协议 | Notes / 说明 |
| :--- | :--- | :--- | :--- |
| **PyQt6** | `>=6.6.0` (bundled: `6.12.0`) | `GPL-3.0-only` | Python bindings for Qt 6; Riverbank Computing Ltd. |
| **PyQt6-Qt6** | `6.12.0` | `LGPL-3.0` | Qt 6 runtime libraries distributed dynamically in `_internal/` |
| **PyQt6-sip** | `13.13.0` | `BSD-2-Clause` | SIP runtime support module for PyQt6 |
| **PotreeConverter** | `2.1.5` | `BSD-2-Clause` | Copyright 2020 Markus Schütz; see `bin/PotreeConverter/licenses/license_potree_converter.txt` |
| **laz-perf** | `3.4.0` | `Apache-2.0` | Hobu Inc.; statically linked into `Las2WebCudaConverter.exe` for LAZ decoding and COPC 1.0 writing; see `licenses/license_lazperf.txt` |
| **LASzip** (`laszip.dll`) | bundled with PotreeConverter | `LGPL-2.1` | Dynamically linked library; see `bin/PotreeConverter/licenses/license_laszip.txt` |
| **Brotli** | bundled with PotreeConverter | `MIT` | Copyright (c) 2009, 2010, 2013-2016 by the Brotli Authors; see `bin/PotreeConverter/licenses/license_brotli.txt` |
| **nlohmann/json** | bundled with PotreeConverter | `MIT` | Copyright (c) 2013-2020 Niels Lohmann; see `bin/PotreeConverter/licenses/license_json.txt` |
| **PyInstaller** (build tool only) | `6.22.3` | `GPLv2-or-later` with bootloader exception | Used only to package the standalone distribution |
| **Microsoft Visual C++ 2015-2022 Runtime DLLs** | OS-bundled | Microsoft Redistributable Terms | `msvcp140*.dll`, `vcruntime140*.dll`, `vcomp140.dll` |

## LGPL Dynamic Library Notice / LGPL 动态库说明

- `Las2Web` is packaged via PyInstaller `--onedir` so LGPL-licensed shared libraries (`Qt6*.dll` and `laszip.dll`) remain separate dynamic libraries on disk rather than being statically linked into the application executable.
- `Las2Web` 采用 PyInstaller `--onedir` 方式打包，LGPL 协议动态库（`Qt6*.dll`、`laszip.dll`）保持为独立文件而非静态链接。
- Upstream license texts for PotreeConverter and its bundled libraries are preserved under `bin/PotreeConverter/licenses/` inside the distribution package.
- PotreeConverter 及其内置依赖的原始许可全文均保留于分发包内的 `bin/PotreeConverter/licenses/` 目录。
- The Apache-2.0 license text for `laz-perf 3.4.0` is preserved at `licenses/license_lazperf.txt` inside the distribution package (and `native/cuda_potree/licenses/license_lazperf.txt` in source).
- `laz-perf 3.4.0` 的 Apache-2.0 许可全文保留于分发包内的 `licenses/license_lazperf.txt`（源码见 `native/cuda_potree/licenses/license_lazperf.txt`）。
