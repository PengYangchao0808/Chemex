# ChemEx 变更记录

## 2027-01-01 · 单页盲检退役，统一库开放审核

- 删除独立单页盲检 `workbench/static/p6c_blind_review.html`、`blind.css`、`scripts/p6c_blind_review.py`、`scripts/p6c_finalize.py`、`workbench/blind_review.py`、`engine/blind_sample.py` 及对应 2 个测试。
- 移除 `/blind` 页面、`/api/packet`、`/api/save`、`/images/...` 与顶栏「盲检」入口；`/blind` 302 → `/?review=1`。
- `build_unified_library.py` 将统一库全部 101 篇标为 `ready_for_review`（`m4_frozen=false`），并新增重建护栏（已有人工裁决默认拒绝，需 `--allow-rebuild-reviews`）。
- `chemex editor` 默认使用 `data/unified_reactions` 并自动挂载 `.cache/chemex/v23_review`；新增 `--state-dir`、`--v23-store`。
- 旧 `blind_review_all10/` 与 `p6c_state/` 原样封存；不再要求 25+12 盲检答案，`record_p6_gate` 不再校验盲检样例。

## 2026-12-27 · 审核工作台 UI 1.1.0

P6-C 独立审核页统一使用 Figure-3 双栏。旧书签保留论文、筛选和反应定位，忽略布局参数。文献队列、候选状态、灯色和结构来源统一从“返回列表”进入。原三栏的最后一个版本保留在本地标签 `ui/v1.0.0`。v2.3 独立库、嵌入面板和盲检数据保持独立。

## 2026-12-24 · P6-C

按论文保存反应图，统一 8765 审核和 M4 门禁。历史实现保留在两仓库的 archive/v1-to-p6c-pre-cleanup 标签。

## 历史说明存档

下文保留原始版本的记录，命令已退役，当前操作见 README。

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
- Obsidian：`03_obsidian_vault/审核工作台.md` 只保留启动与跳转 `http://127.0.0.1:8765/` 的简洁入口
  （独立打开 + 可选 iframe 嵌入整页双栏应用）。**不再**引导用户把 `30_Reactions/RXN-*.md` 只读属性卡
  与右侧工作台分屏拼装；审核在独立 Web 应用的左侧 PDF.js 原文与右侧审核面板内完成。只读卡仍由
  写入路径自动刷新（RDKit `MolDraw2DSVG` 矢量 `.svg`），无 Meta Bind 控件、无 YAML 回写、无 `review_decision`。

### 工作台能力

- **一体化左右双栏（4.0 · Apple HIG Bento 终版）**：左 48% 内置本地 PDF.js 3.11.174 原文阅读（Main / SI、Range 流式加载、标准
  Canvas + TextLayer），右 52% 为「自适应反应式画布 + 两行 Bento 指标 + 分层条件试剂 + 底部毛玻璃操作条」。旧「原文证据 Crop 网格」与
  「提取备注」独立卡片均已移除：原文证据由底部 `产率 · SI p.3` 等彩色定位锚点承担，结构只进灯箱放大；高亮是临时 DOM 叠加层，PDF 永不改写。
- **右栏零空窗（`workbench.css` 的 v4 层；P5 M1 已把 v3/v4 合并为单文件）**：`#reviewBody` 为 flex column，解析态画布 `flex:1 / min-height:220px / max-height:44vh`
  （1440×900 实测 337px，较 v3 的 294px 多 43px）；下方两行 6 列网格——第一行 2 张结果卡（Yield；Selectivity，ee/dr 用极浅灰角标），
  第二行 3 张常驻工况卡（温度 TEMP / 时间 TIME / 规模 SCALE）。`#metricsGrid` 与更大号的 14px 条件胶囊 `flex-shrink:0`，最后一张卡到
  dock 仅 12px；`#reviewBody` 在 1440/1280 下 `scrollHeight == clientHeight`，页面无滚动条。结构缺失保留 64px 琥珀条，并把释放高度变成
  「补全结构，再确认」引导卡（可打开结构编辑），中段无空洞、表单仍贴住 dock。
