# ChemEx V1.1 Phase C0 — 旧代码资产盘点

> ⚠️ **历史快照（已被最新收口报告取代）**：本文件描述的是其标注日期的状态（数字/行为/口令等可能已过期）。当前真值、本轮修复与验收证据见 [FINAL_CLOSURE_ACCEPTANCE_20261216.md](../../60_reports/FINAL_CLOSURE_ACCEPTANCE_20261216.md)。

> 审计日期：2026-12-16（America/Guatemala）　｜　对象：`dsh-plugin-chemdata`
> 分支 `feat/v0.1.1-benchmark`，HEAD `ce90eff5fa830697f738783c16999a04501f98ce`。
> 审计前已有 5 个已修改跟踪文件、3 个未跟踪文件（`git status --porcelain`：README.md、apps/local 的
> `__init__.py`/`pyproject.toml`、两个 package.json，及 README/rph_e_bridge 等）；不是本任务改动。
> 本任务只读旧仓库、拷贝了旧 Ketcher 构建资产；末尾再次核对 `git status --porcelain` 与审计前一致。

## 1. 结论先行

- 旧仓库实际存在 **两套互不相同的 ChemEx 资产**：`apps/local/chemex_local` 的 V2 本地服务/工作区/
  审核/发布 Python 包（55 个 .py/.mjs，R3-1 估算约 10,972 行）与 `skills/chemdata/scripts` 的
  V1 化学/文档/渲染脚本（14 个 .py，含 RDKit、归一化、rgroup、OPSR 等）；另有 `apps/web` 的
  React + Ketcher 编辑器/审核卡资产。V1.1 不能把这些历史层整体变成运行时依赖。
- **没有找到 MinerU 调用器**（在旧仓库 `.py/.md/.json` 文本中搜索 `mineru|MinerU` 无命中）；
  本轮的内置解析器是 PyMuPDF 的块/文本解析。旧 `document/pdf.py` 依赖 `pypdfium2`（环境未装，8 个
  document 测试失败）；没有把它包装成新的下载/OCR 适配器。
- 旧 `skills/chemdata/scripts/render.py` 是 RDKit SVG 渲染器（24,040 B）；旧 `chemistry.py`（41,585 B）
  和 `normalize.py`（47,775 B）含 SMILES/数值归一化；这些有可借鉴的确定性规则，但都绑定旧
  `_common` 错误协议/旧 schema，独立 V1.1 未直接 import 它们，而是用小函数 + RDKit + SQLite 原生
  能力重写必要部分（见 `reuse_plan.md` 的“为什么不算重复开发”）。
- **旧版 Ketcher 构建实际复用并验证通过**：从旧 `apps/web/dist/{assets,ketcher}` 拷贝 14 个静态
  资产（6 js、4 css、3 wasm、1 manifest，另加本报告目录的 provenance md；共 41,512,169 B，未改字节）
  到包内，由回环服务本地提供。headless Chrome 158 真的加载了旧版编辑器并进入“Ketcher 就绪”；
  截图与 JSON 见 `reports/editor_ketcher_verified.png`、`reports/editor_ketcher_verification.json`。
- 旧 HTML 协作导出、云同步、公网发布、ChemDraw 剪贴板粘贴、旧 OCSR、旧项目列表、旧下载/文献管理
  **均未作为 V1.1 运行时路径**。这是有意的范围收缩，不是“清掉旧文件”；若需要这些能力，按
  `reuse_plan.md` 的兼容条目单独接回，不能让旧服务反向依赖新数据目录。

## 2. `apps/local/chemex_local`（V2 本地 Python 核）

统计沿用并抽检了 `10_admin/plan_state/recon/R3-1_chemex_inventory.md` 的逐文件计数；本轮另用 AST
抽了公开函数/类入口并跑了全量 local 基线（details 在 `baseline_tests.md`）。测试状态列中的
“通过”只表示全量 local 运行中不在 10 个失败项里；详细失败项见 baseline。

