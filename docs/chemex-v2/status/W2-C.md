# W2-C · Clipboard-Agent 状态报告

> 写作用域：`apps/clipboard/**`、`apps/local/chemex_local/clipboard/**`、`apps/web/src/clipboard/**`。
> 未修改 `apps/local/chemex_local/api/**`、未修改 `apps/web/package.json`、未 `git commit`。
> 实现包路径：`apps/local/chemex_local/clipboard/`（`chemex_local.clipboard.*`，服务端可直接 import）；
> 测试与字节 fixture：`apps/clipboard/`（`pytest apps/clipboard/tests` 的门禁目录）。

## 0 · 环境事实（与本任务书简报的偏差，必须如实记录）

| 项 | 简报 | 实测 | 处置 |
|---|---|---|---|
| pywin32 | 无 | **会话开始时确实没有**；本次为探测 ChemDraw 安装了 **`pywin32==311`** | `native_available()` 现在可能为 True；真实剪贴板读写仅由显式调用/显式 opt-in 触发，测试默认不碰真实剪贴板 |
| ChemDraw | 无 | **已安装**：`C:\Program Files\PerkinElmerInformatics\ChemOffice2020\ChemDraw\ChemDraw.exe`，版本 20.0.0.41（PerkinElmer） | GUI COM `ChemDraw.Application` 返回 **`CLASS_E_NOTLICENSED` 0x80040112（类未授权使用）**，无法脚本化复制/粘贴；`ChemDrawControl20.ChemDrawCtl` ActiveX 可 Dispatch、可 `SetData('chemical/x-mdl-molfile', …)`，但 `GetData` 返回的是 ChemDraw **私有编码字符串**（非 `VjCD0100` 原始字节，无本地解码器），`SaveAs(.cdx)` 使控件进程崩溃 → **未能抓到真实 ChemDraw CDX 字节** |
| epam.indigo | 未安装 | 已安装 **`epam.indigo==1.27.0`**（`pip install epam.indigo==1.27.0`） | CDX/CDXML 解码与 CDX 写入验证可用；MDLCT 参考写入器可用 |
| RDKit | 已装 | 2026.03.3 | 主解析 provider |

## 1 · 格式判定（切片已完成，门禁通过）

`chemex_local.clipboard.formats`

- `classify_clipboard_text(text) -> ClipboardFormat`：严格优先级 **CDXML → V2000/V3000 Molfile → SMILES**，失败抛结构化 `ClipboardError`（`invalid_payload`，五字段信封）。
- `classify_clipboard(content)`：不抛异常，返回 `ClassifyResult(format, evidence, error)`，每条判定带机器可读依据（`xml_cdxml_element` / `counts_line_v2000` / `counts_line_v3000_with_m_v30` / `rdkit_parsed_smiles` / `cdx_signature`）。
- 判定依据（非试探）：
  - CDXML：`<CDXML` 元素或 XML 根/命名空间含 cdxml；**先于** Molfile 检查，故 CDXML 内嵌 Molfile 文本不会误判。
  - Molfile：计数行必须落在 **header 深度**（`lines[offset+3]`，offset 0..3 且前缀只能是空行）；V3000 还要求正文含 `M  V30`。任意文本里出现 `V3000` 不算。
  - SMILES：RDKit 能解析首行且至少 1 个原子。
- 二进制 CDX：`b"VjCD0100"` 签名 → `cdx`，其余非 UTF-8 → 结构化错误。
- CDXML 前导 BOM/空白、UTF-16 BOM 文本在 parse 侧处理。

## 2 · 字节 fixtures（构造样本 vs 参考实现 vs 真实抓取）

`apps/clipboard/fixtures/`（`generate.py` 生成，`manifest.json` 记录 sha256/provenance/版本）
分子为 L-丙氨酸 `C[C@H](N)C(=O)O`（有手性中心），保证每次 round-trip 可验证立体身份。