- 顶栏收敛为 44px：`ChemEx + 返回列表`、居中 `< n / N >` 分页、少量统计；论文/状态筛选移入「反应队列」对话框。审核区顶栏 = RXN 编号 +
  角色标签（底物拓展 / 关键步骤…，点击可改）+ 可读状态 + `ⓘ 溯源` + `···` 菜单（保存草稿 / 审核备注… / 标记需修 / 排除 / 查看原始 JSON / 请求重跑提取 / 重置未保存修改）。
  溯源 popover 在 flags 非空时带 6px 琥珀点，悬停预览、点击固定，内含全部异常说明、机器提取备注与通用条件备注；Esc / 点外关闭。
  正常态无边框，hover / 聚焦显示淡蓝环。证据锚点悬停脉冲、点击跳转 / 闪烁，并支持拖拽分屏、亮 / 暗主题与键盘优先流程。
- 零阻力原地录入：点击温度 / 时间 / 规模卡或指标值 → 原位输入（自动全选）。温度 / 时间卡下方浮出快捷微按钮
  `r.t. / 0 °C / 30 °C / reflux`、`12 h / 24 h / 36 h / overnight`；定性词按字面保存（不猜数字）。Enter 提交本地并 blur（dirty），
  Esc 恢复聚焦前快照，Tab 温度→时间→规模、Shift+Tab 反向；`ee` / `dr` 同款点击编辑。条件胶囊点击变为行内编辑器（保存 / 删除 / 取消），
  每行 `+` 与原位 `+ 添加` 用同一入口新增；`reagents` 扁平列表与规模同时写 `conditions` 及顶层，随草稿 / 确认落库。