| 模块（文件数 / 约行数） | 实际入口（抽检） | 运行时依赖 | 旧测试状态 | V1.1 复用程度 |
|---|---|---|---|---|
| `workspace/`（8 / 1,970） | `Workspace,open_workspace,append_transaction,replay_paper,scan_journal`；`import_v1.py` 的 `validate_v1_package,import_v1_package`；`migrate_v1.py` | 标准库；V1 import 需 jsonschema。JSONL journal 非 SQLite | w1_core workspace/import 多数通过；`test_import.py::test_p05_reaction_ids_and_legacy_match_golden_fixture` 失败（1 个断言） | **不复用运行时**。只借鉴“哈希链、重放、原子写”的概念；V1.1 用 SQLite 五表、`v_reactions_v1`、content-addressed cache 新实现。旧 JSONL/V1 包格式不迁入 |
| `review/`（5 / 856） | `ClaimStore,Claim`；`apply_review_command,review_command_required_fields`；`validate_operation,apply_operation,apply_undo`；`ReviewError` | 标准库，旧 workspace 状态 | w1_core review 通过（31 tests 的迁移盘点；本轮全量未列为失败） | **不复用代码**。只保留“人工决定要单列、领单/undo/CAS 有语义”的教训。V1.1 极简 `apply_review_patch` + SQLite 追加 `reviews`；未引入 claim 租约/undo 框架 |
| `publication/`（10 / 2,344；9 py+1 mjs） | `validate_patch,preview_patch,apply_patch,PatchConflict`；`build_publication,publish,PublicationClient`；`write_verified_sdf`；`export_reviewed` 接 Node bridge | jsonschema、rdkit、Node/旧导出 chunk；cloud stub | w3_roundtrip export/patch/roundtrip 大多通过；`test_publish.py::test_publish_uploads_content_addressed_assets_then_commits` 失败（1 个断言） | **不复用运行时**。V1.1 仅提供本地只读 VIEW 与原子可信 JSONL 导出；不做云端发布/SDF/旧发布包。旧“patch 冲突/不覆盖人工”思想由新 `ReviewConflict` 与请求 ID 防重放承担 |
| `depiction/`（6 / 1,400） | `mol_from_smiles,mol_to_v3k,normalise_depiction,prepare_depiction`；`apply_pose_to_structure,stereo_signature`；`render_native,render_reaction_card` | rdkit、numpy；render 由旧 skill 的 `document.render.load_renderer` 注入 | 本轮选跑 `w2_depiction/test_pose.py`、`test_align.py` 全部通过（与 `test_document.py` 合跑共 39 passed / 8 failed；8 个失败全在 document）；其余 routes 等旧测试含 API 依赖，未单独下结论 | **不直接 import**。V1.1 用 RDKit `ReactionToImage/MolsToGridImage` 的 ~50 行薄函数；缺完整反应只画产物并标 partial，不伪造反应图。旧 pose/align 兼容层不迁入 |
| `document/`（3 / 252） | `render_page_image,page_size_px,page_png,crop_png,normalized_bbox`（`pdf.py`）；`load_renderer,render_svg_for_smiles`（`render.py`） | pypdfium2（缺失）、Pillow、`skills/chemdata/scripts/render.py` | **w1_core test_document.py 有 8 个失败**，全部是 `ModuleNotFoundError: pypdfium2` | **不复用入口**。V1.1 cache 直接用已经可用的 PyMuPDF；保留页面裁图/按页码定位的契约和 `physical_page`、bbox。若未来要 MinerU/旧 pypdfium 适配器，可换 parser 回调并按 parser_version 分缓存键 |
| `clipboard/`（9 / 2,050） | `classify_clipboard,unpack_mdlct,read_native_payload,write_native_structure`；`parse_clipboard_payload`；`Providers`；`PyWin32Backend` | rdkit、indigo、win32 原生剪贴板、fastapi 路由 | 未进入本轮 full local 的 pass/fail 细节（需独立剪贴板/Indigo 环境；旧报告有 88 passed/4 skipped 但本轮未复跑） | **保留兼容但 V1.1 未接线**（见 §5 gap）。未复制旧剪贴板逻辑，避免引入 Win32/Indigo 强依赖；ChemDraw 贴结构入口不在当前编辑器页 |
| `ocsr/`（2 / 236） | 动态 load 旧 `apps/ocsr` 核心 + `register_ocsr_routes` | fastapi、旧 apps/ocsr、模型服务（旧状态说 molscribe 未装） | 不在本轮 local full 的直接基线；旧复核称模型测试仅 1 个非推理检查 | **不复用**。没有新联网 OCR/OCSR 链路；pilot 的 `partial` 条目标明没有自动从图识别结构 |
| `watch/`（2 / 178） | `InboxWatcher,is_complete_candidate,awatch` | watchfiles、async；旧 API 启动 | 全量 local 有 2 个 async 跳过（缺 pytest-asyncio，属本目录 test_watch 等）；不列为失败 | **不迁入**。V1.1 输入是一次性命令，未为了固定目录新增常驻 watcher；中断恢复靠已写缓存/完整性标记 |
| `api/`（7 / 1,077） | `register_routes,session_actor`；`register_review_routes,register_content_routes`；`LiveHub,export_archive`；分页、错误封装 | fastapi/starlette；旧 `chemex_local.app` | w1_core api 的旧 22 项在历史报告有，本轮全量 local 未列 api 失败；依赖已装 fastapi | **不复用路由**。V1.1 的本地审核服务是标准库 `ThreadingHTTPServer`，只有回环绑定、会话码/同源校验和 3 个路由；没有旧 WS/live/云 API |
| `app.py / __main__.py / __init__.py` | 旧 FastAPI app/CLI 入口、uvicorn 启动、预览服务 | fastapi、uvicorn、旧 web dist | 不单独作为单元测试；旧 CLI 集成测试部分依赖上表 | **不迁入**。新 CLI 是 `chemex.cli:main`，10 条左右小函数，不加载旧 app；旧项目列表/Web 壳停止扩展 |

