# ChemEx V1.1 — 旧版引擎接线、盲测与无口令集成报告
> ⚠️ **历史快照（已被最新收口报告取代）**：本文件描述的是其标注日期的状态（数字/行为/口令等可能已过期）。当前真值、本轮修复与验收证据见 [FINAL_CLOSURE_ACCEPTANCE_20261216.md](../../60_reports/FINAL_CLOSURE_ACCEPTANCE_20261216.md)。

日期：2026-12-16（America/Guatemala）｜工作区：E:\Calculations\AI4S_ML_Studys\Phobol

## 0. 结论
- 旧仓库 `dsh-plugin-chemdata` 的化学/文档能力已通过 `chemex/legacy.py` **直接接线**（不是重写，也未修改旧仓库）：旧 `clipboard`、`document/pdf.py`、`ocsr`、`docindex.py`、`normalize.py`、`name2structure.py` 均在真实运行链里被调用。旧仓库 `git status --short` 与基线一致（5 个原有已改 + 3 个原有未跟踪条目）。
- `chemex/*.py` 生产代码 **1,480 行**（14 文件，≤1,500）；新增接线/规则/自启模块集中在 `legacy.py`、`chem.py`、`auto_extract.py`、`autostart.py`。
- `pypdfium2 5.15.2` 已安装：旧仓库全量 **232 passed, 1 failed, 2 skipped**（原 8 个 document 缺包失败恢复通过；唯一失败为原有 `test_import.py::test_p05_reaction_ids_and_legacy_match_golden_fixture` 历史 golden 断言），旧 `apps/clipboard/tests` **88 passed, 4 skipped**；日志 `evidence/legacy_tests_after_pypdfium2.txt`、`evidence/legacy_clipboard_tests.txt`。
- 新回归 **25 passed**（`evidence/chemex_tests.txt`）。生产库：81 反应全部 draft、**human_confirmed=0**；49 条 reviews 是 W440 结构补全的草稿修改事件（source `w440-structure-completion`），不是人工确认。
- 两篇盲测（cohort73 原始 PDF、无 JSON 种子）：全合成 W2809666754 检出 2 个文本/yield 候选、结构 0；方法学 W2176528826 提取 25/26 个 Table 2 产物、22/26 得到完整 valid 反应（84.6%），yield 25/25 匹配。
- W4401793206：49/49 产物补全为 `reactants>>products` 完整 valid 结构，均 2 个新成键、2 个键级变化、一个新 5 元环、新碳环空；0 歧义。
- ChemDraw 原机剪贴板（CDX/MDLCT/文本，旧 Win32+Indigo）在真实 Obsidian 分屏工作台实测粘贴复杂全合成反应物/产物并载入 Ketcher/保存；旧 OCSR 入口已接线，但 MolScribe 未安装，端点 503 不返回桩结构（旧 core 试跑 stub 警告留证）。
- 口令/token/Cookie/解锁页全部删除；当前用户 `pythonw.exe` 登录静默自启已注册并实测（MainWindowHandle=0、重复启动退出 0、单监听 127.0.0.1:8765）；一键卸载脚本实测后已重新注册。
- 隔离副本上真实复杂反应验收：补全反应物后的 W440 `RXN-933201` 与经 ChemDraw 粘贴补全的全合成 `RXN-068133` 均在真实 Obsidian 分屏两步确认、左卡自动刷新；`export count=2`；`litrxn freeze --project phorbol --version 002 --dry-run` 返回 `verified=2, computation_ready=2`。生产库仍 0 条人工确认。

