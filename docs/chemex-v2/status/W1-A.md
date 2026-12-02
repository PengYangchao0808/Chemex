# W1-A · 本地服务（工作区日志、导入、审核命令、WS）—— 状态报告

**任务**：`task-3`。**执行**：w1-local。**写作用域**：
`apps/local/chemex_local/{workspace,api,watch,document,review}/**`、`apps/local/tests/w1_core/**`。

本文件按切片追加，每完成一个切片就记录真实命令输出。

## 模块清单（25 个源文件 / 1 896 行 + 7 个测试文件 / 1 896 行）

| 包 | 文件（行数） |
|---|---|
| `workspace/` | `__init__.py` 116、`paths.py` 116、`hashing.py` 128、`journal.py` 161、`projection.py` 151、`store.py` 462、`migrate_v1.py` 414、`import_v1.py` 142 |
| `review/` | `__init__.py` 23、`errors.py` 54、`claims.py` 167、`operations.py` 282、`commands.py` 178 |
| `api/` | `__init__.py` 22、`errors.py` 68、`paging.py` 60、`live.py` 83、`routes.py` 248、`review_routes.py` 122、`content_routes.py` 320 |
| `watch/` | `__init__.py` 19、`inbox.py` 130 |
| `document/` | `__init__.py` 17、`pdf.py` 105、`render.py` 86 |
| `tests/w1_core/` | `conftest.py` 62、`test_workspace.py` 353、`test_import.py` 228、`test_review.py` 451、`test_api.py` 420、`test_document.py` 258、`test_watch.py` 124 |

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

## 切片 4 · REST + WebSocket ✅

**模块**

| 文件 | 作用 |
|---|---|
| `api/errors.py` | 统一信封 `{ok:true,value}` / `{ok:false,error:{code,message,current_version,claim_expires_at,conflict_event_ids}}`；`ReviewError`、`RequestValidationError`、`HTTPException` 三种异常都转成同一形状（未配置工作区时 404 也走信封） |
| `api/paging.py` | 不透明 base64url 游标（`Page<T>`），非法游标 → `invalid_payload`，不静默回到第一页；`limit` 1..200 |
| `api/live.py` | `LiveHub`（每连接 asyncio 队列 + `call_soon_threadsafe` 跨线程投递）、`backlog()`（`after_seq` 追齐；缺口/游标超前 → 单条 `resync`） |
| `api/routes.py` | `register_routes(app, ws=None)` 集成点 + 目录类端点（projects/papers/reactions）；`session_actor()` 从 `app.state.actor` 取主体（本地单用户，公网由 Access JWT 注入同一槽位） |
| `api/review_routes.py` | claim 三动词、`POST X/review`、`GET R/live` WebSocket（先订阅后读 backlog，杜绝丢失窗口） |
| `api/content_routes.py` | `POST P/imports`（multipart）、media、source pages、`GET P/exports/{format}`（ZIP + SHA-256 manifest）、`GET R/patch` / `POST R/patch/import`、`POST /chem/render` |

**REST 端点实现对照表（TASKBOOK 3.3）**