- 快捷键：`Ctrl/⌘+Enter` 打开两步确认，勾选后确认成功自动切到下一条；`S` 跳过（未保存时先提示）；
  `Ctrl/⌘+S` 保存草稿；`E` 编辑结构；`F` 标记需修；`R` 排除；`B` 打开队列；`A` 仍可打开确认弹窗但不绕过勾选。
  切换反应复用同一个 Ketcher iframe（只发 `set-smiles/get-smiles`，不重载资源）。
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
03_obsidian_vault/审核工作台.md      单一入口：启动/跳转双栏工作台（无口令）
03_obsidian_vault/30_Reactions/RXN-*.md  只读卡（由 render_card 在写入成功后刷新）
90_Assets/chemex/legacy_ketcher/     共享 Ketcher 静态资产（代码包外）
```

当前生产（2026-12-16）：15 文档、10 series、81 反应、168 证据、49 条 reviews（全为 W440 规则补全的
`draft_edit`，非人工）、`human_confirmed=0`；结构 valid 71（W440 49 + W217 22）、unresolved 10；
`v_reactions_v1` 81 行；`journal_mode=wal`。P5 M1 起历史 `reports/` 证据已从 git 跟踪区移至 `_scratch/chemex_p5_archive/reports_pre_m1_20261220/`，下文历史 `reports/...` 链接仅保留名称。生产 `reviews` 中的补全来源为
`w440-structure-completion`，不能当作人工 proof；Skill/CLI 不会传 `trusted=True`。

## 测试与证据

- 当前回归（项目根，统一环境 `.venv\Scripts\python.exe`；markush 用例依赖其中的 molparser）：`.venv\Scripts\python.exe -m pytest chemex/tests -q` → **427 passed, 3 skipped**；
  `node --test static/js/fields.test.mjs` → **9 passed**；`node --test static/js/pdf_geometry.test.mjs` → **13 passed**。
  新增覆盖：Workbench v4 静态守卫与写入契约（2 行 Bento、3 张常驻 scalar 卡、role 分组 14px 胶囊、溯源 / 备注弹窗、无旧 notes 卡 / 旧 condition editor；
  `review._apply_changes` 的 scale/reagents/定性温度时间双写与非法输入拒绝）；原 v3 守卫继续保留并适配（无右侧证据网格、64px 缺失结构条、快捷键/状态文案）。
  其余既有覆盖：PDF Range/HEAD/416 与路径穿越、crop 防穿越、`/api/workbench` 聚合/flag/三态标签、SMILES 合法/非法/单边部分结构实时 RDKit 校验与 SVG、
  bbox→PDF.js viewport 四旋转×多缩放单测；产率账本（含 Python / fields.js / 旧 `parse_yield` 三端 parity 表：`quant.` 采用旧引擎惯例 ≈100% 并打
  `convention_quantitative_as_100` 警告、`ca.` 打 `approximate_value`、`no reaction` 为 V1.1 新增 outcome）、共享条件解析（DCM/dichloromethane → `CH2Cl2`）、
  结构校验 flags 写入（`validate_structure()[1]` 不再被丢弃，unresolved 行统一带 `STRUCTURE_INCOMPLETE`/`STRUCTURE_UNRESOLVED_NO_SMILES`/`STRUCTURE_NEEDS_REVIEW`），
  以及原有结构/环分析、WAL/备份/VIEW、缓存损坏恢复与 SQLite 优先、剪切板/旧桥、无口令回环+Origin、ChemDraw/OCSR 端点、编辑→确认→单卡刷新→导出、重提取不覆盖等。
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

## P5 M1：三栏候选复核工作台（已退役）

- **唯一正式前端**：`chemex editor`（8765 生产只读审核 / 8766+ 隔离复核）仍由同一个 `workbench.html` 提供；P5 M1 将历史三层样式
  `workbench.css + workbench-v3.css + workbench-v4.css` 合并为唯一 `static/workbench.css`，删除退役层文件与未再引用的旧 `dom.js` / `dialogs.js`；
  旧前端与证据已归档到 git tag `archive/workbench-v1-v3-pre-p5`。历史证据不再随主干跟踪：`reports/` 已整体移至
  `_scratch/chemex_p5_archive/reports_pre_m1_20261220/` 并写入 `.gitignore`。
- **P5 审核模式**：以 `/?review=1` 打开同一前端的 candidate review 视图（数据目录用 `_scratch\chemex_v2_p5\review\02_reactions` 之类的隔离库）。
  三栏：左栏按论文分组显示提取进度/待审/HRMS 冲突，支持 `candidate / needs_review / verified / rejected` 筛选；中栏为完整反应式（底物/反应物 + 条件 + 产物）、
  原始 PDF 裁图与 Ketcher 同视角回画并排、门禁清单、Ketcher 编辑入口与 live recheck；右栏在嵌入 PDF.js 原文与「审计证据」标签间切换，
  集中展示 `review_packet`（如 W440 3oi 的 `mass_match=true / formula_match=false` 与 `C2` 原子差）、逐字引文、`recrop_history`、Agent 1 dispatch、
  人工审核日志。
- **实时化学重算**：`POST /api/review/recheck` 不写库，直接复用 `verify-chem` + 电子质量修正的 `check-hrms`；在结构编辑中「采用此结构并预览」后自动刷新界面
  Δppm、分子式匹配与匹配状态；W2023 T1-01 保持 −4.027 ppm / MATCH，3oi 显示 −0.372 ppm 但 `formula_match=false` / ΔC2。
- **四个真实人工动作**：`确认入库`、`修改后确认`、`退回重提`、`作废` 全部走既有 loopback `/api/apply-review-patch` 唯一写路径，写
  `human_confirmed=1` / `needs_review` / `rejected`、revision 与 `reviews` 审计行；Agent 不代签。隔离 E2E 的 human_confirmed 仅为测试库验收，
  不写入生产 02_reactions。
- **P5 后端**（`chemex/p5_review.py`）：从 P4 artifacts 幂等构建隔离审核库（3 篇 / 25 行：W200 7 + W2023 16 + W440 2；24 candidate / 1 needs_review），
  暴露 `GET /api/review/workbench`、`GET /api/review/reaction`、`GET /api/review/asset` 与 `POST /api/review/recheck`；旧 `/api/workbench` 形状保持不变。
  构建：`.venv\Scripts\python.exe chemex\scripts\build_p5_review_db.py`。
- **M1 验收**：静态+后端回归见 `tests/test_p5_review.py`、`tests/test_p5_review_ui.py`；真实 Chrome E2E
  （`chemex/scripts/verify_p5_review_ui.py`，隔离库与临时端口）**59/59 checks**，结果
  `_scratch/chemex_v2_p5/ui_verify/ui_verification_report.json`，截图 9 张在 `_scratch/chemex_v2_p5/ui_verify/screenshots/`；
  生产 DB SHA-256 前后同为 `350bf476120fa7f1a1e9947d02c56f4c516f5eba0bd11305ce8b68b3ac3114d5`。
## P5 M2：DSH 原生 Skill 状态机与数据缺口（当前）

- **Skill 纳入仓库版本管理**：源文件为 `chemex/skills/chemex-extract-paper/SKILL.md`（P5 主控 Skill，37KB）；
  `python chemex/scripts/sync_skills.py --check` 校验、去 `--check` 同步到工作区 `.agents/skills/chemex-extract-paper/SKILL.md`。
  其他 7 个 Skill 不受影响；两者 SHA-256 一致。
- **4 个确定性状态机 CLI**（`python -m chemex skill-...`）：
  `skill-init --paper <ID> [--no-legacy-structure-cache] [--force]`（Layer 0：PDF → Docling/text index → 90DPI 页图 / SI 编号倒排 → SQLite+JSON 账本）→
  `skill-next --paper <ID>`（输出下一批 DSH 原生子 Agent 任务：kind、labels、doc/page、prompt、image_paths、payload_path、round）→
  `skill-commit --paper <ID> --payload <json>`（逐字引文 grounding、结构化校验、verify-chem / check-hrms / Ketcher render 等确定性门禁，回写账本）→
  `skill-audit-view --paper <ID>`（增量摘要、缺槽位、HRMS/视觉冲突包、审核队列 JSON/MD）。
  状态只写 `_scratch\chemex_v2_p5\skills\<paper>\`；硬编码 `max_repair=2`、`max_macro_rounds=3`；不调用 HTTP VLM、不写生产库、不代签 human_confirmed。
- **数据缺口修复**：
  - HRMS 缓存：`tool_cli check-hrms --cache-db` 使用版本化 key；`HRMS_ELECTRON_CORRECTION_VERSION=electron-correction-v1`、
    `HRMS_ADDUCT_RULE_VERSION=adduct-rule-v1`、`HRMS_CACHE_NORMALIZATION_VERSION=hrms-input-normalization-v1` 全部进入哈希，旧口径（−5.807 ppm）与电学修正（−4.027 ppm）不会互相命中。
  - 旧结构缓存清理：pilot 增加 `--no-legacy-structure-cache` / `--refresh-structure-cache`；P3 缓存结构会被置为待重解（`LEGACY_STRUCTURE_CACHE_INVALIDATED`），不再当作本轮 verified；
    `StructureLoop`/candidate bridge 透传 `structure_refresh_required`。
  - 反应物补齐：`reactant_structure` 升为必填槽；`build_reactant_structure_slots` 与 `apply_reactant_proposals` 支持共享/逐行底物先验、quote grounding、OPSIN/OCSR/模板/视觉 Ketcher 复核、verify-chem 原子平衡，
    只有全过才 VERIFIED；candidate mapping 增加 `reactant_smiles` 等 provenance；缺失/失败保留为明确 gap，绝不手写完整 SMILES。
- **M2 验收**：`tests/test_skill_state.py` 10 项、`tests/test_p5_gaps.py` 14 项；全量 `.venv\Scripts\python.exe -X utf8 -m pytest -q` → **531 passed, 3 skipped**（含后续 M4-prep 测试）；Node 22 passed。
- **gap-aware 终结路径（W197 反馈后补）**：`agent2_structure_result` 允许对多产物/多步/Markush 等粗 scheme 提交 `suggested_action=NEEDS_UNIT_SPLIT|NOT_A_REACTION`（空 product_smiles）；unit 进入 `needs_review`，生成 `unit_gap` review packet（gap codes + guard，**不发明任何 SMILES**），audit 可走正常流程。W197 3 units 已按此终结并 audit committed。
## P5 M3/M4：10 篇队列终结（172 units；42 gap；1 个新的原生 candidate）与人工复核（M4 仍未做）

- `chemex skill-init` 对 cohort 10 篇全部初始化：`_scratch/chemex_v2_p5/skills/<paper>/state.json`；W228/W197/W217/W2029/W436/W309 为 fresh inspect，W200/W2023/W440/W1995 复用 P4/smoke 种子。
- 10 篇账本共 **70 units**：24 candidate（W200 7、W2023 16、W440 3ae）+ 1 needs_review（W440 3oi）+ **45 pending**；预期估计合计 204（估计，不是完成率）。
- 结构来源（25 条已解产物）：OPSIN 6、模板嫁接 1、P3 OCSR 缓存 16、P2 快照 2、本轮新视觉 OCSR 0；pending 45 不造结构。
- 完整槽位（reactant+product+conditions+yield+evidence）只有 W440 3ae/3oi **2/70**；其中自动通过 1（3ae），被门禁拦截 1（3oi，C2 公式冲突）；23 条已解结构仍缺 reactant_smiles。
- `chemex/p5_cohort.py` 将 10 个 state ledger 导入隔离审核库 `_scratch/chemex_v2_p5/cohort_review/02_reactions/chemex.sqlite3`：**70 units / 24 candidate / 46 needs_review**；`chemex/scripts/p5_cohort_metrics.py` 重算指标到 `_scratch/chemex_v2_p5/m3/cohort_metrics.json`。
  10 篇基线队列：<http://127.0.0.1:8768/?review=1>（隔离服务器 8768）；3 篇 P4 详证队列：<http://127.0.0.1:8767/?review=1>。
- **M3 最终审核库（172 units）**：`chemex/p5_cohort.py --include-production-snapshots --include-p3-w2029` 在 W440 49、W217 26 生产快照与 W2029 31 P3 e2e 快照之上，纳入 W228 14（table-read 扩出的 6 个 DFT conformer 行 + 8 个 scheme 单元）、W436 7、W309 14 与 W197 3、W1995 5 的 gap 终结：**172 units / 108 candidate / 64 needs_review / 0 pending**；全部 10 篇 unit ledger 终结为 `ready_for_human`；
  结构来源：fresh_visual_ocsr 1（**W228 scheme-008，唯一新提取 candidate**：4b → 10，HRMS [M]+ +1.723 ppm MATCH、Ketcher visual MATCH；缺 yield/conditions，未进 full-slot）、opsin 6、template_graft 1、p3_ocsr_cache 16、p3_e2e_snapshot 31、production_w217_snapshot 26、p2_snapshot 49、structure_gap 42；完整槽位 **86/172**（W440 49 + W217 23 + W2029 14，均为已有快照）；指标 `_scratch/chemex_v2_p5/m3/cohort_metrics_full.json`；
  扩展队列：<http://127.0.0.1:8769/?review=1>。**10/10 篇 unit ledger 终结，0 pending**：candidate 108（W200 7、W2023 16、W440 46、W217 23、W2029 15、W228 1）、needs_review 64（W440 3、W217 3、W2029 16、W228 13、W436 7、W309 14、W197 3、W1995 5）。W200/W2023 23 条 + W2029 5 条缺底物，W2023 16 条仍 P3 缓存，W217 无 HRMS gate。
- **未完成 / 不粉饰**：10 篇 ledger 虽全部终结，但 **42/172 是 structure-gap needs_review（无 SMILES）**，不是提取成功；W440/W217 是**生产快照回填**、W2029 是 P3 e2e 快照；W2023 16 条仍为 P3 缓存；没有新增 VLM 请求（P4 历史 61,615 est tokens/13 请求）。真正 fresh 的新结构只有 W228 scheme-008 1 条（且缺 yield/conditions）。
  - W197 原生尝试（子 Agent）提交 2 个缩写文本先验（Cbz/INOC，0 IUPAC/0 HRMS）；3 个粗粒度 scheme（三产物图 / 11步双分支 Scheme / Markush 卡通）无法忠实压成单产物+反应物，已通过新 gap-aware commit 路径终结为 **needs_review**（无 SMILES、review packet=unit_gap、audit committed），gap 见 `_scratch/chemex_v2_p5/skills/W1974550540/evidence/unit_gap_assessment.json`。
  - W1995 原生尝试（子 Agent）7/7 tasks accepted：5 个逐字 IUPAC + 3 个 HRMS 目标（label 待切分）；5 个粗 scheme（TOC 图、Figure 1 天然产物面板、逆合成、双分支、4 箭头/TS）全部 gap→needs_review（0 SMILES），audit committed；gap 见 `_scratch/chemex_v2_p5/skills/W1995739326/evidence/unit_gap_assessment.json`；SI/正文 73% vs 72% 与 HRMS 印刷值异常留待 arrow 级重算。
  - W436 原生尝试（子 Agent）7/7 tasks accepted：5 缩写、7 个粗 scheme（Figure 1/TOC/逆合成/Scheme 2–5）全部 gap→needs_review（0 SMILES），audit committed；见 `_scratch/chemex_v2_p5/skills/W4362736944/evidence/unit_gap_assessment.json`。
  - W309 原生尝试（子 Agent）15 findings/14 gaps：14 个 scheme/figure/table 单元（TOC、逆合成、Table 1/2、多步 Scheme）全部 gap→needs_review（0 SMILES），audit committed；见 `_scratch/chemex_v2_p5/skills/W3091539140/audit_summary.md`。
  - W228 原生尝试（子 Agent）**1 converged + 13 gap**：table-read 扩出 6 个 DFT conformer 行（4a-1…4d-1，因非反应行 gap）；scheme-008（Scheme 5，4b→10，Pd/C/MeOH/rt/6h/99%）经 OCSR+verify-chem+Ketcher 复核通过，HRMS [M]+ +1.723 ppm MATCH；**唯一新增 fresh candidate**（缺 yield/conditions）。其余 7 scheme 与 6 table 行 gap，audit committed；见 `_scratch/chemex_v2_p5/skills/W2282820038/audit_summary.md`。
  **M4 未做人工确认**：production `human_confirmed=0`，Agent 不代签；假通过率、平均人工耗时尚不可测；M4 需用户在工作台实际点确认/修改后确认。
  - 复核指标读取：`chemex/scripts/p5_review_metrics.py --data-dir <review_data_dir>` 输出每篇 decisions、reviews_with_changes、首末审核时间与 wall-clock span（备注：不是逐条点击/专注时长；false-pass 仍需人工金标准）。
- **最后一步工具**：`chemex/p5_promote.py` 实现仅提升 `human_confirmed` 行的 dry-run/`--apply` 路径（备份、docs/evidence/crop 复制、`p5-promote:<rid>` confirm 审计、revision 冲突拒绝）；`tests/test_p5_promote.py` 用临时生产副本验证已有行 + 新行提升与幂等。当前真实生产 plan `confirmed=0`，未执行写入。
- 报告：`60_reports/chemex_v2_p5_m3_final_report_20261220.md`（最终 172-unit 10 篇终结）、`60_reports/chemex_v2_p5_m3_cohort_report_20261220.md`（70 基线）、`60_reports/chemex_v2_p5_m3b_full_snapshot_report_20261220.md`（166 中间态）、`60_reports/chemex_v2_p5_m4_human_review_handoff_20261220.md`；cohort 计划：`60_reports/chemex_v2_p5_cohort_plan_20261220.md`。
## 审核工作台 4.0（历史层 · 右栏 Bento，已并入统一 workbench.css）

- 在 3.0 的左右分栏与审批协议上，`workbench.css` 的 v4 层覆盖右栏终版：解析态反应式画布 `flex:1`（min 220 / max 44vh，1440×900 实测 337px；v3 294px），
  画布 → 两行 Bento → 分层条件卡 → 底部 dock 自上而下自然撑满；`#reviewBody` 在 1440/1280 下无滚动，最后一张卡到 dock 12px，页面无滚动。
  结构缺失态保留 64px 琥珀提示条（`绘制 / 粘贴`），Bento 紧随其下（间隔 12px）；释放出的高度由「补全结构，再确认」引导卡填充
  （图标 / 说明 / 打开结构编辑），表单到底部仍与 dock 保持 12px，无中段空洞或底部空白。
