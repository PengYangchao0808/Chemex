# ChemEx V1.1 — 最终开发与验收报告

> ⚠️ **历史快照（已被最新收口报告取代）**：本文件描述的是其标注日期的状态（数字/行为/口令等可能已过期）。当前真值、本轮修复与验收证据见 [FINAL_CLOSURE_ACCEPTANCE_20261216.md](../../60_reports/FINAL_CLOSURE_ACCEPTANCE_20261216.md)。

> **历史文档（重构前）：** 本报告记录最初的 V1.1 实现（Meta Bind 双向卡、`sync-reviews`、代码包内 Ketcher vendor、PNG 结构图等）。这些行为已被后续重构取代。当前状态（旧版引擎直接接线、盲测、W440 补全、无口令工作台、pythonw 自启、生产行数 1,480）请以 [legacy_integration_report.md](legacy_integration_report.md) 为准；[refactor_report.md](refactor_report.md) 是中间阶段历史。以下数字仅作历史基线保留。

> 日期：2026-12-16（America/Guatemala）　｜　包版本：`chemex 1.1.0`　｜　新包位置：`chemex/`
> 工作区根：`E:\Calculations\AI4S_ML_Studys\Phobol`　｜　Python 3.12.7；Chrome 158.0.8127.108
> 结论：**本地可运行、可安装、可复现的 V1.1 开发候选主干完成**。54 条真实 pilot 记录全部是机器草稿；
> 没有任何 Agent 自签的 `human_confirmed`；明确列出的中间件兼容缺口（ChemDraw 粘贴、HTML 协作、
> MinerU 适配器、OCSR、完整反应结构）并未冒称通过。

## 1. 交付物与范围

| 交付 | 实际位置 |
|---|---|
| 独立可安装 Python 包 | `chemex/pyproject.toml`、`chemex/*.py`（10 个生产模块） |
| 独立运行 CLI | `python -m chemex`（语料见 `chemex --help`；console script 也定义为 `chemex`） |
| 数据/缓存/审核库 | `02_reactions/chemex.sqlite3`、`parsed_raw/`、`drafts/`、`assets/`、`backups/`、`pilot6/`、`reports/` |
| Obsidian 审核卡 | `03_obsidian_vault/30_Reactions/RXN-*.md`（54 张）；`90_Assets/Reactions/<rxn>/`（219 个资产） |
| 旧版结构编辑器 | `chemex/vendor/legacy_ketcher/**`（旧 dist 14 个静态文件，41,512,169 B，原样 bytes）；新回环页薄宿主 |
| C0/C1–C8 报告 | `chemex/reports/{legacy_inventory,reuse_plan,baseline_tests,acceptance_report}.md` |
| 新测试 | `chemex/tests/`：20 passed（最终日志 `reports/evidence/chemex_tests.txt`） |
| DSH Skill ×2 | `.agents/skills/chemex-extract/SKILL.md`、`.agents/skills/chemex-review/SKILL.md`；本会话 skill 目录已见两者 |

执行范围遵守：未改 LitScout/LitRxn，未改旧 `dsh-plugin-chemdata` 的跟踪文件，未删旧 PDF/SI/审核/原始实验
数据，未改个人笔记。写域为 `chemex/`、`02_reactions/`、`03_obsidian_vault/30_Reactions/`、
`03_obsidian_vault/90_Assets/Reactions/`，以及为 C8 注册新增的两个 `.agents/skills/chemex-*`。

## 2. C0–C8 实施/验收对照

