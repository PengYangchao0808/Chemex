# W1-A · 本地服务（工作区日志、导入、审核命令、WS）—— 状态报告

**任务**：`task-3`。**执行**：w1-local。**写作用域**：
`apps/local/chemex_local/{workspace,api,watch,document,review}/**`、`apps/local/tests/w1_core/**`。

本文件按切片追加，每完成一个切片就记录真实命令输出。

## 切片 1 · workspace 层 ✅

**模块**

| 文件 | 作用 |
|---|---|
| `workspace/paths.py` | 安全相对路径：拒绝绝对路径/盘符/`..`/分隔符/控制字符/Windows 保留名/尾部点或空格；`<sha256>` 段按 type 校验（64 位小写 hex）；`resolve_under()` 二次校验真实路径不越出根 |
| `workspace/hashing.py` | 从 `contracts/v2/jcs.py` 载入 RFC 8785 的 `canonical_json`/`sha256_hex`/`journal_line_hash`；Python 镜像 `encode_reaction_id`/`decode_reaction_id`（与 `runtime.mjs` 的 `encodeComponent` 一致，`-`→`%2D`） |
| `workspace/journal.py` | JournalLine 构造（`line_sha256=sha256(canonicalJson({...body,previous_sha256}))`）、append+`flush`+`fsync`、`scan_journal()` 长度+哈希+链校验、撕裂末行截断恢复（不抛异常）、中间行损坏抛 `JournalCorrupt` |
| `workspace/projection.py` | `PaperState`、`apply_body()`（ingest/review/apply_patch）、`serialize_projection()` 产出 `paper.json`/`reactions.json`、`status_counts()`；replay 同时建立 `import_id`/`client_op_id` 幂等索引 |
| `workspace/store.py` | `open_workspace()`、单进程 `threading.Lock` writer、`append_transaction[_ex]()`（日志先落盘→更新读模型→临时文件+`os.replace` 原子替换→广播）、`replay_paper()`、`archive_bytes()`、`subscribe()`；`os.replace` 失败保留已提交日志并标记投影脏，下次 open 由日志重建 |
| `workspace/__init__.py` | 公开导出 + `register_routes(app, ws=None)` 集成点（转发到 `chemex_local.api.routes`） |

**门禁（真实输出）**

```
& $PY -m pytest apps/local/tests/w1_core -q
36 passed in 0.73s        # EXIT=0（仅切片 1 的 test_workspace.py）
```

覆盖：正常写入与链式 seq、投影==重放、撕裂末行（半截 JSON / 无换行）恢复且文件被截断、中间行篡改抛
`JournalCorrupt`、`os.replace` 失败后日志保留+下次重建、路径逃逸拒绝（15 个非法段）、
8 线程并发写得到 seq 2..9 无重复、6 线程同 `dedupe_key` 竞争恰好 1 次成功、订阅者只收到已提交事件、
`reaction_id` 与黄金 fixture 编解码一致。

## 切片 2 · V1 导入 ✅

**模块**

| 文件 | 作用 |
|---|---|
| `workspace/migrate_v1.py` | V1 `ReviewPackage` → V2 `Paper`/`Reaction`。measure 原样拷贝（`raw`/`operator`/`value`/`range`/`unit`，`n.r.` 不变成 0）；V1 无结构关联 → 参与者槽位 `unresolved`；V1 模板无 molblock → `templates: []`、`template_ref: null`；`source_crops: []`；anchor 无分页 → `{kind:"seed_row", sheet, row, cell}`（V1 没给 `cell` 就写 `null`，不臆造 B 列）；`section` 是出处定位符，不冒充 `scheme_label` |
| `workspace/import_v1.py` | 用 `contracts/review-package.schema.json` + `jsonschema` 校验原始包；文件字节 sha256 归档 `baseline/<sha>.review-package.json`；`import_id=sha256(project\|paper\|run\|package_sha256)[:32]`；一次 `ingest` 事务（dedupe key `ingest:<import_id>`）；`inbox/<import_id>.json` 记录 |

**门禁 A（真实输出）**

```
& $PY -m pytest apps/local/tests/w1_core -q
54 passed in 1.51s        # EXIT=0（切片 1+2）
```