依赖补充：旧 `workspace/__init__` 惰性 import `..api.routes`；旧 `apps/web/src/editor/ketcherCanvas.tsx` 懒加载
`ketcher-react/ketcher-standalone` 并 EE 挂载 React；V1.1 不建 Node 工程，直接使用旧 dist 中的已构建
Ketcher chunk（见 §3），没有重复写编辑器。

## 3. `skills/chemdata/scripts`（V1 化学/文档脚本）与旧 Web 资产

| 旧模块（字节） | 实际入口 / 角色 | 依赖 | 旧测试状态 | V1.1 处置 |
|---|---|---|---|---|
| `skills/chemdata/scripts/name2structure.py`（16,042 B） | OPSIN Java CLI 包装；`resolve/batch`；找 `_data/v015/opsin/opsin-cli.jar` | Java、OPSIN jar、rdkit | 未在本轮 full local 复跑（顶层 tests 另属） | **复用底层 OPSIN jar 的真实能力**：pilot `W4401793206` 的 47 个 SI 系统产物名经 OPSIN 2.10.0 转 SMILES、RDKit 规范化；没有复制它的 16KB 包装代码 |
| `render.py`（24,040 B） | `render_molecule,render_reaction`，RDKit `MolDraw2D` SVG | rdkit | 未在本轮 local baseline 复跑 | **不直接 import**。V1.1 的 RDKit 反应/产物图是新写的极小函数；旧 Ketcher 静态构建另行复用（非此 SVG 渲染器） |
| `chemistry.py`（41,585 B）、`normalize.py`（47,775 B） | SMILES/反应验证、canonicalize；产率/温度/时间 measure 解析 | rdkit、旧 `_common` 槽协议 | 未在本轮 local baseline 复跑 | **规则借鉴、代码不复用**。V1.1 产率账本只有约 70 行确定性规则；范围/上限/outcome 按新契约，不迁旧 `×100` 或中点启发式 |
| `document.py`（23,183 B）、`docindex.py`（85,703 B）、`evidence.py`（23,064 B） | pypdf 文本/页面搜索/裁图辅助；文档索引/证据 | pypdf/Pillow 可选；旧 schema | 未在本轮 local baseline 复跑 | **不复用**。V1.1 的 `cache.locate_quote` 直接对 PyMuPDF 块做 NFKC+空白归一（含连字符空白回退），输出物理页/bbox/裁图；旧索引/证据格式不迁入 |
| `rgroup.py`、`reconstruct.py`、`registry.py`、`attachment.py`、`cache.py`、`ocsr.py`、`_common.py` | R 基团展开、重建、技能注册、附件、缓存、OCSR 占位、共同信封 | rdkit、旧管道、可选服务 | 未在本轮 local baseline 复跑 | **不复用**。V1.1 的目标是核心反应/底物表，不迁 R 基团重构框架/通用技能框架/旧缓存格式；不重复实现 OCSR |
| `apps/web/dist/assets/ketcherCanvas-BAvUoKVO.js` + CSS、`index-D4bLR1G6.js` 等；`dist/ketcher/*.wasm` 等 | 旧应用已打包的 Ketcher 结构编辑器（懒加载 React 组件） | 仅浏览器：本地 JS/CSS/WASM，无 Node 运行时 | 旧 V0.2.0 复核提到两条真实编辑器 E2E 仍 fixme；本轮**不依赖旧测试结论**，在新 ChemEx 回环页实际加载验证 | **复用**：原样拷贝 14 个非 sourcemap 文件到 `chemex/vendor/legacy_ketcher`，新增约 45 行薄 iframe 宿主（postMessage 取回 SMILES）；Chrome 158 成功显示编辑器、等待 ready、未点 confirm。详见 acceptance |
| 旧 web 前端整体（项目列表、协作 deck、云/Worker 等） | React SPA，`main.tsx` 固定 LocalAdapter 等 | Vite/React/Cloudflare/旧 HTTP API | 旧状态：浏览器 E2E 15 passed/2 fixme 等，本轮未复跑 | **停止扩展**。只拷 Ketcher 构建，其余**不迁入**；V1.1 审核页是 ~237 行独立静态 HTML，Meta Bind 卡由 Python 生成 |