## 1. 实际复用/接线模块清单
| 旧仓库模块 | 接线位置（chemex 新代码） | 实际调用能力 | 实测证据 |
|---|---|---|---|
| `apps/local/chemex_local/clipboard/{__init__,native,win32_backend,parse,formats,mdlct,providers,errors}.py` | `legacy.clipboard_*` → `/api/chemdraw/paste` → 工作台按钮 | `read_native_candidate`、`parse_clipboard_payload_safe`、`write_native_structure`、`native_probe`；CDX/MDLCT/CDXML/Molfile/SMILES | 旧 clipboard 套件 88 passed/4 skipped；`evidence/chemdraw_clipboard_{reactant,product}.json`；Obsidian 粘贴截图 |
| `apps/local/chemex_local/document/pdf.py` | `legacy.pdf_crop/write_pdf_crop` → `extract._locate_evidence` | `crop_png`（pypdfium2 页面渲染、归一化 bbox 裁图、旋转应用） | 旧 document 8 个失败恢复；盲测 52 张新裁图 52/52 存在；W217 50、W280 2 |
| `apps/local/chemex_local/ocsr/routes.py` + `apps/ocsr/{__init__,provider,service,imaging,postprocess,errors}.py` | `legacy.ocsr_status/ocsr_recognize` → `/api/ocsr` | `load_ocsr_core`、`provider_status`、`recognize_image`（MolScribe 惰性入口） | `evidence/ocsr_trial.json`；`/api/ocsr` 无模型返回 503、无 structure |
| `skills/chemdata/scripts/docindex.py` | `legacy.docindex` → `auto_extract._index` | `build_index`（PDF 提取、命名产物块、实验段/表格 yield、compound labels） | 盲测 `legacy_docindex.json` 缓存；W217 Table 2 召回；冷启动计时 |
| `skills/chemdata/scripts/name2structure.py` | `legacy.opsin_batch` → `auto_extract.auto_provider` | `_resolve_items` 批量 JVM OPSIN（旧 `opsin-cli.jar`） | W217 22 条 valid 产物名来源；W440 原有产物名 OPSIN 保留 |
| `skills/chemdata/scripts/normalize.py` | `legacy.yield_basis` → `auto_extract._procedure_candidates` | `parse_yield` 的 isolated/NMR/crude basisHint | W217 25/25 产率数值与 Table 2 匹配；W440 yield 保留 |
| `skills/chemdata/scripts/chemistry.py` | `legacy.scripts` 同目录加载 | 旧化学校验脚本可 import；新链主结构校验仍走 `chemex.validate`+RDKit | 旧 scripts 模块未改 |
| `apps/local/chemex_local/rph_e_bridge.py`、`workspace`、`review`、`publication`、`depiction`、`watch`、`api` | 未作为新运行时依赖 | 未迁移/未改 | 旧仓库只读 |

新包中的薄适配/新能力（不是复制旧实现）：`chemex/legacy.py` 直接 import 旧模块；`chemex/auto_extract.py` 组装旧 docindex+OPSIN+归一化；`chemex/chem.py` 为本次新增的 RDKit retro-[3+2] 模板与 RDKit 图比对兜底（RXNMapper 未安装，未调用）；`chemex/autostart.py` 仅注册表/命令字符串。

## 2. chemex 最终各 .py 行数（生产）
| 文件 | 行数 | 作用 |
|---|---:|---|
| `autostart.py` | 34 | 当前用户 pythonw 登录自启 install/uninstall/status |
| `auto_extract.py` | 134 | 旧 docindex/命名产物/命名块 + OPSIN + RDKit 模板自动抽取 |
| `cache.py` | 155 | 解析缓存、SQLite 状态优先、file_digest |
| `chem.py` | 97 | retro-[3+2] 反应物补全、成断键/成环/碳环图比对、分析兜底 |
| `cli.py` | 56 | extract/editor/cards/status/export/autostart |
| `editor.py` | 180 | 无口令回环服务、工作台 API、ChemDraw/OCSR/审核端点、端口去重 |
| `extract.py` | 260 | 共享提取链、旧 pypdfium2 裁图接线、抽取缓存 |
| `legacy.py` | 79 | 旧仓库模块懒加载/参数桥 |
| `review.py` | 225 | 只读卡、唯一写入口、环分析自动填充、失效规则 |
| `store.py` | 108 | SQLite schema/WAL/备份/getters |
| `util.py` | 27 | 原子写、hashlib.file_digest、JSON 工具 |
| `validate.py` | 121 | 产率账本、结构规范化/校验、SVG |
| `__init__.py` | 2 | 版本 |
| `__main__.py` | 2 | 入口 |
| **合计** | **1,480** | **≤1,500** |

非生产：tests 约 800+ 行、static ~560 行、scripts 370 行；未计入 1,500 预算。