| 方法与路径 | 状态 | 位置 / 说明 |
|---|---|---|
| `GET /session` | ✅ 已有 | W0-B `app.py`，本波**未重复注册** |
| `GET /projects`、`POST /projects` | ✅ | `api/routes.py`；返回 `Page<Project & {counts}>`；重复创建幂等返回原 project |
| `GET P/papers`、`GET R` | ✅ | 支持 `query`/`year`/`journal`/`corresponding_author`/`status` 过滤 + 游标分页 |
| `GET R/reactions`、`GET X` | ✅ | `status`/`abnormal_only`/`scope_label` 过滤；单条返回 `{reaction,proposals,seq}` |
| `POST P/imports` | ✅ | multipart `package`；**要求项目已存在**（否则 404），非法包 → 400 |
| `GET R/media/{media_id}` | ✅ | 从 `sources[].media_id` / `source_crops[].media_id` 解析到 `source/`、`crops/` 文件；未挂载 → 404 |
| `GET R/sources/{source_id}/pages/{page}` | ✅ | pypdfium2 渲染上下文页 PNG；无 PDF/页码越界 → 404 |
| `POST R/claim`、`PATCH R/claim/{id}`、`DELETE R/claim/{id}` | ✅ | 别人持有 → **423**；释放 → 204 |
| `POST X/review` | ✅ | 幂等 + CAS + claim 全在一个 writer 事务里 |
| `GET R/live?after_seq=n` | ✅ WS | 先订阅再回放；`after_seq` 超前或日志不连续 → 单条 `resync` |
| `POST /chem/render` | ✅ 基础 | 复用 `skills/chemdata/scripts/render.py`；`alignment != null` → **501 unsupported**（模板对齐属 W2-A） |
| `GET P/exports/{format}` | ⚠️ 部分 | `review-package`/`experiments`/`ml-dataset`/`rph` → ZIP（已审投影 + `manifest.json` 逐文件 SHA-256）；`xlsx`/`verified-sdf` → **501**（V1 导出器 / RDKit 属 W3-C / W2-A） |
| `GET R/patch`、`POST R/patch/import` | ✅ | 导出为 `publication_id:"local-unpublished"` 的本地补丁；导入逐事件校验版本/归属/前后内容，冲突整份不落盘并回 `conflict_event_ids` |
| `POST /chem/ocsr`、`/chem/parse`、`/clipboard/*` | ❌ 未实现 | 属 W2-D / W2-C，本波不注册路由（请求返回 404 信封，不假装成功） |
| `POST /publications/*` | ❌ 未实现 | 属 W3-A |

**门禁 C（真实输出）**

```
& $PY -m pytest apps/local/tests/w1_core -q
133 passed in 5.43s       # EXIT=0（切片 1..5 全量）
```

| 门禁项 | 实测 |
|---|---|
| 全链 | `test_full_chain_session_import_list_claim_review_undo_export` 一条测试走完 session→建项目→import→list→claim→verify→undo→export，导出 ZIP 里 `seq=4` 且只含已验证的那条 |
| WS 追齐 | `after_seq=1` 重连收到 seq 2、3 两条 `review_committed`；`after_seq=99` → `resync`；未知文献 → 错误信封后 1008 关闭 |
| 错误信封 | 404 路由、非法游标、未知 query、非法包、无 claim、版本冲突、claim 被占 **全部**为五字段错误体 |
| 实时推送 | `LiveHub` 单测：提交后队列收到 `ingested`，订阅者数 0→1→0 |
| 未配置工作区 | `create_app(None)`：session 仍 200，其余端点 404 信封，`features.workspace_reason` 写明原因 |

## 切片 5 · watch + document ✅

**模块**

| 文件 | 作用 |
|---|---|
| `watch/inbox.py` | `InboxWatcher`（`.tmp/.part/.partial/.crdownload/.swp/~/隐藏文件/空文件` 全部忽略；按 mtime 去抖；`os.replace` **原子认领**到 `inbox/imported/` 后再导入，两个 watcher 不可能导入同一文件；坏包进 `inbox/failed/` 且不中断循环）+ `awatch()` 异步生成器（`watchfiles` 优先，轮询兜底） |
| `document/pdf.py` | pypdfium2 渲染：上下文页 PNG 与裁图；`bbox=[x0,y0,x1,y1]`、**左上原点**、**已应用 `/Rotate`**、归一化 `[0,1]`、四角严格有面积；像素框由**渲染后的位图尺寸**推导，坐标系天生一致 |
| `document/render.py` | 复用 V1 `render.py` 产出 theme-neutral SVG；SMILES 缺失时用 RDKit 从 V3000 molblock 反推；对齐请求诚实 501 |

