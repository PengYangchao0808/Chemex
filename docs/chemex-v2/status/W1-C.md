# W1-C · DSH 桥（inbox 投递 / V2→V1 兼容桥 / 已审导出）—— 状态报告

**任务**：`task-5`。**执行**：DSH-Bridge-Agent（`w1-bridge`）。
**写作用域**：`src/index.js`、`src/tools.js`、`src/chemex-v2/**`、`tests/v2/dsh/**`、`docs/chemex-v2/local.md`（未越界）。
**约束**：`docs/chemex-v2/00-decisions.md`（D1 保留 V1 工具/导出器、D3 作用域、D5 JCS 哈希、D6 命令、D8 约定）。
**结论**：5 个切片全部落地，门禁真实全绿；V1 三套基线 105 / 38 / 143 **无退化**。

## 1. 文件清单

| 文件 | 类型 | 作用 |
|---|---|---|
| `src/chemex-v2/paths.js` | 新增 | sha256（字节/文件/JCS）、id→路径段校验、原子写、导出目录约束、RFC 3339 时间 |
| `src/chemex-v2/queue.js` | 新增 | `enqueueReviewPackage` / `importIdFor` / `inboxDir` / `listInbox` |
| `src/chemex-v2/map.js` | 新增 | V2→V1 字段映射（条件/证据/结果/模板/flag/coverage/meta/provenance） |
| `src/chemex-v2/project.js` | 新增 | `projectToLegacyPackage` / `buildSidecar` / `writeProjection` / `resolveBaselineSha256` |
| `src/chemex-v2/runs.js` | 新增 | `resolveRun` / `latestPackage`（裸 runId 歧义显式报错） |
| `src/chemex-v2/history.js` | 新增 | `exportReviewHistory`（V1 revision/events → V2 可消费迁移记录） |
| `src/chemex-v2/export.js` | 新增 | `exportReviewedRun` / `filterVerifiedPackage` / `verifyExportFiles` |
| `src/tools.js` | 修改 | `chemdata_import` 校验入库后投递 inbox；新增 `chemdata_project_export`、`chemdata_export_reviewed` |
| `src/index.js` | 修改 | 新增 `projectId` 配置（默认 `proj_public_demo`），`resolvePaths` 输出 projectId |
| `tests/v2/dsh/bridge.test.mjs` | 新增 | 切片 1（5 条）+ 切片 4 Host 工具（5 条） |
| `tests/v2/dsh/project.test.mjs` | 新增 | 切片 2（7 条） |
| `tests/v2/dsh/export.test.mjs` | 新增 | 切片 3（7 条） |
| `tests/contracts/plugin.test.js` | 修改 | `EXPECTED_TOOLS` 11 → 13（新增 2 个桥工具）；导入用例追加 inbox 断言 |
| `docs/chemex-v2/local.md` | 新增 | 本地启动手册（workspace / 8765 / 5173 / inbox / 导出 / DSH Desktop Browser） |
| `docs/chemex-v2/status/W1-C.md` | 新增 | 本文件 |

## 2. 门禁（真实输出）

```
> node --test tests/v2/dsh/bridge.test.mjs tests/v2/dsh/export.test.mjs tests/v2/dsh/project.test.mjs
ℹ tests 24   ℹ pass 24   ℹ fail 0   ℹ cancelled 0   ℹ skipped 0
   （bridge 10 / export 7 / project 7）

> node --test tests/contracts tests/review
ℹ tests 105  ℹ pass 105  ℹ fail 0          # 基线 105，未退化

> node --test "tests/ui/*.test.mjs"
ℹ tests 38   ℹ pass 38   ℹ fail 0          # 基线 38，未退化

> python -m pytest tests/chemistry tests/skill tests/regression -q
143 passed in 4.07s                        # 基线 143，未退化

> python benchmark/run.py --config benchmark/configs/smoke-fixture.json --run-id smoke-fixture-w1c
run smoke-fixture-w1c: 1 tasks (0 resumed), runner=fixture, concurrency=2
run smoke-fixture-w1c: status=ok ok=1 failed=0 blocked=0
```

