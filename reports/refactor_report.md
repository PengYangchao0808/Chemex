# ChemEx V1.1 — 体验合一 + 精简瘦身重构报告

> ⚠️ **历史快照（已被最新收口报告取代）**：本文件描述的是其标注日期的状态（数字/行为/口令等可能已过期）。当前真值、本轮修复与验收证据见 [FINAL_CLOSURE_ACCEPTANCE_20261216.md](../../60_reports/FINAL_CLOSURE_ACCEPTANCE_20261216.md)。

> **历史阶段报告（已被取代）：** 本报告对应“只读卡 + 口令/Cookie 工作台”的中间版本。随后已按要求取消口令/token/Cookie/解锁页、直接接线旧仓库 PDF/剪贴板/OCSR/docindex/OPSIN 能力、完成盲测与 W440 49 条结构补全并接入 pythonw 静默自启；当前代码与验收以 [legacy_integration_report.md](legacy_integration_report.md) 为准（当前生产 .py 1,480 行）。

日期：2026-12-16（America/Guatemala）　｜　生产包：`chemex/`　｜　工作区根：`E:\Calculations\AI4S_ML_Studys\Phobol`
机器可读校验：[evidence/refactor_checks.json](evidence/refactor_checks.json)、[evidence/line_counts_before.json](evidence/line_counts_before.json)、[evidence/line_counts_after.json](evidence/line_counts_after.json)、[evidence/asset_moves.json](evidence/asset_moves.json)。

## 1. 结论

- 生产 `.py` 共 10 个文件：**2,162 → 1,184 物理行（-978，-45.2%）**，低于 1,200 行目标，留 16 行余量；未通过模板/脚本转移生产逻辑。HTML/JS 仅是浏览器端展示/交互，缓存、校验、SQLite、权限、唯一写入口、渲染和卡片投影都留在 Python 包内。
- Obsidian 卡片改为纯只读投影；`sync-reviews`、卡片 YAML 解析/diff、Meta Bind 控件生成全部删除；生产 54 张卡重投影后无 `meta-bind`/`INPUT[`/`review_decision` 命中（`forbidden_hits={}`）。未修改 `.obsidian/`。
- 单页工作台嵌入 Obsidian 右侧分屏实测通过：口令解锁一次 → HttpOnly Cookie 会话 → 改字段 + 粘 SMILES 进 Ketcher 再取回 → 两步人工确认 → 左侧只读卡自动刷新 → `export count=1`。生产数据未被验收写入。
- 生产数据库：10 文档、6 series、54 反应、116 证据、**reviews=0 / 全部 draft / reviewed_payload NULL / human_confirmed=0**；`journal_mode=wal`、`busy_timeout=30000`。
- 回归测试：**24 passed, 1 warning**（约 2.3s；warning 为 PyMuPDF `fitz` FutureWarning，非失败）；日志 [evidence/chemex_tests.txt](evidence/chemex_tests.txt)。

## 2. 生产 `.py` 行数对比

| 文件 | 重构前 | 重构后 | 增减 |
|---|---:|---:|---:|
| `cache.py` | 292 | 166 | -126 |
| `cli.py` | 108 | 51 | -57 |
| `editor.py` | 240 | 200 | -40 |
| `extract.py` | 483 | 259 | -224 |
| `review.py` | 514 | 227 | -287 |
| `store.py` | 228 | 114 | -114 |
| `util.py` | 82 | 30 | -52 |
| `validate.py` | 208 | 130 | -78 |
| `__init__.py` | 4 | 4 | 0 |
| `__main__.py` | 3 | 3 | 0 |
| **生产合计** | **2,162** | **1,184** | **-978** |

非生产文件（不计入 1,200 生产预算）：测试 `tests/*.py` 416 → 697 行（新增 Cookie/工作台/只读卡/SQLite 优先级/SVG 等覆盖）；开发脚本 `scripts/*.py` 366 → 370 行；静态 `static/*.html` 282 → 542 行（旧单反应页替换为完整单页工作台 JS）；`chemex/README.md` 81 行（重写）。