| 阶段 | 状态 | 已做/证据 | 范围边界（如有） |
|---|---|---|---|
| C0 旧资产盘点 | 已交 | [legacy_inventory.md](legacy_inventory.md)、[reuse_plan.md](reuse_plan.md)、[baseline_tests.md](baseline_tests.md)；逐模块实际入口、依赖、旧测试状态、复用度；旧仓库 HEAD/脏状态记在 baseline | 在旧仓库/环境未找到 MinerU 调用器；旧 document 8 个测试因缺 pypdfium2 失败，作为基线保留 |
| C1 独立输入与缓存 | 已实现并测 | 两个入口同一 `extract_sources`：`--pdf-dir` 与 `--manifest`。`parsed_raw/<parse_key>/{content.md,layout.json,images/,complete.json}`；`drafts/<extraction_key>.json`；解析/抽取键公式见 README；同 PDF 第二遍解析调用 0；坏缓存重建`cache_recovered`；不想重用的新 SI 只解析它 | 默认 parser 是 PyMuPDF 块解析，不是 MinerU；无网络/OCR |
| C2 五张业务表 | 已实现 | SQLite `documents,series,reactions,evidence,reviews`；CHECK/UNIQUE/FK、备份迁移、`v_reactions_v1` 只读 VIEW。生产计数：documents 10、series 6、reactions 54、evidence 116、reviews 0 | 生产 reviews=0 是因为没有人类动手确认；不算失败，也不能由 Agent 补 |
| C3 Tier-1/Tier-2 | 已实现 | 五篇 Tier-1 关键环加成各 1 条；`W4401793206` Tier-2 49 条=47 个 SI 产物表征行+2 个正文优化对照。保留条件继承/来源、Entry/procedure 分离、产率范围、dr/ee、环/选择性。详细逐篇见 §3 | 条件跨行继承中未能逐 Entry 解析的温度/时间留 `ENTRY_TEMP_TIME_NOT_RESOLVED`；不猜值 |
| C4 六篇 Pilot | 已交真实报告 | 六套 `02_reactions/pilot6/<paper_id>/{extraction.jsonl,evidence.jsonl,structures/,crops/,quality_report.json}`；主文/SI 身份/哈希逐篇有真实报告 | 五篇全合成无机器 SMILES，结构 unresolved；方法学 49 行只有产物 SMILES partial；报告中如实列失败/待审 |
| C5 化学校验 | 已实现并测 | yield 账本：85%→product 85、0%→zero_yield 0、NR/Trace→null、<5%→upper 5、decomp/未报告→null；text→低位/上限；结构八字段保留；RDKit 规范化/哈希；坏 SMILES flag；歧义进 flags 待人工；不把 NR 补零 | 未自动解绝对/相对立体化学；无 atom mapping 时 `formed_bonds/broken_bonds` 为 null；不伪造结构 |
| C6 Obsidian 审核工作台 | 已实现并生成真实卡 | 54 张真实卡：左右两栏（原文证据裁图/引用 vs RDKit 结构或明确“未解析”占位）、条件/产率/dr/ee、原文 PDF 跳转、Meta Bind `INPUT` 与按钮；`sync-reviews --dry-run` 固定七项计数。页面 screenshot 证明 Ketcher 已加载 | 未使用旧 React 项目列表；左右“刷卡”手势未做，保留确认/需修正/排除语义。W440 卡结构是 partial 产物图，不是完整反应图 |
| C7 结构编辑器与写回 | 主链已实现、真实浏览器已验 | `chemex editor` 默认仅 127.0.0.1；会话码/Origin/Host/请求 ID 校验；`/assets/`、`/ketcher/` 只读别名指旧 Ketcher 构建；`apply_review_patch` 单写入口；base_revision 冲突 409；RDKit 校验/结构哈希/新图/失效记录/卡同步；`sync-reviews --dry-run` 七项计数 | 正式 `human_confirmed` 路径仅由带 token 的服务进程触发；生产未由 Agent 点击。旧 HTML 协作/云发布、ChemDraw 粘贴、OCSR 未接线（不是已完成） |
| C8 DSH Skills | 已注册并用 catalog 复核 | 两个 `.agents/skills/chemex-*`：extract 只读/生成草稿/不触碰信任写；review 只预览/冲突/建议/可信导出。会话 skill catalog 已替换出现两项，且两个 skill 被本会话成功加载 | 两 Skill 均禁止调用 `apply_review_patch`/自签；生产中没有穿过该禁令 |

## 3. 六篇真实 Pilot 的结果（逐篇质量报告为准）

所有 DOI、标题、PDF/SI 页码和原文句子来自本地已有归档与解析文本；没有联网下载 PDF。先核实：
主文/SI 的 SHA-256、物理页码、源路径相对；原文身份和证据哈希在 `quality_report.json`/`documents`/`evidence` 表。
``text
02_reactions/pilot6/
  W2942533607/  W3014483157/  W4362736944/
  W2951154017/  W3091539140/  W4401793206/