**关于 benchmark 命令**：任务书给的 `--config .../smoke-fixture.json`（不带 `--run-id`）在本机**会直接失败**，
因为 `benchmark/runs/smoke-fixture` 已被此前的基线运行占用（工具提示 `already exists ... use --resume or --run-id`）。
为拿到**真实执行结果**（而不是 `--resume` 复用旧产物），改用新 run id `smoke-fixture-w1c` 跑完整 fixture，
结果 `status=ok ok=1 failed=0 blocked=0`。`benchmark/runs/*` 已被 `.gitignore` 忽略，不产生提交副作用。
（PowerShell 会把 pytest 的 stderr 警告渲染成 `NativeCommandError`，退出码非 0 是壳的行为；pytest 自身输出
`143 passed`、无 failed。）

## 3. 切片实现要点

### 3.1 inbox 投递（`queue.js`）

- 先用 V1 frozen 契约校验（失败**不落盘**，连 `projects/` 都不创建）→ `sha256(文件字节)` →
  `import_id = sha256("<project>|<paper>|<run>|<package_sha256>")[:32]` → 写 `.<import_id>.tmp` →
  `fs.renameSync` 到 `<import_id>.json`。
- 目标存在且字节 sha256 相同 → `state: "identical"`（零新增、不覆盖）；同 id 不同字节 → `import_id_collision`。
- 路径段按 V1 id 文法校验，`..`/`/` 直接拒绝。
- 与 W1-A 的 `workspace/import_v1.py` 用**同一个** import_id 公式，Node/Python 两侧天然对齐。

### 3.2 V2 → V1 兼容桥（`map.js` + `project.js`）

- 一个 run 一个 package；V2 输入先过 `validatePaper`/`validateReaction`，输出再过 `review-package.schema.json`。
- 审核状态逐 outcome 映射：`verified → human_confirmed`、`flagged → needs_review`、`rejected → human_rejected`、
  `pending → machine`（experiment 侧 `pending → imported`）。**只有 verified 进「已审」**。
- V1 没有的字段一律不造：结构只有 `state:"reported"` 才写 V1 product species；`templateRef` 只在 V2 真有模板时写；
  `provenance.modelId = chemex-v2-projection`（不是伪造的抽取模型）。
- V1 契约要求的包级 `SEED_ROW_ANCHOR` 声明（无页码锚点必须有）由 `ensureSeedRowFlag` 补齐，`message` 写明来源。

**sidecar 字段清单**（`{ "<v1Id>": {...} }`，键为 `experimentId`，模板用 `templateId`）

| 字段 | 内容 |
|---|---|
| `molblock_v3000` | `[{ collection, participant_id, role, label, canonical_smiles, molblock_v3000, coordinate_origin, source_crop_id, depiction }]`；模板条目为 `[{ template_id, revision, scope_label, molblock_v3000, source_crop_id }]` |
| `selectivity` | `[{ outcome_id, field }]`，`field` 为 V2 `Outcome.selectivity` 原样 Field |
| `extra_evidence` | `[{ evidence_id, source_id, anchor, entry_label, quote }]`，`anchor` 为 V2 原始 anchor（保留 `seed_row`/`unresolved`） |
| `events` | 该实验的 V2 迁移事件序列（来自 `exportReviewHistory`，默认 `[]`） |
| 附加只读 | `reaction_id`、`last_decision`、`checks`（V2 事实原样引用，V1 无槽位） |

`manifest.json` 列出 `review-package.json` 与 `sidecar.json` 的 sha256，**且都是从磁盘回读后重算的**。

### 3.3 已审导出（`export.js`）

- 复用 `src/export.js#createExporter`（D1），`verifiedOnly` 时先 `filterVerifiedPackage`，再以只读 facade
  store/review 驱动同一个 exporter，输出到 `r<rev>-verified/`（**不覆盖**已存 revision 的导出目录）。
- 导出后 `verifyExportFiles` 逐文件回读比对 manifest sha256，不一致抛 `checksum_mismatch`（硬失败，不降级为警告）。
- 额外写 `reviewed-export.json`：V1 manifest 自身 sha256、每个数据文件 sha256、sidecar sha256、过滤计数。
- 可选 `sidecar` 同时落到导出目录并计入桥 manifest。

### 3.4 接进 Host（`tools.js` + `index.js`）