## 3. 2 篇 cohort73 新论文盲测（无手写种子）
选择仅依据 `00_registry/cohorts/cohort73.jsonl` 元数据（未处理、eligible、标题）；输入 manifest 只含原始 PDF 相对路径（`02_reactions/blind_tests/<pid>/manifest.jsonl`），**没有起草/编写任何 reaction JSON 种子**。命令：
```powershell
python -m chemex extract --manifest 02_reactions/blind_tests/W2809666754/manifest.jsonl --tier 1 --extractor legacy-auto --data-dir 02_reactions --no-cards
python -m chemex extract --manifest 02_reactions/blind_tests/W2176528826/manifest.jsonl --tier 2 --extractor legacy-auto --data-dir 02_reactions --no-cards
```

冷启动（全新 staging，未命中解析/抽取缓存，日志 `evidence/blind_cold_*.json`）：
- W2809666754（2018 JACS 全合成 Isodihydrokoumine, Taberpsychine, Isodihydroukoumine N4-Oxide；2 文档 115 页）：`parser_invocations=2, extraction_invocations=1, elapsed=2.16s`（wall 2.38s）。
- W2176528826（2015 RSC Adv 方法学 mechanochemical nitrone cycloaddition；3 文档 44 页）：`parser_invocations=3, extraction_invocations=1, elapsed=2.67s`（wall 2.87s）。
- 生产库最终 warm 运行缓存命中：W280 `parser_cache_hits=2, extraction_cache_hits=1, elapsed=0.029s`；W217 `parser_cache_hits=3, extraction_cache_hits=1, elapsed=0.113s`（`evidence/blind_prod_*.json`）。

### W2809666754（全合成）
- 最终入生产 2 条：`RXN-424893`（77%，main p2 b4 模型体系）、`RXN-586658`（57%，main p3 b0，文本对应 nitrone 31 分子内环加成 57% 目标步骤）；均为 `LEGACY_AUTO_MAIN_TEXT_BLOCK`，**结构 unresolved**。
- 结构检出率 **0/1 目标步骤（0%）**；文本/yield 候选 2 条，其中 57% 候选命中关键步骤文本（RXN-586658），77% 是模型环加成片段。2 条证据裁图 2/2 已生成并通过旧 pypdfium2 裁图。
- 错误/缺口原因：旧 docindex 未在该 SI 中识别出带系统名的产物块（SI 为 22/23/33 编号式实验段，无 OPSIN 可解析英文名）；OCSR/MolScribe 未安装，未尝试伪造结构；旧主文文本块抽取把标题截为句中片段，reaction_title 可读性差。未做任何人工补写。

### W2176528826（方法学）
- Table 2 按原文行解析共 **26** 个产物条目（4a–4z）：最终入生产 **25** 条命名候选，**22 条 valid 完整反应**，3 条 unresolved；未检出 4y（1 条）。
- 候选 recall **25/26 = 96.15%**；完整 valid reaction recall **22/26 = 84.62%**；所有已提取条目产率与 Table 2 完全一致（25/25）；证据裁图 50/50 存在（每行 name block + table row 双证据），无 `EVIDENCE_PARTIAL_QUOTE`、无 `EVIDENCE_UNVERIFIED`。
- 已提取 valid 22 条：全部带 `PRODUCT_NAME_TO_SMILES_OPSIN` + `RING_ASSIGNMENT_AUTO_DERIVED`；retro 模板全部为 alkene（nitrone+alkene 分子内环加成），`formed_ring_sizes=[5,6]`、`target_carbocycle_sizes=[]` 各 22/22；每条形如产率=Table2、OPSIN 产物名（chromeno[4,3-c]isoxazole 系统名）。
- 错误项：
  - `4x`、`4z`：系统名含 `benzo[f]chromeno…`，OPSIN 返回 unparsed，保持 `unresolved`，flags `PRODUCT_NAME_OPSIN_UNPARSED`（不猜结构）。
  - `4o`：从实验段切出的名称块前缀混入前一段分析文本（`Anal. Calcd…`），OPSIN 不解析，`unresolved`。
  - `4y`：未在旧 docindex 命名块与表格行组合中检出（漏检 1）。
  - 22 条 valid 的环/键全部是通用 retro 模板图比对自动推导，未经人审核；`OPSIN 名称解析/融合环归属/反应物是否真实加料` 仍需人工在 Obsidian 卡/Ketcher 复核；生产全部 draft，无人工确认。