- Bento：6 列网格——Yield + Selectivity（ee / dr 数值配极浅灰角标）两列；温度 TEMP / 时间 TIME / 规模 SCALE 三张常驻卡。空值显示
  `点击填写 °C` / `点击填写 h` / `点击填写 mmol` 虚线胶囊，不再收起或藏字段。`scale_mmol` 从条件胶囊迁到 Scale 卡，`reaction_role`
  （底物拓展 / 关键步骤…）迁到顶栏角色标签；旧「待核查」与重复条件标签不再出现。
- Click-to-Edit：点卡即聚焦并全选；`Enter` 提交本地更新并 blur（进入未保存态，不发写请求），`Esc` 回滚到聚焦前快照并退出编辑，
  `Tab` 在温度 → 时间 → 规模间直达、`Shift+Tab` 反向；ee / dr 同款。温度快捷 `r.t. / 0 °C / 30 °C / reflux`，时间快捷
  `12 h / 24 h / 36 h / overnight`；`r.t. / reflux / overnight` 按原文字符串保存（不猜测数值），数字仍为数字。
- 条件与试剂：同一白卡内 3 行、左侧 48px 浅灰标签——催化（催化剂 / 配体，浅青绿）、溶剂（浅雾蓝）、添加/当量（中性灰）；
  胶囊 14px / padding 6px 12px；试剂名深色 600 重量，用量 / 当量次级灰 + 极浅分隔点（如 Fe(OTf)₂ · 10 mol%）。点击胶囊原位变为
  输入框（保存 / 删除 / 取消），行尾 `+` 与标题 `+ 添加` 均开行内新增；保存 / 删除只改本地草稿，直到保存草稿或确认。