- `chemdata_import`：既有 schema 校验 → `store.putRevision`（完整 package 不变量，含 seed-row 声明）→ **之后**投递 inbox，
  返回值新增 `inbox` / `inboxError` 字段；投递失败不丢已入库的 revision，只报 `inboxError`。
  被 store 拒绝的包（例如缺 `SEED_ROW_ANCHOR`）**不会**进 inbox。
- 新增工具（命名沿用 `chemdata_*`）：
  - `chemdata_project_export`：V2 Paper/Reaction JSON → V1 package + sidecar + manifest（写 `<ws>/exports/**`）。
  - `chemdata_export_reviewed`：`chemdata_export` 的已审版本（`verifiedOnly`、`sidecarFile`、桥 manifest）。
- `src/index.js`：新增 `projectId` 配置项（默认 `proj_public_demo`），`resolvePaths()` 一并返回，投递目录可配置。

## 4. V1 计数是否变化

**总计数不变：105 / 38 / 143 全绿。** 改动只有两处，均在任务书允许范围内：

1. `tests/contracts/plugin.test.js`：`EXPECTED_TOOLS` 由 **11 项**改为 **13 项**（11 + 2），
   新增 `chemdata_project_export`、`chemdata_export_reviewed`，并把列表改为字典序；文件头注释写明「11 V1 + 2 W1-C 桥工具 = 13」。
   同文件 `assert.equal(registered.length, EXPECTED_TOOLS.length)` 与 `deepEqual(names.sort(), EXPECTED_TOOLS.sort())`
   两条断言自动跟随，未改其语义。
2. `tests/contracts/plugin.test.js` 的 `chemdata_import stores the demo package ...` 用例内**追加 4 条断言**
   （`inboxError === null`、`state ∈ {enqueued, identical}`、`path` 匹配 `inbox/<32hex>.json`、`import_id` 长度 32）。
   没有新增/删除测试用例，因此计数仍是 105。

未触碰：`src/store.js`、`src/review.js`、`src/export.js`、`src/schema.js`、`contracts/**`（V1 三个 schema 字节未动）、
`tests/review/**`、`tests/ui/**`、Python 侧任何文件。

## 5. 人工验收项（必须由人确认，本 Agent 无法自动化）

- **DSH Desktop 右侧 Browser 实测属人工验收项**：Windows 默认 `Ctrl+T` 打开侧栏 Browser →
  `http://127.0.0.1:8765`（成品）或 `http://127.0.0.1:5173`（开发）。
- 左侧 Agent 用 `chemdata_import` 投递 `p05` 后，**右侧原卡原位更新**（不整页刷新、不丢滚动位置）。
- 三层菜单（项目 → 论文 → 反应）与全屏切换可用。
- 键盘决策与按钮提交同一审核命令；人工确认只能来自 Web 侧（Agent 工具返回 `human_only_action`）。
- 逐步操作与清单见 `docs/chemex-v2/local.md` §7。

## 6. 已知边界（不谎报）

1. `chemex-local import/export/publish/apply-patch` 子命令在本波仍是显式 `not_implemented`（退出码 2），
   `apps/local/chemex_local/{api,watch,review}/` 目录在本波尚无 `.py`，因此
   「投递 inbox → 本地服务自动导入 → Web 审核」的**服务端自动段**目前由 W1-A 负责落实；
   本 Agent 交付并验证的是**文件协议层**（确定性 id、原子落盘、幂等、零新增）。
2. `verifiedOnly + format=xlsx` 需要 Python 运行时；缺失时报 `xlsx_unavailable`，不会静默退化。
3. `chemdata_project_export` 不需要 storage，但需要 `workspaceRoot`；未配置时报 `invalid_input`。
4. V1 事件没有 `before`/`after` Reaction 快照，迁出记录只提供 `operation_kind_hint`，**不冒充** v2 契约 `ReviewEvent`。
5. `p05` 的 V2 结构是 `unresolved`、`source_crops` 为空，因此投影出的 V1 product/结构字段为空、sidecar 的
   `molblock_v3000` 为 `[]` —— 这是数据事实，不是丢字段（真实 molblock 用 `synthetic-main-si` 夹具验证通过）。