| 门禁项 | 实测 |
|---|---|
| 裁图四角 | 四象限彩页 PDF：`[0,0,.5,.5]`=红、`[.5,0,1,.5]`=绿、`[0,.5,.5,1]`=蓝、`[.5,.5,1,1]`=白 —— **左上原点**得到证明（若按左下原点，左上角会取到蓝色） |
| 旋转 | `/Rotate 90` 的 600×300 页渲染为 **300×600**，裁图 `px_box=[0,0,150,300]` |
| bbox 拒绝 | 零宽/零高/反序/越界/长度非 4/字符串/非数字 共 9 个用例全部 `invalid_payload` |
| 页码越界/无 PDF | `not_found` |
| inbox | 完成文件恰好导入 1 次并移入 `imported/`；`.tmp` 等 6 类文件不导入；新文件在去抖窗口内不导入；坏包进 `failed/` 后好包照常导入；两 watcher 竞争只导入 1 次；`awatch()` 异步首轮即产出 |
| render 路由 | `CCO` → 320×240 SVG（`width="320px"`）；`alignment` 非空 → 501；无结构/坏 SMILES → 400 |
| source/media 路由 | 真实挂载 PDF 后：`sources/{id}/pages/1` → `image/png`，`media/{id}` → `application/pdf` 且字节与源文件一致，页码 9 → 404 |

## 门禁总表

| 门禁 | 命令 | 真实结果 |
|---|---|---|
| W1-A 本地核心 | `& $PY -m pytest apps/local/tests/w1_core -q` | **133 passed, 0 failed, 0 skipped**（EXIT=0，5.43s） |
| V1 Python（基线 143） | `& $PY -m pytest tests/chemistry tests/skill tests/regression -q` | **143 passed, 0 failed**（EXIT=0，3.74s）—— V1 未退化 |

> 复跑记录：中间有一次跑出 `141 passed, 2 failed`，两条都在 `tests/regression/test_reports.py`
> （`test_run_matrix_is_internally_consistent` / `test_committed_reports_match_a_fresh_generation`）。
> 原因是当时 `benchmark/runs/smoke-fixture-w1c/`（W1-C 跑 benchmark 门禁留下的 run 目录）比已提交的
> `benchmark/reports/capability-report.json` 新，导致「已提交报告已过期」；该 run 目录被清理后
> V1 门禁即为 **143 绿**。`test_reports.py` 不 import `chemex_local`/`apps/local`，与 W1-A 代码无因果关系。

## 未达标项（不谎报）

1. **导出格式只有 4 个 JSON 类**：`xlsx` / `verified-sdf` 返回 501。V1 兼容投影（`review-package` 的原始 schema 形状）属 W1-C `projectToLegacyPackage`；本波导出的是 **V2 已审投影 + SHA-256 manifest**，不是 V1 包的仿制品。
2. **`POST /chem/ocsr`、`/chem/parse`、`/clipboard/*` 未注册**（W2-C/W2-D 职责）。
3. **`POST /chem/render` 不支持模板对齐**：`alignment != null` → 501，对齐/原子映射属 W2-A。

## 集成请求（Lead 需要动的文件）

> 以下文件属 W0-B/Lead，我没有改。`workspace.register_routes(app)` 已就绪，**app.py 现有装配逻辑无需改动**即可挂上全部路由。

1. **`apps/local/pyproject.toml`（必需）**：`import_v1.py` 用 `jsonschema` 校验 V1 包，但依赖里没声明。请加 `"jsonschema>=4"` 到 `[project].dependencies`（本机已装 4.26.0；`pip install -e` 后必须显式可解析）。`python-multipart` 已声明，multipart 导入才能用。

