# ChemEx V1.1（旧版引擎接线 + 精简版）

独立文献反应提取、证据追溯与人工审核内核。运行时**直接接线**只读旧仓库 `dsh-plugin-chemdata`
（`apps/local/chemex_local`、`apps/ocsr`、`skills/chemdata/scripts`）里已验证的 PDF/剪贴板/OCSR/
化学名称能力；旧仓库可用 `CHEMEX_LEGACY_DIR` 覆盖（默认工作区兄弟目录）。

当前生产 Python（`chemex/*.py` 16 模块）合计 **2,226 物理行**；新增能力主要集中在
`legacy.py`（旧模块懒加载桥）、`chem.py`（RDKit retro-[3+2] 与成环/成断键图比对）、
`auto_extract.py`（旧 docindex + OPSIN 自动抽取）、`autostart.py`（当前用户静默自启）、
`conditions.py`（heuristic 与 legacy-auto 共用的唯一条件/溶剂解析器，P2-1）。

## 安装与依赖

Python ≥3.11、RDKit、PyMuPDF、Pillow；旧引擎接线额外需要 `pypdfium2`（已安装 5.15.2）、
`pywin32`（本机可用）、`epam.indigo`（CDX/CDXML/Indigo 编码，已安装 1.49.0）。OPSIN 使用旧仓库
`_data/v015/opsin/opsin-cli.jar` 与本机 Java；OCSR 真实推理需要 MolScribe（当前未安装，
端点明确返回 503，不返回桩结构）。

```powershell
python -m pip install -e ./chemex
python -m chemex --version
```

## 本机审核：无口令、静默自启、窗口内完成

- 服务只绑定 `127.0.0.1:8765`。**已删除** 8 位口令、一次性启动 token、Cookie 会话、`/api/unlock` 与前端解锁页。
  POST 写接口仍校验回环 Host + 同源 `Origin`；`/api/chemdraw/paste`、`/api/ocsr` 只在用户打开的
   回环工作台使用。确认仍由 `apply_review_patch` 唯一写入口完成，`trusted=True` 只在回环服务器收到
   同源 confirm 请求时传入；CLI/Skill 无确认入口。
  - **信任边界（准确表述）**：`trusted=True` 是进程能力，不是认证凭据。Host/同源 Origin 校验能有效
    阻止外部网页写入，但**不能**阻止本机其他进程伪造回环 Origin 调用 confirm，且 `reviewer` 由客户端
    提供。因此 `human_confirmed` 是“本机回环信任边界”下的程序性记录，不是人工审核的密码学证明；
    下游不得把它当作独立人审证据（如需强证明须引入独立认证/签名）。
- **当前用户登录静默自启**：`python -m chemex autostart install` 在
  `HKCU\Software\Microsoft\Windows\CurrentVersion\Run` 写入 `ChemExReviewWorkbench`，命令用
  `E:\Anaconda\pythonw.exe -m chemex editor --port 8765 --data-dir ... --vault-dir ... --no-browser`。
  `serve_editor` 先探测健康端点，同一端口重复启动直接退出 0（保留首进程）；`pythonw` 无控制台窗口。
  一键卸载：`uninstall_autostart.bat`（实测先卸载后重新注册；当前已注册）。
- 手动启动/打开：根目录 `start_review.bat`（或 `python -m chemex editor --rxn RXN-…`）。
- Obsidian：左侧打开只读卡 `30_Reactions/RXN-*.md`（阅读视图），右侧打开 `审核工作台.md`（内嵌
  `http://127.0.0.1:8765/` iframe）。卡片无 Meta Bind 控件、无 YAML 回写、无 `review_decision`；
  结构图是 RDKit `MolDraw2DSVG` 矢量 `.svg`。

### 工作台能力

- 待审列表/搜索/状态筛选、上一条/下一条、原文证据裁图+引用、字段表单、保存草稿/两步确认/标记需修/
  排除（需原因）/重提取请求。切换反应复用同一个 Ketcher iframe（只发 `set-smiles/get-smiles`，不重载资源）。
- SMILES 快捷粘贴框（反应物/产物 → 拼装 reaction SMILES → Ketcher → 取回）。
- **ChemDraw 粘贴**（旧版 v2 clipboard 解析器）：`POST /api/chemdraw/paste` 支持
  `{"text":"..."}`（CDXML/Molfile/SMILES）或省略 text 直接读取 Windows 原机剪贴板（CDX/MDLCT/
  ChemDraw Interchange Format，经旧 Win32 backend + Indigo 解码）。已验证本机真实剪贴板写入/回读
  `CDX`/`MDLCT`/`CF_UNICODETEXT` 并以 `provider=indigo` 解析复杂全合成结构。
- **OCSR 入口**：`POST /api/ocsr` 调用旧 `chemex_local.ocsr.load_ocsr_core()`/`recognize_image`；
  当前 `molscribe=false` 时先返回 503 与 provider 状态，不把旧 core 的 stub 占位当结果保存。
  旧 core 试跑会返回带 `stub_provider: no real model` 警告的占位物，仅作可用性证据。