- 证据：`evidence/blind_quality.json`、`evidence/blind_prod_W2176528826.json`、`evidence/blind_cold_W2176528826.json`、`evidence/blind_cold_W2809666754.json`。

## 4. W4401793206 49 条结构补全与成环统计
- 生成前：49 条全部 `partial`（仅产物 SMILES），`reactants=[]`、reaction_smiles=null。
- 输入选择：49 条产物名已由旧 OPSIN 解析并 RDKit canonical 的产物 SMILES；对 W440 SI 59 个旧 docindex 实验段扫描未找到可解析的 nitrone/alkyne 反应物系统名（仅有产物名/编号），因此 **49/49 用 RDKit 通用 retro-[3+2] 模板**把产物裂解为 nitrone+alkyne 反应物并显式验证 RDKit 反应可构造。模板对 49/49 匹配，0 歧义（所有匹配数=1）；若歧义会保留 `RING_ASSIGNMENT_AMBIGUOUS`，工作台 CSS 将含 REVIEW/AMBIGUOUS/UNRESOLVED 等 flag 黄色高亮。
- 唯一写入路径：逐条调用 `review.apply_review_patch(..., decision="draft_edit", trusted=False, source="w440-structure-completion", reviewer="chemex-rdkit-retro-template")`；写入前 SQLite Backup API 备份（`02_reactions/backups/`，证据 `evidence/w440_completion.json` 的 `backup`）。49 条产生 49 条 `reviews`（非 confirm、非 human）；`review_status` 仍全部 `draft`。
- 结果统计（`evidence/w440_completion.json`）：
  - 完成 **49/49**，失败 0；structure_status **valid 49/49**（原 partial→valid）；每条 reactants **2**（nitrone+alkyne），产物 1。
  - `formed_bonds` 每行 2 个（新 C–C 与 C–O 成键，含 atom maps）；`broken_bonds` 每行 2 个键级变化（nitrone N=C 2→1、alkyne C≡C 3→2）；`formed_ring_sizes=[5]` 49/49；`target_carbocycle_sizes=[]` 49/49（[3+2] 只建 5 元 N/O 杂环，不新建碳环）；歧义 0；49 行均有 `RING_ASSIGNMENT_AUTO_DERIVED`；旧 `BOND_MAPPING_NOT_AVAILABLE`、`STRUCTURE_PRODUCT_ONLY_REACTANTS_UNRESOLVED` 已清除 49/49。
  - 例 `RXN-933201`（3ab，82%，isolated）：`CCC=[N+]([O-])Cc1ccccc1.O=C(C#Cc1ccccc1)N1CCOC1=O>>CC[C@H]1C(C(=O)N2CCOC2=O)=C(c2ccccc2)ON1Cc1ccccc1`。
- 生产现状：81 反应（原 54 + W280 2 + W217 25），全部 draft；`reviews` 49 全为 W440 补全的 `draft_edit`，`human_confirmed=0`；结构 valid 71（49+22）、unresolved 10；`v_reactions_v1` 81。未覆盖任何人工记录。

## 5. ChemDraw、旧 OCSR、自启、真实复杂反应隔离验收

### 5.1 ChemDraw 剪贴板（已实测）
- 旧 `clipboard` 文本/原机桥接均可用：`native_probe={"available": True, "platform": "win32", "pywin32": True}`。用旧 `write_native_structure` 把 W2012220063 的复杂全合成反应物/产物分别写入真实 Windows 剪贴板（格式 `CDX, MDLCT, CF_UNICODETEXT`，各自 roundtrip canonical SMILES 验证一致）；再用工作台“直接读取本机 ChemDraw 剪贴板”按钮通过 `/api/chemdraw/paste` 读回，provider=`indigo`、无错误，填入反应物/产物栏并载入 Ketcher。证据：`evidence/chemdraw_clipboard_reactant.json`、`evidence/chemdraw_clipboard_product.json`、`reports/obsidian_complex_chemdraw_ketcher.png`。
- 真实 Obsidian 1.15.1 分屏操作：右侧工作台为真实 iframe，ChemDraw 面板可见；先作为反应物、后作为产物粘贴，点“拼装反应式并载入 Ketcher”显示完整复杂环系/保护基反应；随后两步确认成功（见 5.4）。旧夹具 CDX 由 Indigo 1.49.0 writer 生成（不是截取真实 ChemDraw 应用导出），但桥接路径/CDX/MDLCT 格式与 ChemDraw Windows 剪贴板路径一致；此限制如实保留。