- 溯源与备注：主画布彻底移除提取备注卡；顶栏 `ⓘ 溯源` 打开毛玻璃 popover（异常 flags + 中文说明 / 机器提取备注 / 通用条件备注），
  flags 非空时带琥珀小点；悬停可预览、点击固定，Esc / 点外关闭。人工审核备注迁入 `··· → 审核备注…` 轻量弹窗（`#notesDialog`，
  实时字数、来源标签；「保存草稿」立即提交一次 draft_edit，主菜单也保留保存草稿）。
- 写入契约：`review._apply_changes` 新增 `scale_mmol`（写 `conditions.scale_mmol` + 顶层）与 `reagents`（清洗后写 `conditions.reagents`，扁平列表）；
  `temperature_c / time_h` 继续顶层 + `conditions` 双写；`fields.js draftFromPayload` 回读 `conditions.scale_mmol / reagents`。
- 当前验收：真实库只读 E2E **129/129 checks**（`reports/workbench_v4_e2e.json`：3 条反应、1440 / 1280 / 1024 / 820 响应、运行时 82 条、0 非 GET、
  0 console error / warning、15 份登记 PDF 与生产 DB SHA-256 不变）；隔离写链 **84/84 checks**（`reports/workbench_v4_isolated_chain.json`：
  reviews 49→57、82 reactions、最终 80 draft / 1 human_confirmed / 1 rejected、scale / reagents / 温度时间双写、备注弹窗即时保存、
  两步确认自动下一条、S 跳过 / Ctrl+S / F / E / R / reset / raw / reextract / 409 全通过）。截图：`reports/evidence/workbench_v4_*.png`。
  复现脚本：`chemex/scripts/verify_workbench_v2.py`、`chemex/scripts/verify_workbench_isolated_chain.py`（文件名保留，检查已升级为 v4）。