## 提取链与盲测

- 原有 `extract` 入口与 `--extractor heuristic` 保留；新增 `--extractor legacy-auto`（无手写种子）：
  1. 原始 PDF 经 PyMuPDF 解析缓存 → 旧 `docindex.build_index` 识别命名产物块、实验段与表格 yield；
  2. 旧 `name2structure` 批量 OPSIN 解析英文系统名；旧 `normalize.parse_yield` 提取产率 basis；
  3. RDKit retro-[3+2] 模板将 isoxazoline/isoxazolidine 产物拆为 nitrone + alkyne/alkene 反应物
     （含分子内/并环情形），并用 RDKit 图比对自动填写 `formed_bonds/broken_bonds/formed_ring_sizes/
     target_carbocycle_sizes/ring_assignment`；`RXNMapper` 未安装，未调用。
  4. 证据裁图优先走旧 `document/pdf.py`（pypdfium2 页面渲染/归一化裁图），不可用时回退 PyMuPDF。
- 生产已入库的两篇 cohort73 盲测（无种子，manifest 只是 PDF 列表）：
  - `W2809666754`（全合成，Tier-1）：2 文档/115 页，2 个主文文本块候选（77%、57%），结构 0（旧 docindex
    未从该 SI 识别出系统名称）；详见报告。
  - `W2176528826`（方法学，Tier-2）：3 文档，提取 25/26 个 Table 2 命名产物（yield 全部匹配），
    22 条完整 valid 反应（OPSIN+retro 模板），3 个 OPSIN 失败保持 unresolved，1 个（4y）未检出。
- `W4401793206` 的 49 条已有产物全部经 RDKit retro-[3+2] 补全为 `reactants>>products` valid 结构；
  SI 中没有 nitrone/alkyne 反应物的系统英文名（仅产物名/编号），因此 49/49 用通用模板展开。每条形如
  2 个新成键、2 个键级变化（N=C、C≡C）、一个新 5 元环、新碳环 []；无歧义（歧义会加 `RING_ASSIGNMENT_AMBIGUOUS`，
  工作台以黄色 `attention` 标记）。

## 数据布局与状态

```text
02_reactions/chemex.sqlite3         WAL；documents/series/reactions/evidence/reviews + v_reactions_v1
02_reactions/backups/               补全前 Backup API 快照
02_reactions/parsed_raw/<key>/      解析缓存 + legacy_docindex.json
02_reactions/drafts/<key>.json      提取缓存（legacy-auto 版本 provider 进入 key）
02_reactions/assets/crops|structures/  pypdfium2 裁图（新）与 RDKit SVG（内容哈希）
02_reactions/blind_tests/<paper>/manifest.jsonl   两篇盲测+额外全合成复现的原始 PDF 清单
03_obsidian_vault/审核工作台.md      右侧 iframe 入口（无口令）
03_obsidian_vault/30_Reactions/RXN-*.md  只读卡（由 render_card 在写入成功后刷新）
90_Assets/chemex/legacy_ketcher/     共享 Ketcher 静态资产（代码包外）
```

当前生产（2026-12-16）：15 文档、10 series、81 反应、168 证据、49 条 reviews（全为 W440 规则补全的
`draft_edit`，非人工）、`human_confirmed=0`；结构 valid 71（W440 49 + W217 22）、unresolved 10；
`v_reactions_v1` 81 行；`journal_mode=wal`。生产 `reviews` 中的补全来源为
`w440-structure-completion`，不能当作人工 proof；Skill/CLI 不会传 `trusted=True`。

## 测试与证据

- 当前回归（`chemex/`）：`python -m pytest -q -p no:cacheprovider tests` → **67 passed, 2 skipped**；
  `node --test static/js/fields.test.mjs` → **8 passed**。覆盖产率账本（含 Python / fields.js / 旧 `parse_yield`
  三端 parity 表：`quant.` 采用旧引擎惯例 ≈100% 并打 `convention_quantitative_as_100` 警告、`ca.` 打
  `approximate_value`、`no reaction` 为 V1.1 新增 outcome）、共享条件解析（DCM/dichloromethane → `CH2Cl2`）、
  结构校验 flags 写入（`validate_structure()[1]` 不再被丢弃，unresolved 行统一带
  `STRUCTURE_INCOMPLETE`/`STRUCTURE_UNRESOLVED_NO_SMILES`/`STRUCTURE_NEEDS_REVIEW`）、
  以及原有：
  结构/环分析、WAL/备份/VIEW、缓存损坏恢复与 SQLite 优先、剪切板/旧桥、无口令回环+Origin、ChemDraw/
  OCSR 端点、编辑→确认→单卡刷新→导出、重提取不覆盖等。