### 5.2 旧 OCSR / MolScribe 试跑
- 旧 `load_ocsr_core` 成功加载 `apps.ocsr`；`provider_status()` 返回 `molscribe=false`，原因：molscribe 未安装且需 torch<2.0（环境 torch 2.15.0+cpu 不匹配）。
- 直接调用旧 core `recognize_image` 的试跑：返回候选带有强制警告 `stub_provider: no real model`、`no model inference was performed` 等，这是占位物，**明确不作为结构**；记录 `evidence/ocsr_trial.json`。
- 新工作台 `/api/ocsr` 在调用前检查 `provider_status`，未安装模型时返回 HTTP 503 + provider 状态、不返回 structure；单元测试覆盖（有模型时才调用旧 core 返回真实候选）。当前生产盲测/验收未使用 OCSR 结果。

### 5.3 无口令与静默自启（实测）
- 删除：`passcode`、`launch_token`、`/api/unlock`、`chemex_session` Cookie、`HttpOnly/SameSite`、前端解锁 DOM/JS/`sessionStorage/localStorage token`。保留：仅 `127.0.0.1` 监听、Host 回环校验、POST 同源 Origin 校验、唯一写入口 `trusted=True` 只在服务器 confirm 分支、`source="loopback-editor"` 标记、确认后重抽取 `skipped_human` 不覆盖。
- 注册表 `HKCU\Software\Microsoft\Windows\CurrentVersion\Run` 值 `ChemExReviewWorkbench`：
  `"E:\\Anaconda\\pythonw.exe" -m chemex editor --port 8765 --data-dir "E:\\Calculations\\AI4S_ML_Studys\\Phobol\\02_reactions" --vault-dir "E:\\Calculations\\AI4S_ML_Studys\\Phobol\\03_obsidian_vault" --no-browser`
- 实测（`evidence/autostart_pythonw_test.json`）：首次 pythonw 启动 pid 43380，`/health` 1.57s 内 200（auth=loopback-only）；再次启动同命令 pid 52480 **返回码 0 并退出**，首进程仍存活，`Get-NetTCPConnection -LocalPort 8765 -State Listen` 仅 127.0.0.1:8765 owning pid 43380；`Get-Process pythonw` MainWindowHandle=0、无 MainWindowTitle、无控制台窗口。注册/状态 JSON：`evidence/autostart_install.json`、`evidence/autostart_status.json`。
- 一键卸载 `uninstall_autostart.bat` 实测（`evidence/autostart_uninstall_script.txt`）：运行后 `autostart status` registered=false；随后重新 `install` 恢复 registered=true（当前已注册；正在运行的 pythonw 进程不因卸载注册表项被强杀，脚本注释已说明）。手动起点仍为根目录 `start_review.bat`（无口令提示）。

### 5.4 隔离副本真实复杂反应与 litrxn freeze v002
工作区：`_scratch/complex_acceptance_ws`（生产 DB/assets/vault 的副本 + 额外全合成 W2012220063 经同一 `legacy-auto` 链入库 + `00_registry` 复制；不写生产）。在此副本里，故意把 W201 全合成自动行 `RXN-068133` 置为“尚未由 ChemDraw 粘贴补全”的 unresolved 草稿（保留原文证据/yield/系统名，清空结构计算字段），用于实测 ChemDraw 补全；W440 `RXN-933201` 保留自动补全反应物后的真实 valid rev1 draft。