2. **`apps/local/chemex_local/__main__.py` — `_cmd_import`（替换 2 行占位）**：
```python
def _cmd_import(args: argparse.Namespace) -> int:
    import json
    from .workspace import open_workspace
    from .workspace.import_v1 import import_v1_package
    try:
        workspace = open_workspace(args.workspace)
        result = import_v1_package(workspace, args.package, args.project)
    except Exception as error:  # ImportValidationError / PathEscapeError / OSError
        return _emit_error("import", getattr(error, "code", "import_failed"), str(error))
    print(json.dumps({"ok": True, "value": result}, ensure_ascii=False), flush=True)
    return 0
```

3. **`__main__.py` — `_cmd_export`（替换占位；建议同时给 `export` 子命令加 `--out`，默认 `<project>-<format>.zip`）**：
```python
def _cmd_export(args: argparse.Namespace) -> int:
    import json
    from .api.content_routes import export_archive
    from .workspace import open_workspace
    try:
        workspace = open_workspace(args.workspace)
        archive = export_archive(workspace, args.project, args.format,
                                 verified_only=args.verified_only)
    except Exception as error:
        return _emit_error("export", getattr(error, "code", "export_failed"), str(error))
    out = getattr(args, "out", None) or Path(f"{args.project}-{args.format}.zip")
    out.write_bytes(archive)
    print(json.dumps({"ok": True, "value": {"path": str(out), "bytes": len(archive)}}, ensure_ascii=False))
    return 0
```

4. **`__main__.py` — 可选 `serve --watch`**：加 `serve.add_argument("--watch", action="store_true")`，在 `uvicorn.run` 前用后台线程跑 `asyncio.run(_watch_loop(workspace))`，其中 `_watch_loop` 对每个 paper 起 `chemex_local.watch.awatch(workspace, ref, lambda p: import_v1_package(workspace, p, project_id))`。若本波不做，`awatch()` 仍可被 W1-C 的 DSH 桥直接复用。

5. **`app.py` 的 `app.state.actor`（建议，非阻塞）**：`api.session_actor()` 优先读 `app.state.actor`，回退 `LOCAL_ACTOR`。若要演示「两个主体抢单」，只需在 `create_app` 里把 `LOCAL_ACTOR` 写进 `app.state.actor`，测试即可注入第二个主体（本波测试就是这么做的）。

6. **`create_app(workspace=None)` 的行为**：不注册任何 `/api/v2` 业务路由（只保留 session/health），并在 `app.state.features["workspace_reason"]` 写明原因；`serve` 必须给 `--workspace`（CLI 现状已有默认 `./workspace`）。

## 遗留风险

1. **Windows 260 字符路径**：`baseline/<sha256>.review-package.json` 文件名本身 84 字符。本波已把临时文件压到 `.t<12 hex>`，但深层工作区 + 长文件名仍可能超限（测试 fixture 因此用短临时目录）。建议在 `docs/chemex-v2/local.md` 记录，或要求工作区根路径不超过约 120 字符。
2. **claim 只在内存**：进程重启后 claim 丢失，依赖 120s TTL 语义；多 worker 部署不成立（单进程 writer 是设计前提）。
3. **`GET R/patch` 的 `publication_id`** 固定 `"local-unpublished"`，因为本地没有发布记录；真实补丁往返属 W3-C。
4. **`adopt_proposal`** 已实现语义（candidate 内容 + 保留 reaction_id/legacy、checks 重置、version+1），但 `ReactionFile.proposals` 不会因采纳而删除（事件里没有「删除 proposal」字段，删除不可重放）；p05 无 proposal，W2/W3 若要支持重复抽取更新需在契约层补字段。
5. **`evidence.anchor.cell` 为 `null`**（V1 无该字段）——若 W1-B 的 UI 依赖 `B13` 这类单元格字符串，需要自行从 `entry_label` 拼或改契约。
6. **`resolve_reaction_id` 容忍一次或两次百分号解码**：canonical `reaction_id` 含 `%2D`，URL 路径会被解码 0~2 次；路由先精确匹配、再按五段重新编码（单射，不会撞到别的反应），因此 TestClient 与真实 uvicorn 行为一致。