| 文件 | 格式 | provenance | 说明 |
|---|---|---|---|
| `alanine.stereo.v2000.mol` | molfile | `rdkit` | RDKit 写出，含 2D 坐标与楔形立体 |
| `alanine.stereo.v3000.mol` | molfile | `rdkit` | 同上，V3000 |
| `alanine.stereo.smi` | smiles | `rdkit` | 解析时生成 2D 坐标（`coordinate_origin=generated`） |
| `indigo.alanine.cdx` | cdx | `indigo-writer` | Indigo 1.27.0 `b64cdx()` 写出的**真实 CDX 字节**，非 ChemDraw 抓取 |
| `indigo.alanine.cdxml` | cdxml | `indigo-writer` | Indigo `cdxml()` 输出 |
| `indigo.alanine.mdlct` | mdlct | `indigo-writer` | Indigo `saveMDLCT()` 输出，**MDLCT 框架的参考实现** |
| `constructed.multi.mdlct` | mdlct | `constructed` | 两个 CTAB 拼接（`pack_mdlct`），验证多记录 |
| `constructed.prefixed.mdlct` | mdlct | `constructed` | 带可选 `MDLCT` 字面前的构造样本 |

**明确区分**：本机**没有任何 ChemDraw 剪贴板抓取的字节**。上表 `indigo-writer` 是格式合规的参考实现输出，`constructed` 是按文档规则手工组帧的样例 —— 两者都**不是真实 ChemDraw 抓取**。真实抓取（CDX/MDLCT 回读）仍是环境阻塞项（见 §7）。

## 3 · 解析（切片已完成，门禁通过）

`chemex_local.clipboard.parse` + `providers`

- `parse_clipboard_payload(format, content_bytes) -> StructureCandidate`：`cdx` 走 Indigo `loadMoleculeFromBuffer`，`cdxml` 走 Indigo `loadMolecule`，`molfile`/`smiles` 走 RDKit（molfile 失败时 Indigo 兜底并记 warning）；`auto` 由签名/文本判定。
- 成功不变量：`molblock_v3000` 为真实 V3000 CTAB 且以 `M  END` 结尾、RDKit 可回读为同一 canonical SMILES；`canonical_smiles` 为 RDKit 异构 canonical；`input_sha256 = sha256(原始字节)`；`confidence=null`；`depiction` 按契约填 `basis:native`。
- 坐标与立体：Molfile 逐原子坐标完全一致；CDX/CDXML 经 Indigo **归一化平移**（刚性平移，非旋转/缩放），因此测试比较**质心相对坐标 + 两两距离**且同时断言 canonical SMILES 一致（立体身份）；已在测试注释中写明。
- 错误：全部结构化 `ClipboardError`（`invalid_payload`/`provider_unavailable`），提供 `parse_clipboard_payload_safe` 直接返回五字段信封；32 MiB 上限。

## 4 · MDLCT 解包（切片已完成，门禁通过）

`chemex_local.clipboard.mdlct`

- **实测框架**（用 Indigo 1.27.0 `saveMDLCT` 的真实输出验证）：**逐行 Pascal 字符串**——1 字节长度（0 表示空行）+ 该长度的字节，**行间无换行符**；一个 CTAB 在 `M  END` 记录结束；多结构拼接，可选 `$$$$` 分隔；无 magic 头，允许可选字面量 `MDLCT` 前缀（剥离并记 warning）。
- `unpack_mdlct(bytes) -> dict[format_name, bytes]`：首文档键 `"molfile"`，后续 `"molfile#2"`…；值为 LF 结尾的普通 Molfile。
- `unpack_mdlct_detail` 额外返回 `record_count/header_stripped/warnings`；`pack_mdlct` 为逆操作（行长 >255 直接报错，不静默切分化学内容）；`is_mdlct` 为严格探针。
- 容错：`MDLCT` 格式名下的内容若不是 Pascal 框架，原生桥会带 warning 重试为文本（不静默丢弃）。

## 5 · Windows 原生桥（切片已完成，门禁通过 = 假后端 + opt-in skip）

- `native.py`（编排：读优先级 CDX → MDLCT → ChemDraw Interchange Format → CF_UNICODETEXT；`NativeClipboard` 仅在显式调用时 `OpenClipboard`）；`win32_backend.py`（pywin32 封装，**所有 pywin32 import 都在方法内延迟执行**；`native_probe()/native_available()` 不抛异常；缺失时 `provider_unavailable` 503 + 精确原因）。
- 写入**先验证再上剪贴板**：CDX 经 Indigo 回读、MDLCT 经解包回读，二者 canonical SMILES 必须一致；验证失败的载荷带 warning 丢弃，绝不盲写；标准文本通道（`CF_UNICODETEXT`，内容为 V3000 Molblock）始终写入。
- 测试用 `FakeClipboardBackend` 覆盖枚举/读优先级/文本回退/写验证，**不触碰用户真实剪贴板**；真实剪贴板与 ChemDraw 验收在 `test_native_live.py`，`-m native` + `CHEMEX_NATIVE_CLIPBOARD_TESTS=1` 显式 opt-in。