削减来源：删除 `sync_reviews`、YAML frontmatter 双向解析/比较/diff 与 Meta Bind 生成；去掉重复的 schema/参数/注释/空行；SQL 与函数压成紧凑可读写法；缓存、提取、证据定位与审核事务保持原算法，没有删安全校验。新增代码主要是口令+一次性启动令牌+Cookie 会话、列表/单反应 API、三态 SVG 绘制（完整反应/产物网格）。

## 3. 落地改动

### 3.1 Obsidian 只读卡与删除回写

- `review.py` 仅保留 `render_card`（只读投影）、`export_cards`、`apply_review_patch`（唯一写入口）、`export_verified` 以及结构与展示小工具；`sync_reviews`、`card_changes`、`parse_card`、`_normalise_decision` 之外的卡片解析均已删除，CLI `sync-reviews` 同步移除。
- 卡片保留 frontmatter 字段/状态（供展示与 Bases 只读查询）、原文裁图+逐字引用+原文跳转、RDKit SVG 结构图、当前字段只读表、工作台链接 `http://127.0.0.1:8765/?rxn=...`。卡片不含可编辑控件/决定字段，也不解析 Obsidian 写回。
- 唯一写路径 `apply_review_patch` 事务提交后调用 `render_card`，只重写该 reaction 的 `.md` 与对应新资产；回归测试断言其它卡 bytes/mtime 不变，结构变更会重绘 SVG、保留旧哈希文件并写 `invalidations/<rxn>-<newhash>.json` 与 `CALCULATION_INPUT_INVALIDATED`。
- 安全红线未动：`confirm` 必须 `trusted=True`；CLI/Skill/普通调用传 `trusted=False` 抛 `ReviewPermissionError`；`reviewed_payload` 非空或 `revision>0` 的行重抽取只计 `skipped_human`。

### 3.2 单页工作台与简化认证

- `static/workbench.html`：待审列表/状态筛选/搜索、上一条/下一条、原文裁图+quote、产率/条件/选择性表单、反应物/产物 SMILES 快捷粘贴框、Ketcher 面板、保存草稿/确认通过（6 秒内两步点击）/标记需修/排除（必须填原因）/重提取请求；适配窄分屏（<560px 堆叠）。
- 切换反应只向同一个 Ketcher iframe 发送 `set-smiles` / `get-smiles` postMessage；测试标记 `kept-1797417069564` 在 Obsidian 内切换 RXN-644037 → RXN-997155 → RXN-644037 后仍保留，`frameSrc` 始终为 `/ketcher_frame?block=`。
- 认证：启动时生成 8 位十六进制口令 + 一次性启动令牌（只放自动打开 URL 的 fragment，使用一次即失效）；`POST /api/unlock` 通过后写会话 Cookie。Cookie 属性 `HttpOnly; Secure; SameSite=None; Path=/; Max-Age=43200`。页面 JS 不保存 token、不读 HttpOnly Cookie（实测 `document.cookie` 为空）。
  - `SameSite=None+Secure` 的原因：Obsidian 顶层是 `app://obsidian.md`，右侧 iframe 是跨站 `http://127.0.0.1:8765`；`Strict/Lax` 不会随 iframe 请求发送（实测首版 Strict 卡住，改后解锁成功）。Chromium 将回环视为安全上下文，Obsidian 1.15.1 接受并发送该 Cookie（CDP `Network.getAllCookies` 验证 secure/httpOnly/sameSite=None/expires）。
  - 写入 API 仍需：有效会话 Cookie + 同源 `Origin` + 回环 Host + 请求体限制；未认证/错 Origin/错口令/重放启动令牌均 403/401；错误尝试递增延迟，连续 5 次后短暂 429。
