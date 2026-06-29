# PNG 转 TTF/OTF 字体库生成

把"一字一图"的 PNG 图片批量转换成可安装使用的字体文件（**TTF + OTF**）。
文件名即该字（如 `都.png` → 字体里的"都"），适合手写 / 毛笔字字库的制作。

> 速光网络软件开发　suguang.cc　抖音号：dubaishun12

---

## 功能特性

- **一字一图自动识别**：文件名去掉扩展名后若正好是 1 个汉字（含扩展区如 `㘝`），即作为该字收录。
- **严格单字规则**：非单字文件（`2.png`、`slice_xxx.png`、多字、带前缀等）自动忽略，并整体移动到单独目录。
- **平滑矢量轮廓**：取图片 alpha 通道做二值掩码，用 potrace 描成三次贝塞尔曲线，孔洞 / 多笔画正确分离（如"口""日"的内框）。
- **同时输出 TTF 和 OTF**：TTF 用 glyf（三次转二次），OTF 用 CFF（三次曲线）。
- **图形界面（GUI）**：扫描预览、进度条、实时日志。
- **设置记忆**：输入/输出目录、字体名、版本、去噪阈值等自动记住，下次打开自动恢复。
- **去噪阈值可调**：过滤扫描噪点，毛笔字可保留更多细节。

---

## 下载

到本仓库的 [**Releases**](../../releases) 页面下载打包好的 `图片转字体库.exe`，无需安装 Python，双击即可运行。

## 快速使用（推荐：直接用 exe）

双击运行 `图片转字体库.exe`，操作步骤：

1. **PNG 输入目录**：选择放着 `都.png`、`一.png` … 的文件夹（默认当前目录，记忆上次）。
2. **输出目录**：字体文件保存位置（默认当前目录）。
3. 填写**字体文件名 / 家族名 / 英文PS名 / 版本号**（已有默认值）。
4. 勾选要生成的格式（**TTF / OTF** 默认都勾）、是否移动未使用文件、设置**去噪阈值**。
5. 点 **① 扫描预览** —— 查看"可用单字 / 将忽略"数量。
6. 点 **② 开始生成** —— 进度与日志实时显示，完成后在输出目录得到 `xxx.ttf` 和 `xxx.otf`。

---

## 输入图片要求

| 项目 | 要求 |
|------|------|
| 命名 | 文件名 = 该字，如 `都.png`、`永.png`（一个文件一个字）|
| 格式 | `.png` |
| 内容 | 字形由 **alpha 通道** 决定（透明背景 + 不透明笔画）；若无 alpha，则按灰度暗色识别为笔画 |
| 尺寸 | 同一批图片尺寸一致即可（程序按首张图高度映射到字框，保证字重统一）|

不符合"单字.png"规则的文件会被忽略；勾选"移动未使用文件"后，它们会被移动到
`<输入目录>_未使用图片\`（同名自动加序号，不会覆盖）。

---

## 界面参数说明

| 参数 | 说明 | 默认 |
|------|------|------|
| PNG 输入目录 | 待转换图片所在文件夹 | 当前目录（记忆）|
| 输出目录 | 字体文件输出位置 | 当前目录（记忆）|
| 字体文件名 | 输出文件名（不含扩展名）| 都本基字体库 |
| 字体家族名 | 字体在系统里显示的名字（可中文）| 都本基字体库 |
| 英文PS名(ASCII) | 字体内部 PostScript 名；空格会被自动去除成合法名 | Du Benji Typeface Library |
| 版本号 | 字体版本 | 1.000 |
| 生成 TTF / OTF | 输出格式 | 都勾选 |
| 移动未使用文件 | 把被忽略的文件移到 `..._未使用图片\` | 勾选 |
| **去噪阈值** | potrace 的 turdsize，**面积 ≤ 此值的小轮廓被当噪点丢弃**（像素面积单位）| 2 |

### 去噪阈值怎么调

- `0`：全部保留，连 1 像素的点都不丢。
- `2`（默认）：去掉极微小噪点，**毛笔字推荐**，保留更多笔触细节。
- `4~6`：去噪稍强，适合较脏的扫描图。
- `10+`：去噪很狠，但**可能误删笔画里真实的小点/小撇**，慎用。

---

## 从源码运行 / 自行编译

### 依赖

```bash
pip install potracer fonttools Pillow numpy
```

### 运行

```bash
python PNG转字体.py
```

### 打包成 exe（PyInstaller）

```bash
pip install pyinstaller

pyinstaller --noconfirm --onefile --windowed --name "图片转字体库" ^
  --hidden-import potrace.potrace ^
  --collect-submodules fontTools.cu2qu --collect-submodules fontTools.qu2cu ^
  --collect-submodules fontTools.pens --collect-submodules fontTools.ttLib.tables ^
  --collect-submodules fontTools.cffLib --collect-submodules fontTools.misc ^
  --exclude-module torch --exclude-module matplotlib --exclude-module scipy ^
  --exclude-module pandas --exclude-module onnx ^
  图片PNG转字体.py
```

> **注意**
> - 必须收集 `fontTools.cu2qu` / `ttLib.tables` 等子模块，否则运行时报 `ModuleNotFoundError`。
> - 不要用 `--collect-submodules fontTools`（会把整个 fontTools 连同可选的科学计算依赖一起拖进来导致打包崩溃）；按上面只收集必要子包即可。
> - 若本机装了 torch/onnx/scipy 等大库，务必用 `--exclude-module` 排除。
> - 打包末尾若出现 `update_exe_pe_checksum / set_exe_build_timestamp failed`，通常是 **Windows Defender 临时锁定新生成的 exe** 导致的收尾步骤报错，属非致命，exe 本体已生成可用。

---

## 工作原理

```
扫描PNG → 文件名分类(单字/忽略) → 读取alpha二值掩码 →
potrace描边(三次贝塞尔) → 坐标变换到em方格(UPM=1000) →
fontTools组装(TTF: glyf / OTF: CFF) → 导出 → 移动未使用文件
```

- 字框：UPM=1000，整张图按比例填满字框并翻转 Y 轴，ascent=880 / descent=-120，全角前进宽度=1000。
- 自动生成 `.notdef`、`space` 字形及 `cmap`/`name`/`OS2`/`head`/`hhea`/`hmtx`/`post` 等必要字表。

> **已知坑（已在代码中规避）**：potracer 自带的 `Bitmap` 包装类对 0/1 位图有 bug（会把整图当成实心 blob），本工具直接调用底层 `bm_to_pathlist` / `process_path`，确保孔洞与多笔画被正确分离。

---

## 配置文件

界面设置保存在：

```
C:\Users\<用户名>\.png2font_config.json
```

删除该文件即可恢复全部默认设置。

---

## 文件说明

| 文件 | 说明 |
|------|------|
| `图片PNG转字体.py` | 程序源码（GUI + 转换引擎）|
| `图片转字体库.exe` | 打包好的可执行文件（免安装，见 Releases）|
| `README.md` | 本说明 |

---

## 版权

**速光网络软件开发**　[suguang.cc](https://suguang.cc)　抖音号：dubaishun12
