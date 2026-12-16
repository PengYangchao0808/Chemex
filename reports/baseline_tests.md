# ChemEx V1.1 — 原始测试基线与数据保护记录

> ⚠️ **历史快照（已被最新收口报告取代）**：本文件描述的是其标注日期的状态（数字/行为/口令等可能已过期）。当前真值、本轮修复与验收证据见 [FINAL_CLOSURE_ACCEPTANCE_20261216.md](../../60_reports/FINAL_CLOSURE_ACCEPTANCE_20261216.md)。

> 运行日期：2026-12-16（America/Guatemala）　｜　解释器：Python 3.12.7　｜　pytest 7.4.4（Windows）
> 旧仓库：`dsh-plugin-chemdata/`，分支 `feat/v0.1.1-benchmark`，HEAD
> `ce90eff5fa830697f738783c16999a04501f98ce`。完整 UTF-8 运行日志作为随附证据保存在
> `reports/evidence/legacy_baseline_full.txt`（本报告的原始摘录）。

## 1. 旧仓库状态（审计前/后）

- 审计前 `git status --porcelain` 已有：
  `M README.md`, `M apps/local/chemex_local/__init__.py`, `M apps/local/pyproject.toml`,
  `M apps/web/package.json`, `M package.json`, 以及未跟踪 `apps/local/README.md`,
  `apps/local/chemex_local/rph_e_bridge.py`, `apps/local/tests/w1_core/test_rph_e_bridge.py`。
  这是给用户的“原有、非本任务改动”快照；任务完成后再次运行 `git status --porcelain` 逐行相同。
- 本任务没有修改旧仓库任何跟踪文件。只从旧仓库读取/拷贝静态 Ketcher 构建到自己的
  `chemex/vendor/legacy_ketcher`。未改 LitScout、LitRxn、`30_literature` 的 PDF/SI、个人笔记。
- 旧目录已有较新的 RPH-E bridge 兼容壳；本基线没有把该壳当已通过的独立 V1.1 代码。

## 2. 原始测试命令与结果

在旧仓库根目录执行，把旧的 `apps/local` 放进 PYTHONPATH（否则顶层 conftest 找不到旧
`chemex_local`，会收集失败而不是真实测试结果）：

```powershell
$env:PYTHONPATH = (Resolve-Path apps/local).Path
$env:PYTHONDONTWRITEBYTECODE = "1"
python -m pytest -q -p no:cacheprovider apps/local/tests
```

**结果：10 failed, 223 passed, 2 skipped, 5 warnings in 27.43 s（exit 1）。** 没有删、改或跳过
旧测试来得好成绩；失败保留在基线里。

### 2.1 失败/跳过明细（原始结果）

| 数量 | 测试 | 原始原因 | 对本轮决策的影响 |
|---:|---|---|---|
| 8 | `w1_core/test_document.py` 的渲染/裁图/旋转/找不到页/路由等 8 个 | `ModuleNotFoundError: No module named 'pypdfium2'`，`apps/local/chemex_local/document/pdf.py:64` | 旧可渲染入口在环境里跑不起来；V1.1 不把它作为运行时依赖，改用已安装的 PyMuPDF，新测试独立测 PyMuPDF 缓存/裁图 |
| 1 | `w1_core/test_import.py::test_p05_reaction_ids_and_legacy_match_golden_fixture` | `AssertionError`：两组含 `baseline_sha...` 的字典不完全相等 | 旧 V1/V2 import 语义不能假定稳定；不把旧 import 迁入 V1.1 |
| 1 | `w3_roundtrip/test_publish.py::test_publish_uploads_content_addressed_assets_then_commits` | `AssertionError: {'crop','source:main','source:si'} >= {'context_page','crop','source:main'}`（缺 context_page） | 旧发布/cloud 路径并非全绿；V1.1 不做云发布，只做本地可信导出 |
| 2 skipped | 全量中的 async 用例（如 `w1_core/test_watch.py` 的 async def） | pytest 未装 pytest-asyncio，pytest 警告 async def 不原生支持而被跳过 | 未安装新 dev 插件/未把 skip 算 passed；V1.1 不常驻 watch |

另有先跑的定向 3 文件探针（`test_document.py`、`w2_depiction/test_pose.py`、`test_align.py`）：
**8 failed, 39 passed in 1.39 s**；8 个失败全在 `test_document.py`，与全量原因一致。该探针用于
确认复用候选的 `depiction` 几何测试本身可通过，未作为“全量 base”混算。

### 2.2 基线复跑的证据

- 原始完整 stdout/stderr 的日志文件是 `reports/evidence/legacy_baseline_full.txt`；
  最后摘要行就是下一行原文：
  `10 failed, 223 passed, 2 skipped, 5 warnings in 27.43s`。
- 本次没有安装 `pypdfium2` 或修改旧环境来“修绿”基线；旧仓库的失败留给旧仓库所有者。
- 环境里 RDKit/PyMuPDF/Pillow 可用，这是新 V1.1 测试能跑真实 PDF 与 RDKit 验证的前提。

## 3. 数据保护与备份检查

- 读域：`30_literature/pipeline/archive/` 下 5 篇全合成 + 1 篇方法学主文及已有 SI。只读取 PDF；
  自始至终未下载 PDF/SI、未改动其内容/文件名。原文件哈希记录在 `02_reactions.documents.document_sha256`。
- 初始工作区**没有** `02_reactions/`、`03_obsidian_vault/`，也没有可迁移的活动 ChemEx SQLite；所以
  生产运行是首建库，没有旧库可备份。`chemex.store.connect` 的迁移路径已经实现：遇到旧的
  `user_version<1` 数据库先 `SOURCE.backup(DEST)` 到 `02_reactions/backups/*.sqlite3`，再做 schema
  更新。`tests/test_core.py::test_sqlite_backup_api_migration_and_public_view` 用一个真正的旧
  SQLite 表验证：备份存在且旧行 `keep` 仍可读，第二次 connect 不重复备份。
- 生产数据中的源 PDF/SI 路径全部为相对工作区根的路径；证据裁图相对 `02_reactions/`；卡件资产
  相对 Obsidian 根。没有把个人笔记路径写入数据库；vault 只创建 `30_Reactions/RXN-*.md` 和
  `90_Assets/Reactions/<rxn>/`。没有删除任何用户笔记/历史审核记录/原始 PDF/SI。
- 导出/原子写：缓存目录、结构图片、裁图、卡件、credit JSONL、SQLite 备份均先写临时件再
  `os.replace`；例外是 `Path.write_text` 只用于本报告/测试临时文件，不用于正式审核写。
- 截止本报告，生产 `02_reactions.chemex.sqlite3` 的 `reviews` 行数 0，
  `reviewed_payload` 非空行 0，`review_status='human_confirmed'` 行 0（没有 Agent 自签）。

## 4. 新包测试基线（本轮自己的验收）

完成实现后从 `chemex/` 运行 `python -m pytest -q -p no:cacheprovider tests`。测试覆盖产率账本、
结构校验/partial、schema/view/备份、解析损坏恢复、抽取键、pdf-dir/manifest 共享链、SI 增量、
Tier 升级、提示词重抽取、非受信不能确认、可信服务确认、人工结果重抽取不覆盖、结构修改重绘与
失效记录、sync dry-run 计数/不自动确认/防重复、HTTP Origin/Token、回环绑定、旧 Ketcher 静态
资源存在。最终通过数见 `acceptance_report.md` 的测试结果（不在此处预先声称）。