- 启动：根目录新增 `start_review.bat`，`cd` 到脚本目录后执行 `python -m chemex editor %*`，自动打开带单次令牌的浏览器标签，终端打印口令供 Obsidian iframe 首次输入。CLI 不暴露可信确认开关。
- 固定入口：`03_obsidian_vault/审核工作台.md` 含 `<iframe src="http://127.0.0.1:8765/">`；`_ChemEx验收指引.md` 与两个 DSH Skill 已改为只读卡/工作台/口令 Cookie 流程。

### 3.3 仓库瘦身与共享资产

- `chemex/vendor/legacy_ketcher/` → `90_Assets/chemex/legacy_ketcher/`：15 文件（14 静态构建文件 + PROVENANCE）共 41,513,021 B，移动前后逐文件 SHA-256 全部一致（[asset_moves.json](evidence/asset_moves.json)）；`chemex/vendor` 已移除。`pyproject.toml` 不再打包 vendor，只打包 `static/*.html`。
- Ketcher 目录解析：显式参数 `legacy_dir/--ketcher-dir` > 环境变量 `CHEMEX_KETCHER_DIR` > 默认 `<data_dir.parent>/90_Assets/chemex/legacy_ketcher`；默认路径与 manifest 已在真实工作区验证存在。
- `chemex/pilots/{seeds,manifests}` → `02_reactions/pilots/{seeds,manifests}`（12 JSON 文件 308,466 B，哈希一致；6 个 seed 共 6,377 行）。`run_pilots.py` 改为从 `data_dir/pilots` 读取（回退 `ROOT/02_reactions/pilots`），六个 manifest 的所有 PDF 相对路径在移动后仍可解析（`pilots_after_move.*.all_pdfs_exist=true`）。
- 结构渲染改为 `rdMolDraw2D.MolDraw2DSVG`：完整反应 `DrawReaction`，只有产物的 partial 用 `DrawMolecules` 多面板；输出 `assets/structures/<rxn>-<hash12>.svg` 原子写。生产 49 条 partial 已生成 49 个 SVG（vault 同步 49 个），卡片引用 `.svg`；旧 49 个 PNG 保留未删但新代码不再写/引用。

### 3.4 缓存与 SQLite

- `util.sha256_file` 改用 `hashlib.file_digest`。
- `cache.parse_document` 先查 SQLite `documents.parse_status/parse_key`：`complete` 记录复核 content/layout 哈希后复用（`cache_source=sqlite`）；`pending/error` 记录强制重建（报告 `corrupt_reason` 来自 SQLite）；尚无记录时兼容有效文件系统缓存（`cache_source=filesystem`）；损坏隔离到 `parsed_raw/corrupt/` 后原子换入。`PARSER_VERSION/PARSER_CONFIG` 未变，现有生产解析缓存保持有效。回归测试覆盖完整复用/损坏恢复/pending 强制重建/SQLite 优先集成。
- `store.connect` 统一开启 `journal_mode=WAL`、`synchronous=NORMAL`、`foreign_keys=ON`、`busy_timeout=30000`；旧 schema 升级仍先用 SQLite Backup API 备份。生产 DB 现为 wal。

## 4. 回归测试（24 passed）

命令（`chemex/` 下）：`python -m pytest -q -p no:cacheprovider tests`；结果 `24 passed, 1 warning`（最终日志 2.31s）。