## 6 · 文件清单

**服务端实现（`apps/local/chemex_local/clipboard/`）**

| 文件 | 作用 |
|---|---|
| `errors.py` | `ClipboardError`（code/message/details/status + 五字段 `to_envelope`）、`UnsupportedContent`、`ProviderUnavailable`（503）；code 白名单来自 `contracts/v2/schemas/api.error.schema.json` |
| `formats.py` | `classify_clipboard_text` / `classify_clipboard`（带 evidence）/ `detect_content_format`；CDX 二进制签名分支 |
| `providers.py` | RDKit + Indigo 适配（惰性 import）、canonical SMILES、V3000 序列化、`structure_candidate` 组装；Indigo CDX 读写（`b64cdx` 内存路径，绕开非 ASCII 路径的 Indigo C API 失败） |
| `parse.py` | `parse_clipboard_payload` / `parse_clipboard_payload_safe` / `parse_mdlct_content`；32 MiB 上限；UTF-8/UTF-16 BOM 文本解码 |
| `mdlct.py` | MDLCT 解包/打包/探针（Pascal 记录框架） |
| `win32_backend.py` | pywin32 封装：`ClipboardBackend` 协议、`PyWin32Backend`（**全部 pywin32 import 在方法内延迟**）、`native_probe()/native_available()` |
| `native.py` | 编排：`NativeClipboard`（显式 open/close）、读优先级、`build_write_plan`（先验证）、`read_native_candidate`、`write_native_structure` |
| `routes.py` | `register_clipboard_routes(app, workspace, *, backend=None)`：`POST /chem/parse`、`POST /clipboard/native/read|write`、`GET /clipboard/native/formats`（后者为 W2-C 扩展） |
| `__init__.py` | 单一 import 面（导入包不会打开剪贴板、不会 import pywin32/FastAPI） |

**测试与字节 fixture（`apps/clipboard/`）**

| 文件 | 作用 |
|---|---|
| `pytest.ini` | 注册 `native` marker（本文件使 `apps/clipboard` 成为 rootdir；仓库根没有 pytest 配置） |
| `conftest.py` | 把仓库根与 `apps/local` 加入 `sys.path` |
| `tests/conftest.py` | `fixture_bytes` / `manifest` fixtures |
| `tests/test_classify.py` | 21 例：优先级、CDXML 压过内嵌 Molfile、SMILES 含 `V3000` 不误判、计数行深度、CDX 签名、结构化错误 |
| `tests/test_parse.py` | 22 例：五种 fixture 的 JSON-Schema 校验、V3000 可回读、`input_sha256`、坐标/立体保持、auto 检测、错误路径 |
| `tests/test_mdlct.py` | 14 例：参考实现字节解包、多 CTAB、`MDLCT` 前缀、截断/缺 `M  END`/超长行错误 |
| `tests/test_native.py` + `tests/fake_clipboard.py` | 17 例：假剪贴板后端覆盖枚举/读优先级/文本回退/写验证/503 契约（**不触碰真实剪贴板**） |
| `tests/test_routes.py` | 14 例：`/chem/parse` multipart、native read/write 假后端、503 信封、路由前缀 |
| `tests/test_native_live.py` | 4 例 `-m native`：真实剪贴板（opt-in）+ ChemDraw 抓取/粘贴验收（阻塞，精确 skip） |
| `fixtures/generate.py` + 8 个字节文件 + `manifest.json` | 可重现生成并自校验 fixture |

**Web（`apps/web/src/clipboard/`）**：`classify.ts`（浏览器侧同优先级判定 + evidence）、`copyStructureAsText.ts`（`buildCopyText` + `navigator.clipboard.writeText`，结构化错误码）、`usePasteStructure.ts`（`ClipboardEvent.clipboardData` → 分类 → `parseStructure`；无法识别的粘贴不拦截）、`index.ts` barrel。
**Web 测试（`apps/web/tests/w2_clipboard/`）**：`classify.test.ts`(11)、`copy.test.ts`(8)、`paste.test.tsx`(7)，共 26 例。

## 7 · 门禁真实输出（本机实测）