1. 真实 Obsidian 1.15.1 窗口（右侧 `审核工作台.md` iframe，左侧只读卡），无口令直接加载；`evidence/complex_acceptance_prep.json`、`reports/obsidian_complex_before_chemdraw.png`（改前：左卡 RXN-068133 unresolved draft，右工作台未解析结构，ChemDraw 面板）。
2. ChemDraw 原生粘贴：设置剪贴板为旧版 CDX/MDLCT/文本的反应物/产物 → 工作台两次“直接读取本机 ChemDraw 剪贴板” → 状态 `provider=indigo`、两侧 SMILES 填充、拼装并载入 Ketcher（同一实例）；截图 `reports/obsidian_complex_chemdraw_ketcher.png`。
3. 两步确认 RXN-068133：HTTP 服务返回 `revision 1 · human_confirmed · decision confirm · 结构已重绘为 SVG · 对应只读卡已自动刷新`；DB 结构 valid，`formed_ring_sizes=[5]`、`target_carbocycle_sizes=[5]`（该糖基分子内环加成同时闭合的 5 元环由 RDKit 图比对给出）、formed bonds 2、broken/order changed bonds 2，flags `AWAITING_CHEMDRAW_PASTE`(夹具标记)+`RING_ASSIGNMENT_AUTO_DERIVED`；reviewer `obsidian-human`、source `loopback-editor`。左卡 DOM 自动变为 `human_confirmed/valid` 并引用 `structure-0a604c98822c.svg`；截图 `reports/obsidian_complex_full_synthesis_confirmed.png`，证据 `evidence/complex_full_synthesis_confirmed_card.md`。
4. 切到 W440 `RXN-933201`（自动补全反应物后的真实复杂反应，82% isolated，含 nitrone + 炔基 oxazolidinone）→ 两步确认 → `revision 2 · human_confirmed`，flags 无阻断项（`ENTRY_TEMP_TIME_NOT_RESOLVED, PRODUCT_NAME_TO_SMILES_OPSIN, RING_ASSIGNMENT_AUTO_DERIVED`）；左卡自动刷新为 human_confirmed/rev2；截图 `reports/obsidian_complex_w440_confirmed.png`，证据 `evidence/complex_w440_confirmed_card.md`。
5. 副本导出：`python -m chemex export --out <copy>/02_reactions/exports/verified_v1.jsonl --data-dir <copy>/02_reactions` → `count=2, sha256=935b24159b91c17d0115ef8f852d9ed30dbf95b1e13ed41d697cdb57291825cb`（`evidence/complex_acceptance_export.json`、`evidence/complex_acceptance_verified.jsonl`）。
6. `python -m litrxn freeze --root <copy> --project phorbol --version 002 --dry-run` → 输出 `counts: {input:84, verified:2, computation_ready:2, excluded:82}, batch: B002, target: 04_exports/verified_only/Phorbol_B002_v002`（`evidence/litrxn_freeze_v002_dryrun.json`）。随后在副本实际执行同一 freeze 生成 `computation_ready.jsonl`，2 行均 `computable=true`：RXN-068133（W2012220063，rev 1/1，reviewer obsidian-human，source loopback-editor）、RXN-933201（W4401793206，rev 2/2，reviewer obsidian-human，source loopback-editor）——`evidence/litrxn_freeze_v002.json`、`evidence/litrxn_v002_computation_ready.jsonl`、`evidence/litrxn_v002_manifest.json`。
7. 生产库未被验收确认：返回工作区查 `python -m chemex status --data-dir 02_reactions` 仍 `81 draft, reviews 49, human_confirmed 0`；人工确认只存在于临时副本，副本在验收后已/可清理（本报告证据已复制到 `chemex/reports`）。

## 6. 回归测试与剩余边界
- 新包最终：`python -m pytest -q -p no:cacheprovider tests` → **25 passed in 2.67s**。覆盖保持原有 20 逻辑并新增旧桥/ChemDraw/OCSR/无口令/环分析等；旧 `sync_reviews` 逻辑因删除由新流程测试替代。
- 旧仓库：232 passed/1 原有失败/2 async skip；clipboard 88 passed/4 原有 skip。未修改旧代码或数据。生产解析版本/配置 hash 未变，原缓存有效；W440 补全/盲测新文档/新裁图/SVG 均落生产，W440 backup API 快照保留。
- 已知缺口：OCSR 真实模型未装；盲测 W280 无结构、W217 3 unresolved+1 missing；W217/W440 自动反应物/成环字段均标 `RING_ASSIGNMENT_AUTO_DERIVED`，歧义 flag 保留黄色，人需复核；ChemDraw 原生 CDX 夹具来自 Indigo writer 而非真实 ChemDraw 捕获；RXNMapper 未安装，使用 RDKit 图形模板/比对；生产无人工确认。