- 保留原 20 项逻辑：产率账本（8 参数）、NR/Trace 不补零、结构字段保留与无效 SMILES、SQLite Backup API 迁移/VIEW、解析缓存复用/损坏恢复/key 公式、PDF 目录与 manifest 共享链、SI 增量与 Tier 升级、抽取 key、可信人工能力/确认后重抽取不覆盖、结构编辑重绘/失效、只验证导出、旧版 Ketcher 路由等；原 `sync_reviews` 自动草稿测试因功能删除而替换为只读卡/工作台流程覆盖。
- 新增：WAL/busy_timeout、SQLite 缓存状态优先与 pending 强制重建、MolDraw2DSVG 矢量输出、只读卡无 Meta Bind/INPUT/review_decision 且其它卡不刷新、Cookie 口令/HttpOnly/Secure/SameSite、一次性启动令牌重放拒绝、未认证/错 Origin/无 Cookie 403、列表筛选、workbench 编辑→草稿→结构失效→确认→导出 count=1、拒绝原因必需、重提取请求文件、revision/request_id 冲突 409、Ketcher 目录解析。
- 额外开发验证：headless Chrome 158 运行 `_scratch/ui_flow_check.py` 全流程通过（同测试逻辑，真实 Ketcher 资源），并用 `scripts/verify_editor_browser.py` 重新确认工作台加载 Ketcher（[editor_ketcher_verification.json](editor_ketcher_verification.json)、[editor_ketcher_verified.png](editor_ketcher_verified.png)）。

## 5. 真实 Obsidian 分屏验收

**隔离措施**：验收使用 `_scratch/obsidian_acceptance_workspace/` 可丢弃副本（复制生产 `02_reactions` 与排除 `.obsidian` 的 vault），由同一套 `chemex` 链新建合成夹具行 `RXN-644037`（合成 PDF 一句话 + 测试草稿，证据 1 条，结构初始 `C=CC>>CCC` valid）。验收结束后临时工作区与 Obsidian 临时 vault 注册项已清理；**生产 DB、生产卡与生产 `.obsidian/` 未被验收写入**。

环境：Obsidian 1.15.1（Electron/Chromium），真实窗口经 Electron `vault-open` IPC 打开副本 vault；左侧 `30_Reactions/RXN-644037.md` 阅读视图，右侧 `审核工作台.md` 阅读视图 iframe（窗口最大化 2560×1392，iframe 698×1240）；工作台由命令行本机服务启动（端口 8765，Ketcher 指向真实共享资产），终端口令仅在 iframe 解锁时输入一次。驱动使用 Chromium DevTools 对 Obsidian 窗口/iframe 做真实 DOM 点击与输入；未绕过服务端认证。

步骤与实测结果：

1. 解锁一次 → 工作台显示待审列表/搜索；筛选 `RXN-644037` 打开夹具，左侧同步显示只读卡 draft rev0。
2. Ketcher 复用：给该 iframe 的 Ketcher 窗口打标 `kept-…` → 清空搜索 → 点“上一条”到 `RXN-997155` → 点“下一条”回 `RXN-644037`；标题改变再返回，标记仍在，`ketcherFrame.src` 始终 `/ketcher_frame?block=`（同一实例）。
3. 改字段：`yield_raw 78%→82%`（后端账本派生 `yield_value/lower/upper=82`、`outcome=product`）、`solvent` 改为 THF、`temperature_c` 改为 25、`time_h` 改为 2、`ee` 91、`yield_type=isolated`、`yield_scope=single_step`、notes 写验收标记；`reviewer=obsidian-human`。
4. 粘 SMILES：在反应物/产物快捷粘贴框输入 `C=C` / `CC` → 点“拼装反应式并载入 Ketcher” → 状态确认已载入同一 Ketcher；点“从 Ketcher 取回 SMILES”得到 `C=C>>CC`（未做鼠标拖拽成键自动化；已验证粘贴→Ketcher setMolecule→getSmiles 往返）。
5. 两步确认：第一次点击只提示“再次点击确认”；第二次点击提交。服务端返回 `revision 1 · human_confirmed · decision confirm · 结构 valid · 结构已重绘为 SVG · 旧计算输入已失效（invalidations/RXN-644037-89acfa9fb87c.json）`。DB 机器字段仍为 `machine_yield_raw=78%`，`reviewed_payload` 为 82%/THF/25/2/91/C=C>>CC；`reviews` 追加一条 `confirm`、reviewer `obsidian-human`、source `loopback-editor`；结构哈希 `89acfa9fb87c58c1c8ee29131c9371437b951d3a3a3d5ef7ab4ba035db8dc44a`，新旧 SVG 并存（`RXN-644037-097b0a5e1a84.svg` 与 `RXN-644037-89acfa9f…svg`）。
6. 左侧卡自动刷新：提交后未重开笔记，Obsidian 页面属性/正文 DOM 自动变为 `review_status: "human_confirmed"`、`base_revision: 1`、`yield_raw: "82%"`、`reaction_smiles: "C=C>>CC"`、字段表 82/THF/25/2/91，并嵌入新 `structure-89acfa9fb87c.svg`；实测 DOM 文本与磁盘卡一致。未选中/未修改的其它副本卡未被重写。
7. 导出：`python -m chemex export --out <副本>/02_reactions/exports/verified_v1.jsonl --data-dir <副本>/02_reactions` 返回 `{verified_only:true, count:1, sha256:7e04ee93b5947f608dc88fa3ff1375c199b5ae64df6f7629e19675fe5623a089}`；JSONL 1 行，仅 `RXN-644037`（reviewer obsidian-human、revision 1、yield 82、THF、ee 91、C=C>>CC、evidence 1 条），其余 54 条 draft 未进入。副本 check 分布 `draft=54, human_confirmed=1`、`reviews=1`。
8. 会话保持：确认后重载 iframe，`unlock` 面板保持隐藏、自动以 Cookie 恢复显示夹具 `human_confirmed`/revision 1 与待审 54/55；`document.cookie` 为空（HttpOnly 生效）。