## 审核工作台 3.0（历史 · Apple HIG Bento）

- 同一 `http://127.0.0.1:8765/` 入口：左 PDF.js 原文 + 右审核面板；前端仍是原生 ES modules，无构建步骤。
  单源状态为 `reaction_id`，URL 同步 `?paper=…&rxn=…`（并保留 `pf` / `st` 筛选参数以便刷新恢复）。
- 视觉/信息架构：右侧 `#F5F5F7` 画布上使用纯白 14px 圆角卡片（`workbench.css` 的 v3 层），全局顶栏 44px；
  有结构时结构画布占右栏约 35%（32.5vh），结构缺失时收窄为 64px 琥珀提示条（`绘制 / 粘贴` 一个按钮）；
  四张 Bento 指标卡（Yield / Selectivity ee·dr / Temp / Time）使用 26/24px 半粗 `tabular-nums` 数值与
  3px 细进度条；条件渲染为溶剂蓝 / 试剂青绿 / 角色中性软胶囊，点击原地编辑；备注有 3 行阅读态 +
  「展开备注」全文模式；底部毛玻璃 dock 左边是紧凑原文锚点，右边仅「跳过」与唯一实心「确认通过」。
- 右侧旧「原文证据 Crop 网格」及结构灯箱的 Crop 侧栏已删除，原文证据只通过底部彩色定位锚点跳转；
  结构画布 hover 右上角浮出 2 个毛玻璃图标（编辑结构 / 复制 SMILES）；`···` 菜单收纳保存草稿、标记需修、
  排除、查看原始 JSON、请求重跑提取、重置未保存修改。顶栏 / 队列以 `待审 · 机器补全`、`待审 · 机器初稿` 等
  短文本显示状态，不直接裸露 `not_reported` / `unresolved` 等枚举；`>99%` 等无数值产率按原文 fallback 显示。