| 门禁项 | 实测 |
|---|---|
| p05 导入条数 | **6**（`exp_10`…`exp_15`），`reaction_id` 与黄金 fixture **逐字节相同** |
| `legacy` 元组 | 与 fixture 完全相同（含 `baseline_sha256=310f4436…d3e2`，即包字节 sha256） |
| seed_row 锚点 | `Sheet1` 行 **13,14,15,16,17,18** ↔ `entry_label` 10…15；`quote` 与 fixture 一致（含 C13/D13 的 SMILES 原文） |
| 产率保真 | 六条 `outcomes[*].yield` 与 fixture 完全相等；`n.r.` → `operator:"not_reported"`、`value:null`（未变成 0） |
| 二次投递 | `created:false`、`new_reaction_count:0`、`seq` 不变、`review_log.jsonl` 仍为 **1** 行（第三/四次投递同样 0 新增） |
| 归档 | `baseline/310f4436….review-package.json` 与源文件**字节相同** |
| V2 schema | 导入产物逐条通过 `contracts/v2/schemas/model.reaction.schema.json` 与 `model.paper.schema.json` |
| 非法包 | `schemaVersion` 篡改 → `ImportValidationError`，且**未创建** journal |

**与 W0-A 黄金 fixture 的已知差异（有意为之，非缺陷）**

1. `evidence.anchor.cell`：V1 anchor 只有 `sheet`/`row`/`entry`，没有单元格；fixture 里的 `B13` 是 W0-A 按「B 列=entry」的约定补的。导入器不臆造单元格，写 `null` 并保留 `entry_label`。
2. `checks`：fixture 预填了 `provenance:"matched"` / `outcomes:"not_reported"`；导入器把四项都留 `unchecked`——核对是审核员的动作（`verify` 要求四项齐备），机器导入不得代签。
3. `auto_flags`：fixture 用 W0-A 自写的 5 条 flag；导入器**逐字搬运 V1 flags**（`flagId`/`code`/`severity`/`message`/`target.field`），`rule_version="v1-migration/1.0.0"`，包级 flag 出现在每条 reaction 上。
4. `paper.title`：V1 包无标题字段，默认 `"Paper <paper_id>"`，可由 `import_v1_package(..., title=...)` 覆盖；不从 `meta.notes` 编造标题。

## 切片 3 · 审核命令 ✅

**模块**

| 文件 | 作用 |
|---|---|
| `review/errors.py` | `ReviewError` + 十个冻结错误码 → HTTP 状态（`claim_held`=423、`version_conflict`=409、`not_found`=404、`invalid_payload`=400…），`to_body()` 产出五字段错误体 |
| `review/claims.py` | `ClaimStore`：一篇文献一个 lease，TTL **120s**，**服务器时钟**裁决（可注入 clock 便于测试），同主体刷新复用同一 `claim_id`，他人持有 → `claim_held`，过期 → `claim_expired`，无 claim → `claim_required` |
| `review/operations.py` | 冻结的 `Operation` 语义（纯函数）：`verify` 要求四项 checks 齐备且各有证据或明确理由；`edit` 中结构/条件/结果（含 participants）**重置关联 check**并把 `verified` 打回 `pending`；`pose` **不改 status/checks**；`flag`/`reject` 记 decision；`adopt_proposal`；`set_template` 只接受本反应已核对裁图；`apply_undo()` 恢复旧 status+checks 与上一条 decision |
| `review/commands.py` | `apply_review_command()`：在**同一个 writer 事务**里依次做 claim 校验 → `client_op_id` 幂等（同载荷回原 ACK、异载荷 409）→ `expected_version` CAS（409 带 `current_version`）→ 落事件 → 更新投影 → 分配文献级 `seq` |

**门禁 B（真实输出）**

```
& $PY -m pytest apps/local/tests/w1_core -q
82 passed in 3.05s        # EXIT=0（切片 1+2+3）
```

| 门禁项 | 实测 |
|---|---|
| 并发两方提交 | 2 线程同 `expected_version=1`、不同 `client_op_id`：**恰好 1 个成功**，另一个 `version_conflict` 且 `current_version=2`；journal 只有 ingest+1 条 review |
| 并发抢 claim | 3 线程抢同一篇：**恰好 1 个**成功，另 2 个 `claim_held` |
| 过期可接手 | clock +120s 后 `peek()` 为空，另一主体 `acquire()` 成功且拿到新 `claim_id` |
| 版本冲突不改状态 | 冲突前后 `reaction` 深比较相等，journal 行数不变 |
| `client_op_id` 幂等 | 同载荷重放回**原 event_id 与原 seq**、不新增行；异载荷同 id → 409；**重开工作区重放后仍幂等** |
| undo 生效 | verify→flag 后 undo flag：status 回 `verified`、checks 恢复、version+1；undo 非最新决策 → 409；undo 他人决策 → `invalid_payload`；undo 不存在事件 → 404 |
| pose 不改 status | `verified` 状态下 rotate_quarters=1：version+1、status 仍 `verified`、structures check 仍 `matched` |
| 实质修改重置 checks | verified 后改条件：status→`pending`、conditions check→`unchecked`、其他 check 保留 |
| 事件合规 | 事件通过 `contracts/v2/schemas/model.review-event.schema.json` 校验；重放投影与在线投影**完全一致** |


