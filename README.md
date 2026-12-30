# 宗地三件套工具（宗地图 + 界址点成果表 + 地籍调查表）

独立绿色便携版批量出图工具，**零 `geopandas` / GDAL / ArcGIS / AutoCAD 依赖**，基于 `pyshp + shapely + pyproj + ezdxf + xlsxwriter + python-docx + python-calamine + Rust (PyO3) 原生几何加速 + 内置 ODAFileConverter` 构建。打包目录可直接拷贝到其他无 AutoCAD 的 Windows 电脑离线使用。

## 核心特性

1. **极简纯白四步向导界面（Tkinter）**：`数据与模板 → 字段匹配 → 出图与调查表设置 → 开始出图与结果检查`，可选展开高级抽屉。
2. **高兼容性输入适配**：
   - 支持 **单 SHP 模式** 与 **双 SHP 模式**（目标宗地面 SHP + 邻宗/背景面 SHP，严格校验投影坐标系一致并自动处理 `≤ 5 m²` 微小擦边叠置）；
   - 自动将 CAD 导出的 `PolygonZ` / `PolygonM` 压平为二维面；
   - 支持挂接 **属性台账 Excel（`.xlsx`）**（含仅补空 / 强制覆盖开关与重复宗地号校验）及 **全局默认权利人名称**。
3. **三件套标准产出与 AutoCAD 2004 DWG 强校验**：
   - **宗地图（`.dwg`）**：内置免 AutoCAD 离线转换引擎 **`ODAFileConverter`**（也支持兼容切换本机 AutoCAD `accoreconsole.exe`）直接转为 **AutoCAD 2004 DWG（`AC1018`，2008 以下版本）**；强制写入 `ANSI_936` 代码页、`gbk` 编码及 Windows TrueType 字体扩展数据（`宋体`/`等线`），确保打开无乱码或 `??` 问号，并在交付前自动清除全部中间 `.dxf` 文件；支持动态填充图框落款（制图者、审核者、制图日期、审核日期、测图说明）；
   - **原生 Rust + 无损早停加速**：内置编译好的 `parcel_fast.pyd`（带网格空间索引与批量视线计算）及基于 200 宗复杂数据校验的无损静态预检早停逻辑；
   - **界址点成果表（`.界址点成果表.xlsx`）**：A4 纵向固定缩放打印分页（81 行/页，与手工分页符对齐），半行错开边长，支持 2/3 位小数与制表/校审/日期落款；
   - **地籍调查表（`.地籍调查表.docx`）**：基于随附通用模板 `data/地籍调查表模板.docx` 保真填充（封面、宗地基本信息表、14 点/页界址标示表、13 行/页界址签章表、界址说明表），面积与界址点表、宗地图严格一致；
   - **异常宗地自动隔离**：未能通过自动布局硬校验的宗地不会混入正式成果目录，而是单独输出至 `<输出目录>_简易版/待人工修改/<宗地代码>/` 并附带问题说明文本。
4. **模板完全可自定义**：
   - 内置通用模板 `data/模板.dxf` 与 `data/地籍调查表模板.docx`（文件名与内容均不绑定特定地名），可在界面第 1 步点击「打开模板目录」直接替换或调整；
   - 系统通过关键字/图幅标签识别可动态替换的图框与调查表字段。

## 运行与打包

- **运行源码**：
  ```powershell
  powershell -ExecutionPolicy Bypass -File .\运行源码.ps1 -Python 'C:\Python312\python.exe'
  ```
- **运行全部单元测试**：
  ```powershell
  & 'C:\Python312\python.exe' -m unittest discover -s tests
  ```
- **打包便携绿色版（`dist\宗地三件套工具\`）**：
  ```powershell
  powershell -ExecutionPolicy Bypass -File .\build.ps1 -Python 'C:\Python312\python.exe'
  ```
- **打包环境自检 & 命令行静默批处理**：
  ```powershell
  .\dist\宗地三件套工具\宗地三件套工具.exe --self-check self_check.json
  .\dist\宗地三件套工具\宗地三件套工具.exe --job 批次设置.json --report 运行结果.json
  ```

## 跨电脑使用说明

将 `dist\宗地三件套工具\` 整个文件夹（包含 `宗地三件套工具.exe`、`_internal\` 及操作手册）完整复制到目标电脑任意无特殊权限限制的目录即可离线运行。目标电脑**无需安装 AutoCAD 或 Python**（内置 `tools\oda\ODAFileConverter.exe` 及 Rust 原生加速库）。如有特殊需要，仍可在界面第 3 步「高级出图与系统参数」中手动指定自定义的 `ODAFileConverter.exe` 或 `accoreconsole.exe` 路径。

## 源码仓库说明

- 本仓库仅包含源码、单元测试、通用洁净模板与操作手册；打包产物 `dist/`、运行时缓存 `output/` 以及第三方离线转换组件 `tools/oda/` 已通过 `.gitignore` 排除，不纳入版本库。
- 界面默认值与随附模板均已去敏，不含任何预设个人姓名、单位名称、历史日期或样表数据。