| 门禁 | 命令 | 真实结果 |
|---|---|---|
| W2-C 非原生 | `& $PY -m pytest apps/clipboard/tests -q -m "not native"` | **88 passed, 4 deselected**（EXIT=0） |
| W2-C 原生（预期 skip） | `& $PY -m pytest apps/clipboard/tests -q -m native -rs` | **4 skipped, 88 deselected**（EXIT=0，逐条原因见 §8） |
| Web 剪贴板单测 | `& $NODE $PNPM -C apps/web exec vitest run tests/w2_clipboard` | **3 files / 26 tests passed** |
| Web 全量单测 | `& $NODE $PNPM -C apps/web run test` | **19 files / 143 tests passed**（含 W1/W2-A/B/D 现存用例） |
| V1 Python 未退化 | `& $PY -m pytest tests/chemistry tests/skill tests/regression -q` | **143 passed**（基线 143，未退化） |
| W1-A 本地核心未破坏 | `& $PY -m pytest apps/local/tests/w1_core -q` | **134 passed**（W1-A 基线 133，W2-A 另加 1 例；非本任务改动） |
| Web 类型检查（范围内） | `& $NODE apps/web/node_modules/typescript/bin/tsc --noEmit -p apps/web/tsconfig.json` | `src/clipboard/**` 与 `tests/w2_clipboard/**` **0 error**；全项目 16 error 全部来自 W2-B 的 `tests/w2_editor*`（缺 `@types/node`，不在本作用域） |

> 说明：`pnpm run test -- tests/w2_clipboard` 在本机 pnpm 11 + vitest 4 下会跑全量 19 文件（参数未作为路径过滤生效），
> 因此用 `pnpm exec vitest run tests/w2_clipboard` 得到 3 文件/26 例的定向结果；两者都通过。

## 8 · 环境阻塞项与每条 skip 原因（`-rs` 原样）

1. `test_native_live.py:68` 与 `:82` —
   `live-clipboard test is opt-in: set CHEMEX_NATIVE_CLIPBOARD_TESTS=1 to allow reading/writing the real desktop clipboard (the test overwrites the current clipboard contents)`
   原因：真实剪贴板读写会**覆盖用户桌面剪贴板**，必须显式 opt-in；测试代码本身不碰真实剪贴板。注意 **pywin32 在本会话中已安装（`pywin32==311`）**，
   `native_available()` 现在可以为 True —— 简报里“无 pywin32”的事实已因本次探测而改变，此处不谎报为“缺 pywin32”。
2. `test_native_live.py:89` —
   `no ChemDraw-captured CDX/MDLCT bytes exist on this machine: ChemDraw 2020 is installed but cannot be scripted for copy (GUI COM unlicensed); the ActiveX control returns CDX only as a proprietary encoded string and crashes on SaveAs(.cdx); fixtures/chemdraw-captured/ is absent by design, so real-capture round-trip stays environment-blocked`
   原因：**没有任何 ChemDraw 剪贴板抓取字节**；无法把 Indigo 参考字节冒充成 ChemDraw 抓取。
3. `test_native_live.py:96` —
   `manual acceptance item: launch ChemDraw 2020 (20.0.0.41) on an interactive desktop and paste from ChemEx; this agent session has no desktop interaction, and ChemDraw's GUI COM class is unlicensed (CLASS_E_NOTLICENSED 0x80040112), so the target-version paste round cannot be automated`
   原因：目标 ChemDraw 版本粘贴验收是**人工验收项**，本会话无桌面交互；ChemDraw GUI COM 未授权（0x80040112）。
4. 第 4 条 skip 同 1（另一条 live 测试）。

**ChemDraw 探测结论（如实记录）**：ChemDraw 2020（`ChemDraw.exe` 20.0.0.41）**已安装**，与本任务简报“无 ChemDraw”不符。
`ChemDraw.Application` COM 返回 `CLASS_E_NOTLICENSED`；`ChemDrawControl20.ChemDrawCtl` 可 Dispatch 并可用
`SetData('chemical/x-mdl-molfile', …)` 载入 Molfile、`GetData` 回吐 ChemDraw 生成的 Molfile，但 CDX 只以 ChemDraw 私有编码字符串返回
（非 `VjCD0100` 原始字节，本地无解码器），`SaveAs(.cdx)` 使控件进程崩溃。故**真实 CDX 字节抓取仍未完成**。

## 9 · 构造样本 vs 参考实现 vs 真实抓取（结论）