```

| # / paper_id | DOI | Tier | 正文 / SI | 提取的核心反应、定位（数量） | yield_raw → 标准结果；选择性 | 证据行 / 可回溯率 | 结构状态 |
|---|---|---:|---|---|---|---|---|
| 01 `W2942533607` Himalensine A | 10.1021/acs.orglett.9b01184 | 1 | 有 / 有（66 页） | 1 条。Scheme 2 的 14+BnNHOH→15→16（nitrone [3+2] 模型环加成） | `52%` over 3 steps → product=52，**yield_scope=sequence**，lower=upper=52；dr=single diastereomer（未写单步产率） | 4 / 1.0 | **unresolved**：无机器 SMILES；五元异噁唑烷为直接成环，D 环七元来自后续 RCM（31→87%），不混成一步；`RING_ASSIGNMENT_NEEDS_REVIEW` |
| 02 `W3014483157` Thebainone A | 10.1021/acs.orglett.0c00905 | 1 | 有 / **无** | 1 条。Scheme 3 的 crude 13 + N-methylhydroxylamine → 14 | `not reported` → not_reported=**null**（不是 0）；dr=ca. 10:1 (14:8-epi-14) | 4 / 1.0 | **unresolved**；无机器 SMILES；仅用已得正文事实，温度只有“low temperature” |
| 03 `W4362736944` Kopsone | 10.1021/acs.orglett.3c00838 | 1 | 有 / 有（115 页） | 1 条。Scheme 2 / SI p.15 的 eight-membered cyclic nitrone → tricyclic isoxazolidine 12 | `76%` → product=76，isolated，single_step；dr=13:1（SI p.15；正文仅写 76%）；TFA/CH2Cl2 reflux 1 h 后 Et3N reflux 4 h`time_h=4` | 4 / 1.0 | **unresolved**；直接产物为异噁唑烷，2-azabicyclo[3.3.1]nonane 含 N，不能算全碳 target carbocycle；八元环是 nitrone 环而不是新生成的碳环（待人工复核） |
| 04 `W2951154017` Sundiversifolide | 10.3987/com-08-s(f)67 | 1 | 有 / **无** | 1 条。Scheme 2(k) 的 9 + 7% NaOCl→isoxazolines 10+11 | `71%` → product=71，yield_type=isolated（所得 chromatographically separable mixture），lower=upper=71；dr=7:1 (10:11)；71% 是 **7:1 混合物总产率**，不是单异构体产率 | 4 / 1.0 | **unresolved**；nitrile oxide，不是 nitrone；直接成五元 isoxazoline，七元碳环在底物中已存在/稠合，非该步生成 |
| 05 `W3091539140` Mitrephorone A | 10.1021/jacs.0c09520 | 1 | 有 / 有（181 页 SI） | 1 条。Scheme 5 / 主文 p.5 的 oxime 24→PhI(OAc)2 氧化→nitrile oxide→isoxazoline 25（早期路线） | `64%` → product=64；single diastereomer（1H NMR）；与后续优化路线 38→26 (52%) 分开 | 4 / 1.0 | **unresolved**；作者文字明确“concomitant with 6-membered ring formation”；formed_ring_sizes=[5,6]、target=[6] 标 `RING_SIZES_FROM_AUTHOR_TEXT_NOT_GRAPH`，不是从图计算；早期溶剂/温度部分未报告 |
| 06 `W4401793206` Asymmetric Fe-clicking（方法学） | 10.1021/acscatal.4c03508 | 2 | 有 / 有（145 页 SI） | **49 条**：47 个 SI 产物表征行（3aa–3ui 中所有独立产物 ID；含 3aa、3ah 等跨页行） + 2 个正文 Table 1 优化对照（entry 7 Fe(OTf)2 89%/88% ee，entry 4 Fe(OTf)3 82%/79% ee）。每个 scope 行保留产物编号、yield、ee、General Procedure 继承证据 | 如 `3aa >99%`→product/lower=99/value=null（开下限）、ee=87；`3ar 92%, 98% ee`、`3av 63%, 95% ee`、`3li 96%, 95% ee` 与正文一致。SI isolated 3ab 82%/90% ee 与 entry 7 89%/88% ee 分开保留并标 `MAIN_SI_VALUE_DIFFERS_REVIEW_REQUIRED`（待人工不强行调和） | 96 / 1.0 | 49 行全 **partial**：47 个产物名经旧 OPSIN 2.10.0→SMILES（39 直出+8 个换行名整理后）全部 RDKit 规范化成功；**reactants 未指定、无 atom-mapped reaction SMILES**，只画产物，不冒充完整反应图 |

**汇总**：10 个文档（6 主文+4 SI，两个 2009/2020 文章在归档中确实没有 SI）；54 条反应全部 `review_status=draft`，
0 条 `human_confirmed`；116 条 evidence，**54/54 反应（100%）至少有一条定位证据**，116/116 落盘裁图存在（0 缺失）、
0 条 `EVIDENCE_UNVERIFIED`/`EVIDENCE_PARTIAL_QUOTE`。结构：5 unresolved + 49 partial；0 valid；0 invalid；
没有任何量产反应包含完整反应映射被冒称 valid。所有 54 条待人工处理。

### 3.1 首次真实运行性能（秒；单机 Windows，仅观测，不宣称加速结论）

| paper | parse_seconds | extract_seconds | ingest_seconds | pipeline total |
|---|---:|---:|---:|---:|
| W2942533607 | 5.5043 | 0.0044 | 0.1141 | 5.6295 |
| W3014483157 | 0.0650 | 0.0043 | 0.0912 | 0.1669 |
| W4362736944 | 2.2834 | 0.0045 | 0.0885 | 2.3833 |
| W2951154017 | 0.0468 | 0.0061 | 0.0525 | 0.1119 |
| W3091539140 | 1.5863 | 0.0043 | 0.0908 | 1.6884 |
| W4401793206 | 8.9377 | 0.0133 | 1.9021 | 10.8598 |
| **合计** | **18.4235** | **0.0369** | **2.3392** | **20.8398** |

数据来自 `02_reactions/reports/pilot_extraction_runs.json`（运行结束的 `papers[].seconds/extract_seconds/ingest_seconds`）；
“ingest”含 materialize、证据定位、裁图、SQLite 写入和 DB 提交，不包含卡片导出（六轮卡片导出另计，不在本表）。
首次运行 10 个文档全部 parser_invocations（对应 6 个 paper runs 的 2+1+2+1+2+2=10），每篇 extraction_invocations=1；
再次用同一 W294 manifest/draft 调 CLI：`parser_invocations=0, parser_cache_hits=2, extraction_invocations=0,
extraction_cache_hits=1, ingested=1, evidence_rows=4`。这是实际 CLI 输出，不是推断。

## 4. 验收项目逐项实测

| 5.11 验收项目 | 标准 | 实测 | 结果 |
|---|---|---|---|
| 独立 PDF 文件夹输入 | 通过 | 真实归档单篇目录经 `--pdf-dir`（未给 manifest，main+SI 自动同组，2 docs 解析，启发式草稿 ingested=2、evidence_rows=2）；自动测试覆盖嵌套目录、单篇根目录、flat `*_si.pdf` | **通过（有基础草稿的能力，不等同于有种子质量）** |
| 标准 Manifest 输入 | 通过 | 6 篇生产用 `chemex/pilots/manifests/<pid>.jsonl`：每行 doc_id/paper_id/doc_type/pdf 相对路径+doi/title；`documents_from_manifest` 校验必填/重复 doc_id；真实导入 10 docs | **通过** |
| 六篇 Pilot 逐篇真实报告 | 有 | `02_reactions/pilot6` 6 个目录，每个 extraction.jsonl/evidence.jsonl/structures/、crops/、quality_report.json；具体结果 §3 | **通过（结构待人工，见状态）** |
| 相同 PDF 重复解析 | 0 | 生产重复 W294 CLI: parser_invocations 0；新测试覆盖同源重复、SI 新增只解析新文件、Tier 升级 0 重解析、prompt 修改 0 重解析（exact counters） | **通过** |
| 原文证据可追溯 | 正式记录 100% | 54/54 reactions 有证据，116/116 crop 文件存在；所有 source_text 经页面块定位校验；无 EVIDENCE_UNVERIFIED；所有 source_path 相对；证据行在 extraction/evidence.jsonl 重复可验 | **通过（针对当前草稿记录；正式 human 版尚未产生）** |
| NR 错误补零 | 0 | `validate.standardize_yield` 测试 NR/Trace→null；生产 not_reported 有 numeric=0；no_reaction/trace/decomposition/below_limit 的 yield_value 非空=0；W301 的未报告 yield_value=null | **通过** |
| 人类审核被覆盖 | 0 | 生产 0 条人工记录可被覆盖；单测：trusted confirm 后以同 provider 重抽取 skipped_human=1，reviewed_payload/machine/revision 原样；非 trusted confirm 抛 ReviewPermissionError | **通过（通过单测模拟 trusted 服务确认，非生产自签）** |
| 重复同步产生重复记录 | 0 | 生产 dry-run 54 卡：Scanned54 Changed0 Approved0 Needs fix0 Rejected0 Conflicts0 Unchanged54；单测普通编辑第 1 次 commit→revision+1/ reviews=1，第二次 sync→Changed0 Unchanged1、reviews 仍 1；重复 request_id/base_revision 被拒绝 | **通过** |
| 结构修改重新绘图 | 通过 | 单测用真实服务写路径改 `C=CC>>CCC`→`C=C>>CC`：结构哈希改变、新 PNG 路径出现（旧图保留）、`invalidations/..json` 写出、`CALCULATION_INPUT_INVALIDATED` flag、reviewed_payload.structure 一致 | **通过（服务层单测；不是生产自签测试）** |
| 旧版结构编辑器实际验证 | 实际验证 | 真实 headless Chrome 158 打开生产 W440 卡（RXN-006458）的 `action=edit`，旧 Ketcher chunk + WASM 加载，页面文字“Ketcher 已就绪（旧版构建，静态资源本地加载）”，未点击确认；截图 `reports/editor_ketcher_verified.png`、verification JSON 注明 `confirm_clicked:false`、reaction_id/revision/chrome 版本 | **通过（加载/就绪已验；人类视觉编辑语义未冒充已验证）** |
| DSH Skill | 2 个 | 两个文件在 `.agents/skills`；新会话 catalog 提示已出现两项；本会话分别成功 `skill('chemex-extract')`、`skill('chemex-review')` 加载。内容禁止自签、要求 dry-run/可信导出 | **通过** |
| 新增生产代码 | 目标 400–700 行 | **10 个生产 .py，2,162 物理行（1,923 非空行）**，超出预算。预算解释见 §5；没有把测试/静态模板/第三方算进去 | **超预算，已说明** |

## 5. 代码/资产预算账（分类分别统计）

| 类别 | 文件数 | 行数 / 大小 | 说明 |
|---|---:|---:|---|
| 新增生产代码 `chemex/*.py` | 10 | **2,162 行物理；1,923 非空** | cache292, cli108, editor240, extract483, review514, store228, util82, validate208, `__init__`4, `__main__`3（物理行） |
| 迁移的旧 Python 生产代码 | 0 | 0 行 | 旧 `chemex_local` / skills 代码没有复制进新生产包；只复用静态 Ketcher 资产与实际 OPSIN jar 能力 |
| 新测试 `chemex/tests/*.py` | 3 | 416 行 | 20 passed，0 failed，0 skipped（本轮）；含 conftest |
| 开发/验收脚本 `chemex/scripts/*.py` | 2 | 366 行 | run_pilots、Chrome CDP 验证；不计入生产 |
| 静态模板 `chemex/static/*.html` | 2 | 282 行 | editor.html、ketcher_iframe 宿主（new thin host；不是新编辑器引擎） |
| 文档/报告 `chemex/README.md + chemex/reports/*.md` | 5 | 577 行 | 含本报告；不含生成的 quality JSON / 原始日志 |
| 真实种子/清单数据 `chemex/pilots` | 6 JSON + 6 JSONL | 6,377 JSON 行 + 10 manifest 行 | LLM/人工初稿数据，明确不是生产代码；每个 draft 带 evidence 与 notes |
| 第三方/旧静态资产 `chemex/vendor/legacy_ketcher` | 14（+1 provenance md） | 41,512,169 B | 6 js、4 css、3 wasm、1 manifest；minified/二进制不按行衡量，单列 |

**超预算解释。** 2,162 物理行约为 700 目标的三倍。主要行数在审核写路径与本地服务（review 514 +
editor 240）、抽取/缓存/validator（483+292+208）、五表与备份 store（228）。这些直接对应契约同时要求的
C1–C7（损坏恢复、人工不可覆盖、受信会话/同源校验、版本冲突、Meta Bind 投影、结构失效记录、真实数据
质量报告）；没有引入通用框架、异步调度、云服务、数据库 ORM 或重复下载器。若把预算硬压回 700，
替代只能是删掉受信审计边界/结构回写/卡投影（即删功能），或把逻辑藏进模板/脚本使账目失真——两者都
违反更高优先原则，所以没有做。若只算可读的非空行仍 1,923，结论相同；预算超了，不粉饰。

## 6. 复现命令（真实环境；console 不在 PATH 时用 python -m）

```powershell
# 工作区根
python -m pip install -e ./chemex --no-deps
python -m chemex --version
python -m chemex status --data-dir 02_reactions
python -m chemex sync-reviews --dry-run --json --data-dir 02_reactions
# 重新投影卡片（不会改审核状态/不确认）
python -m chemex cards --data-dir 02_reactions

# 新包回归（最终日志 reports/evidence/chemex_tests.txt）
Push-Location chemex; python -m pytest -q -p no:cacheprovider tests; Pop-Location

# 六篇真实 pilot 的批量生成（默认写 02_reactions 与 03_obsidian_vault；有已审行会 skipped_human）
python chemex/scripts/run_pilots.py
# 用可用 Chrome 真实打开并等待旧版 Ketcher 就绪（不点确认）
python chemex/scripts/verify_editor_browser.py
# 只导出已人工确认结果（当前 count=0 的真实行为）
python -m chemex export --out 02_reactions/exports/verified_v1.jsonl --data-dir 02_reactions
```

自动验收原始文件：
- 新包 20 passed：`chemex/reports/evidence/chemex_tests.txt`
- 旧仓库全量原始 log（UTF-8）：`chemex/reports/evidence/legacy_baseline_full.txt`（10 failed, 223 passed, 2 skipped）
- 真实浏览器截图：`chemex/reports/editor_ketcher_verified.png`（1484×1005；未点确认）
- 真实浏览器机器证据：`chemex/reports/editor_ketcher_verification.json`（Ketcher 就绪、reaction_id=RXN-006458、rev0、confirm_clicked=false、Chrome158）
- pilot 逐篇质量：`02_reactions/pilot6/<paper_id>/quality_report.json`；聚合输入：`02_reactions/reports/pilot_extraction_runs.json`、`pilot_index.json`

## 7. 不能宣称完成的事项（诚实边界）

1. **生产尚未有人工确认**：reviews=0、reviewed_payload=0、human_confirmed=0。大语言模型/Agent 没有
   点过生产 Confirm。可信确认/结构修改重绘是临时 pytest 工作区中模拟人工、通过受信服务 capability
   测通的；这些测试不写生产库。
2. **结构提取不完整**：5 个全合成级反应没有可验证机器结构（unresolved）；W440 49 条只有产物
   SMILES（partial），reactants 与 formed/broken bonds 未自动建立。没有 atom-mapped reaction
   SMILES 的候选全都保留人工 flag，不用“看起来像”的结构糊过去。
3. **Tier-2 条件**：47 个 SI 表征行产率/ee 有逐行原文，但逐条温度/时间/溶剂不是每行都有结构化原文；
   使用通用 General Procedure 的来源字段并标未解析项。W440 的行数 49 是已处理/表征的完整集合
   （47 SI product IDs + 2 controls），不是声称已覆盖论文正文可能另外画出的 54 个示例总数。
4. **旧兼容缺口**：ChemDraw 剪贴板粘贴、HTML 协作导出、Cloud 发布、旧 OCSR、双人协作均未在 V1.1
   UI 接线；旧代码在原仓库保留未删。MinerU 在旧仓库无调用器，本版不是 MinerU 适配器。没有
   冒称这些 C0 兼容项“通过”。
5. **同 OS 账号的强身份边界**：回环服务+内存会话码+同源校验阻止普通 Agent/CLI 自签（相应测试与
   403 证明），不等于抵抗同账号恶意程序的强身份认证。需要独立账号/硬件签名时才可声称对抗该威胁；
   README 已如实写明。不能仅靠 Skill 文字，所以我们才把确认能力放在服务进程的会话码与
   `trusted=True` 内部参数上；但仍不夸大为强认证。
6. **未做联网检索/下载/SI 新获取**：Pilot 06 用本地既有的 `W4401793206` 方法学文章及 SI；两篇缺少
   SI 的 paper 只使用已得主文事实，不拿“见 Supporting Information”当产率证据。