- 键盘：`Ctrl/⌘+Enter` 打开两步确认（确认成功自动下一条）；`S` 跳过；`E` 编辑结构；`Ctrl/⌘+S` 保存草稿；
  `F` 标记需修；`R` 排除；`B` 打开队列；`A` 仍可打开确认弹窗但不绕过勾选；`J/K` 或方向键翻条。
- 只读新增接口：Range PDF 流（`GET/HEAD /documents/<doc_id>`）、`GET /api/workbench` 按论文聚合与状态过滤、
  `GET /api/evidence/<id>/crop`、`POST /api/smiles/validate`（合法单分子/A>>B/单边部分结构 → canonical + RDKit SVG；
  非法 → 明确 200 JSON 错误，不写库）。既有确认协议仍只经 `apply_review_patch` 唯一写入口，`trusted` 仅由
  同源回环服务器在 confirm 时传入；`revision`、`request_id` 唯一性、`skipped_human` 保护全部保持。
- 端到端证据（v3）：`reports/workbench_v2_e2e.json`（真实 81 条只读切换 + 证据锚点联动 + 几何误差 +
  全库 PDF SHA-256/MD5 前后零变动 + 生产 DB 不变）、`reports/workbench_v2_isolated_chain.json`（隔离 DB 副本：
  字段修改 → 菜单保存草稿 → ChemLasso 单分子 → 保存 → 两步确认 → 自动下一条 → 可信导出）、
  `reports/evidence/workbench_v3_*.png`。最终验收：真实库只读 E2E **61/61 checks**（0 写入、0 浏览器错误、
  15 份登记 PDF 与生产 DB 不变）；隔离库写链 **32/32 checks**（reviews 49→56，最终 79 draft / 1 human_confirmed /
  1 rejected；自动下一条、S 跳过 + dirty 提示、Ctrl+S、F/R/raw/reextract/reset 全通过）。
  复现脚本：`chemex/scripts/verify_workbench_v2.py`、`chemex/scripts/verify_workbench_isolated_chain.py`。

## 审核工作台 2.0（历史 · 一体化双栏+PDF.js）

- 2.0 建立了左 PDF.js + 右审核面板、Range PDF 流、`/api/workbench`、`/api/evidence/<id>/crop` 与
  `/api/smiles/validate` 只读扩展，以及双栏状态单源与两步确认；这些后端能力在 3.0 中完整保留。

## 审核工作台 1.4（历史 · Obsidian 宿主适配）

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