- 旧仓库测试（只读旧仓库，未改文件）：安装 `pypdfium2` 后 **232 passed, 1 failed, 2 skipped**；
  唯一失败是原有 `test_p05_reaction_ids_and_legacy_match_golden_fixture`（历史数据断言，与本轮无关）；
  原 8 个 document 失败已恢复通过。旧 clipboard 套件 **88 passed, 4 skipped**（需 Indigo 已装）。
- 详细报告：[reports/legacy_integration_report.md](reports/legacy_integration_report.md)
  （含复用模块清单、最终行数、盲测质量、W440 统计、ChemDraw/OCSR/自启/litrxn freeze 实测证据）。
  该报告与 [reports/WORKBENCH_REGRESSION_20261216.md](reports/WORKBENCH_REGRESSION_20261216.md) 为历史快照，
  最新收口以 `60_reports/FINAL_CLOSURE_ACCEPTANCE_20261216.md` 为准。
- 历史报告：[reports/refactor_report.md](reports/refactor_report.md)（前一次只读卡/Cookie/SVG 重构）、
  [reports/acceptance_report.md](reports/acceptance_report.md)（更早基线）、legacy_inventory/reuse_plan。

## 边界说明

- 未安装 MolScribe/torch 推理环境：OCSR 入口已接回旧 core，但真实识别不可用，UI 不返回占位物。
- ChemDraw 剪贴板实测用旧仓库 CDX/MDLCT 夹具与旧版 Indigo/RDKit 生成并验证的复杂结构，不是实际
  ChemDraw 应用导出的截屏；真实 ChemDraw 应用的剪贴板格式属于 Indigo native bridge 已验证的同一 CDX/MDLCT 路径。
- 未调用 RXNMapper（未安装）；成键/成环自动分析使用 RDKit 模板/图比对，歧义标记保留待人工。
- 旧仓库有原本未提交改动，本轮未修改旧仓库代码或数据；生产记录仍 0 条人工确认。

## 审核工作台 1.4（Obsidian 宿主适配）

- 同一 `http://127.0.0.1:8765/` 入口改为共用外壳双视图：**反应数据** / **结构重绘**。旧独立页与
  Obsidian iframe 共用 `static/workbench.html`（`/`、`/edit`）；前端拆为 `static/js/*.js`，无新框架、
  无 npm 构建步骤。队列改为编号锚定浮层；数据页只让正文滚动，重绘页固定导入栏/编辑器/状态栏。
- 新增只读预览与**只写结构**接口：`POST /api/structure/preview` 与 `POST /api/reaction-structure`；
  后者经现有 `review.apply_review_patch(decision="draft_edit", changes={"reaction_smiles": ...})`
  单写入口落库，**不会确认通过，也不会提交/丢弃其他未提交字段草稿**，成功后返回刷新后的权威记录
  与 revision。`GET /documents/<doc_id>` 仅提供本数据目录登记 PDF 的只读定位；`POST /api/ocsr/image`
  复用旧 OCSR，在 MolScribe 未安装时明确 503，不返回占位结构。
- Ketcher 仅在首次进入结构重绘且有尺寸后加载一次；消息桥支持 `set-smiles/get-smiles/clear/resize/
  get-content` 等，resize 调用已安装版本的 `editor.render.resizeViewBox()`（不 fit、不重载、不覆盖
  内容），程序加载后调用 `editor.clearHistory()`。文字抽屉显式区分「画布 → 文本」「文本 → 画布」，
  两边都改动时先选择方向；三段（含试剂）SMILES 不压缩为双箭头。
- Obsidian 宿主限宽根因是阅读模式的 `--file-line-width:700px` / `.markdown-preview-view` 的 sizer
  `max-width:700px`、`padding:32px`，以及 sizer 的内联 `min-height` / `padding-bottom`；仅给 iframe
  `width:100%` 无法突破父级。生成器 `chemex/workbench_note.py` 给 `审核工作台.md` 添加专属
  `cssclasses: [chemex-workbench-host]` 与 `iframe.chemex-workbench-embed`，并安装/启用专属
  `.obsidian/snippets/chemex-workbench-host.css`；不关闭全库可读行宽、不改其他 iframe/反应卡。

  ```powershell
  # 只定向更新工作台笔记/snippet；重复运行幂等（实际旧笔记迁移只需一次 --replace-body）
  python -m chemex note --vault-dir 03_obsidian_vault --port 8765
  # 若需把旧的长排障段迁移为紧凑模板：
  python -m chemex note --vault-dir 03_obsidian_vault --port 8765 --replace-body
  # 隔离数据副本上跑真实 Chrome UI 验收（不写生产库）：
  dp4plus\python.exe chemex\scripts\verify_review_workbench.py --server-python E:\Anaconda\python.exe
  ```

- 验收证据在 `reports/WORKBENCH_REGRESSION_20261216.md`、`reports/workbench_ui_verification.json`、
  `reports/obsidian_host_after_metrics.json` 及对应截图；以本机实际安装的 Ketcher 3.21.0 与
  Obsidian 桌面进程实测。详见报告中的真实/模拟边界和未测项。