旧 Swift/Node 等第三方代码不复制；唯一第三方/旧资产是上述 Ketcher + 其 Indigo WASM/worker 14 文件。没有旧下载器或旧文献管理功能迁入 V1.1。

## 4. 数据与边界审计

- 旧 `dsh-plugin-chemdata/_data`、`30_literature` 的 PDF/SI、`_scratch`、`03_obsidian_vault` 的既有用户笔记
  **未改**。本任务的工作写域只有 `chemex/`、`02_reactions/`、`03_obsidian_vault/30_Reactions/`、
  `03_obsidian_vault/90_Assets/Reactions/`，以及按 C8 要求新增的两个 `.agents/skills/chemex-*` 注册文件。
- 开始前 `02_reactions/` 与 `03_obsidian_vault` 不存在，故生产库没有“旧数据库迁移”；`store.connect` 在
  存在旧结构且 `user_version<1` 时先调 `sqlite3.Connection.backup` 写 `02_reactions/backups/` 再建新表，
  回归测试用带旧表的数据库证明备份内容保留。
- 旧 `dsh-plugin-chemdata/apps/local` 的测试工作没有写代码/数据文件；只在临时 pytest 目录和
  Python 缓存产生运行产物。完整基线结果见 `baseline_tests.md`。

## 5. 未接入/剩余风险（必须留痕）

1. **ChemDraw 剪贴板粘贴、旧 HTML 协作导出、旧 OCSR、旧云发布**未在 V1.1 UI 中接线；旧代码都还在
   原仓库，未被删。独立 V1.1 不声称这些能力已可用。若以后接回，在独立可选适配器里调用已审的
   底层能力，不让 V1.1 主链强依赖 Win32/Indigo/Node/云。
2. **没有 MinerU**：旧仓库与当前环境无调用器/可执行。缓存键是可插 parser 的；本轮不虚报 MinerU。
3. **旧编辑器真实语义未自动验证**（旧 E2E 历史 fixme）；本轮只实际验证“旧 Ketcher 构建能在新回环页
   加载到 ready”，以及页面 API 会话/不自动确认。没有冒称验证过人类视觉编辑全流程。
4. 五个 total-synthesis pilot 无机器可读 SMILES，保持 `unresolved`；W440 只有产物 SMILES（`partial`），
   不是完整反应映射。详见 acceptance，不要把这些草稿当金标签。
5. 强隔离边界：会话码是同机内存能力，不是抵抗同 OS 恶意代码的强身份认证；诚实边界写在 README。