证据文件：

- 截图：[obsidian_split_before.png](obsidian_split_before.png)（改前：左 draft/rev0、右工作台）、[obsidian_split_edit_ketcher.png](obsidian_split_edit_ketcher.png)（右侧 Ketcher 与 SMILES 框）、[obsidian_split_after_confirm.png](obsidian_split_after_confirm.png)（左卡属性/正文已刷新为 human_confirmed/rev1/82%/THF/C=C>>CC，右工作台显示确认结果与 SVG 预览）。
- JSON/文本：[evidence/obsidian_acceptance_prep.json](evidence/obsidian_acceptance_prep.json)、[evidence/obsidian_acceptance_ui.json](evidence/obsidian_acceptance_ui.json)、[evidence/obsidian_acceptance_verified.json](evidence/obsidian_acceptance_verified.json)、[evidence/obsidian_acceptance_session_reload.json](evidence/obsidian_acceptance_session_reload.json)、[evidence/obsidian_acceptance_export.json](evidence/obsidian_acceptance_export.json)、[evidence/obsidian_acceptance_export.jsonl](evidence/obsidian_acceptance_export.jsonl)、[evidence/obsidian_acceptance_confirmed_card.md](evidence/obsidian_acceptance_confirmed_card.md)、[evidence/obsidian_acceptance_invalidation.json](evidence/obsidian_acceptance_invalidation.json)。

边界与限制：验收夹具为合成模型反应（非真实化学结论），只用于验证界面/权限/事务/刷新/导出链；生产真实 54 条记录仍待用户在工作台逐条审核。Ketcher 真实画布加载/设置/取回已验证，但未自动化真实鼠标在画布拖拽成键。旧版 PNG 资产保留未删。生产 vault 的 `.obsidian/` 全程未修改（验收副本另有自己的临时配置，已随副本清理）。

## 6. 交付入口

- [README.md](../README.md)（工作台/认证/布局/缓存说明）、[start_review.bat](../../start_review.bat)
- [reports/acceptance_report.md](acceptance_report.md)（历史重构前报告，已加历史提示）
- [reports/evidence/asset_moves.json](evidence/asset_moves.json)、[evidence/refactor_checks.json](evidence/refactor_checks.json)、[evidence/chemex_tests.txt](evidence/chemex_tests.txt)
- 生产卡目录 `03_obsidian_vault/30_Reactions/`（54 只读卡）、`03_obsidian_vault/审核工作台.md`、`03_obsidian_vault/30_Reactions/_ChemEx验收指引.md`