- **真实 ChemDraw 抓取**：**0 个文件**（阻塞，见 §8）。
- **参考实现字节**：`indigo.alanine.cdx` / `.cdxml` / `.mdlct` —— 由 Indigo 1.27.0 官方 writer 写出的真实格式字节（可被 Indigo 读回），但**不是 ChemDraw 写的**。
- **构造样本**：`constructed.multi.mdlct`、`constructed.prefixed.mdlct` —— `pack_mdlct` 按文档规则组帧，用于覆盖多 CTAB/可选前缀。
- **真实化学数据**：所有 fixture 的 2D 坐标与立体身份来自 RDKit 2D 布局的真实 L-丙氨酸结构（非占位分子），测试断言坐标几何 + canonical SMILES 双保持。

## 10 · 集成请求（Lead 需要动的文件）

1. **`apps/local/chemex_local/api/routes.py`（必需，仅 2 行）**：
   ```python
   from ..clipboard.routes import register_clipboard_routes   # 顶部 import 区
   ...
   def register_routes(app, ws=None, ...):
       ...
       register_clipboard_routes(app, workspace)              # 在 workspace 解析之后
   ```
   `register_clipboard_routes(app, workspace, *, backend=None)` 自带信封与错误处理，不需要改 `app.py`、不需要改 `errors.py`。
   （我未修改 `api/**`；已核对当前 `routes.py` 里没有 `clipboard` 字样。）
2. **`apps/local/pyproject.toml`（建议）**：新增 optional 依赖组，便于本机/CI 复现：
   ```toml
   [project.optional-dependencies]
   clipboard = [
     "rdkit>=2024.3",          # 已由运行时提供；显式声明更稳
     "epam.indigo>=1.27.0",    # CDX/CDXML 解码与 CDX 写入验证（缺失时 cdx/cdxml 返回 provider_unavailable）
     "pywin32>=306; sys_platform == 'win32'",  # 原生桥（缺失时 graceful 503）
   ]
   ```
   代码在缺少 Indigo/pywin32 时**优雅降级**，不加依赖也能跑非原生门禁。
3. **`GET /clipboard/native/formats`** 是我新增的扩展端点（不在冻结契约 3.3 内），供 UI 启用/禁用“从 ChemDraw 导入/复制到 ChemDraw”按钮；若不希望扩展，可只在 `register_clipboard_routes` 里删除该 4 行，不影响其余端点。
4. 前端接入（W2-B 编辑器）：从 `apps/web/src/clipboard` 取 `usePasteStructure` / `copyStructureAsText`，把 `onCandidate` 接到编辑器的 `loadCandidate`；粘贴来源格式由 `classifyClipboardText` 的 `evidence` 提供，便于显示提示。

## 11 · 未达标项与遗留风险（不谎报）

1. **真实 CDX/MDLCT 抓取与目标 ChemDraw 版本粘贴验收未完成**（环境阻塞，见 §8）：fixture 不是 ChemDraw 抓取的字节；`-m native` 4 条沿用精确 skip。
2. **pywin32 真实剪贴板往返未实测**：测试用 `FakeClipboardBackend` 覆盖编排逻辑，真实 `OpenClipboard/SetClipboardData` 路径只做了代码审查 + 不可用时的 503 契约测试；本机已装 pywin32，但为了不覆盖用户剪贴板未自动跑（opt-in 可跑）。
3. **CDX 经 Indigo 往返会把坐标做刚性平移**（Indigo CDX writer 归一化原点，已实测）：几何/立体不变，但绝对坐标不逐字节相等；若下游需要“与 ChemDraw 屏幕位置一致”，需在陈列表签署前补一条 ChemDraw 真实坐标基线对比。
4. **浏览器侧 SMILES 判定是保守启发式**（`V3000` 字样的片段可能被判为 smiles 形状），服务端 RDKit 才是权威，非法内容返回结构化 `invalid_payload`；不构成 Molfile 误判（测试覆盖）。
5. **CDXML 解析依赖 Indigo**：未装 Indigo 时 `cdxml/cdx` 返回 503 `provider_unavailable`（不会尝试用 RDKit 假装解析）。
6. Web 全项目 `tsc --noEmit` 有 16 条错误，全部在 W2-B 新测试（`tests/w2_editor*` 缺 `@types/node`），不在本作用域；本任务的 `src/clipboard/**` 与 `tests/w2_clipboard/**` 0 error。
