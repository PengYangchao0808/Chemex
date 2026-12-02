# W3-C · 发布与补丁回流（Publication-Bridge）—— 状态报告

**任务**：`task-12`。**执行**：Publication-Bridge-Agent（`w3-publish`）。
**写作用域**：`apps/local/chemex_local/publication/**`、`apps/local/tests/w3_roundtrip/**`、
`scripts/chemex-release/**`、`docs/chemex-v2/publish.md`（全部在此范围内，未越界；
`api/**` 与 `__main__.py` 未改，集成请求见 §7）。
**结论**：整链 `publish → 两人审核 → 导出补丁 → 本地回流 → RPH/ML 导出` 真实跑通，
门禁 `30 passed` / `211 passed`（基线 181 + 30 新增）/ V1 `143 passed` 全绿。

> **公网侧用的是 stub，不是 W3-A 的真实实现。** 本切片开工时 `apps/cloud/src/**` 尚不存在。
> `chemex_local.publication.cloud_stub.StubCloud` 复刻了 W3-A `apps/cloud/src/publications.ts#commitPublication`
> 与 `state/engine.ts` 的**可观察校验**：`paper_snapshot_sha256 = sha256(JCS(paper))` 复算、
> `media_ids` 与 `referencedMedia()` 双向相等、未上传资产拒绝 commit、未 commit 不进列表、
> claim + CAS + `client_op_id` 幂等。W3-A 完成后我按其对外约定对齐（Lead 2026-12-02 消息 +
> 直接阅读 `publications.ts`），因此门禁通过意味着本地清单能过真实 DO 的同名校验；
> 但仍**没有**对真实 Worker / Durable Object / R2 做过端到端调用（无凭据，见 §8）。

## 1. 文件清单

| 文件 | 类型 | 作用 |
|---|---|---|
| `apps/local/chemex_local/publication/__init__.py` | 新增 | 公开面：`publish` / `preview_patch` / `apply_patch` / `export_reviewed` / `StubCloud` |
| `.../publication/errors.py` | 新增 | `PublicationError`（冻结 code → HTTP status、`to_body()` 五字段错误体 + `conflicts`） |
| `.../publication/snapshot.py` | 新增 | writer lock 下一致性快照、`paper_digest`（JCS）、裁图/源文件/上下文页媒体收集 |
| `.../publication/manifest.py` | 新增 | 不可变发布清单（`api.publish-commit` schema 校验）、`publications/<id>/` 本地记录与快照字节 |
| `.../publication/publish.py` | 新增 | 快照 → 资产逐字节上传 → 全部成功后才 commit；失败即整体失败 |
| `.../publication/patch.py` | 新增 | `plan_patch` 纯函数 + `preview_patch`（预演）+ `apply_patch`（事务内校验并单条落盘） |
| `.../publication/cloud_stub.py` | 新增 | DO 等价 stub：资产内容寻址、commit 校验、claim/CAS/幂等审核、`export_patch` |
| `.../publication/export.py` | 新增 | `rph`/`ml-dataset` 走 W1-C 桥 + V1 exporter；逐个回读校验摘要；桥清单含事件追溯 |
| `.../publication/export_bridge.mjs` | 新增 | Node 桥：`projectToLegacyPackage` → `createExporter`，只输出一个 JSON |
| `.../publication/sdf.py` | 新增 | `verified-sdf`：仅 verified 反应的已报结构（RDKit），带事件/版本属性 |
| `apps/local/tests/w3_roundtrip/conftest.py` | 新增 | 短路径 workspace、StubCloud、p05 导入、合成媒体夹具 |
| `apps/local/tests/w3_roundtrip/fixtures.py` | 新增 | 手工合法 PDF / Pillow PNG / 合成主文 SI 工程（真实摘要）、评审辅助 |
| `apps/local/tests/w3_roundtrip/test_publish.py` | 新增 | 8 条：dry-run、资产/commit、上传失败、commit 失败、幂等、未知项目/文献、源字节 |
| `apps/local/tests/w3_roundtrip/test_patch.py` | 新增 | 11 条：预演零写入、单条纸级日志 + 广播、重放零新增、异内容/版本/基线冲突、冻结冲突夹具、双事件链、伪造摘要 |
| `apps/local/tests/w3_roundtrip/test_export.py` | 新增 | 6 条：V1 exporter 产物、摘要回读、事件追溯、nothing_verified、SDF 结构/provenance、导出目录约束 |
| `apps/local/tests/w3_roundtrip/test_cli.py` | 新增 | 4 条：CLI dry-run/stub publish、apply-patch 预演+提交+重放、导出、冲突退出码 |
| `apps/local/tests/w3_roundtrip/test_roundtrip.py` | 新增 | 1 条整链门禁测试（每步产物断言） |
| `scripts/chemex-release/publish.py` | 新增 | 发布 CLI：`publish` / `apply-patch` / `export`，读 config、dry-run、stub/HTTP、JSON 输出 |
| `scripts/chemex-release/config.example.json` | 新增 | CLI 配置样例 |
| `docs/chemex-v2/publish.md` | 新增 | 运维链路文档（命令、产物位置、失败恢复、口径） |
| `docs/chemex-v2/status/W3-C.md` | 新增 | 本文件 |

## 2. 门禁（真实输出）

```powershell
$PY='C:\Users\彭扬超\.dsh\dsh-runtimes\dsh-primary-runtime\dependencies\python\python.exe'

& $PY -m pytest apps/local/tests/w3_roundtrip -q
30 passed in 8.07s                     # 本任务新增，EXIT=0

& $PY -m pytest apps/local/tests -q
211 passed, 2 warnings in 15.95s       # 基线 181 + 本任务 30 = 211，无退化，EXIT=0

& $PY -m pytest tests/chemistry tests/skill tests/regression -q
143 passed in 4.14s                    # V1 基线 143，无退化，EXIT=0
```

另复核了 V1 JS 基线（本任务未触碰 JS，仅确认）：`node --test tests/contracts tests/review` → **105 pass / 0 fail**；
`node --test "tests/ui/*.test.mjs"` → **38 pass / 0 fail**。V1 合计仍为 105+38+143=286。

（PowerShell 会把 pytest 的 stderr 警告渲染成 `NativeCommandError`；上表用 `2>$null` 取到的
`$LASTEXITCODE=0` 为准。）

## 3. 整链每步产物（`test_roundtrip.py` 逐步断言）

| 步骤 | 真实产物 | 断言 |
|---|---|---|
| 1. import p05 | 6 条 reaction、`review_log.jsonl` 1 行 | W1-A 真实迁移 |
| 2. publish | `publications/pub_<16hex>/publication.json`（`status:"committed"`）+ `snapshots/p05.{paper,reactions}.json`；云端列表仅 1 条 | `paper_snapshot_sha256 = sha256(JCS(paper))`，与 publish 返回值一致 |
| 3. 两人审核 | 两个不同 `actor_id`、两条不同 `reaction_id` 的 ReviewEvent（stub 内 `seq` 1、2） | 领单/释放、CAS、幂等 |
| 4. 导出补丁 | `Patch`（2 events，`paper_snapshot_sha256` == 发布值，`events[*].before/after` 各自自洽） | 落盘 `p05.patch.json` |
| 5. 预演 | `preview=[] conflicts`、`would_commit=2` | journal 行数不变 |
| 6. 本地回流 | `review_log.jsonl` **+1 行**，`body.kind="apply_patch"`（单条纸级） | `committed_count=2`、WS 收到 `LiveEvent(kind="patch_applied")`、`seq` 等于新行 seq |
| 7. 重放同一补丁 | 无新行、无广播 | `committed_count=0`、`duplicate_count=2`、`seq`/各 reaction version 不变 |
| 8. RPH/ML 导出 | `<ws>/exports/publication/<pub>/p05/B02-p05-r1/{rph,ml-dataset,verified-sdf}/` + `export-manifest.json` | rph rows=2、ml rows=4；逐文件 sha256 == 磁盘字节；trace 含 patch_id/event_id/next_version；verified-sdf 0 条（p05 无结构，数据事实） |
| 9. 合成主文 SI | `verified-sdf` 有真实结构记录（props：`reaction_id`/`reaction_version`/`event_id`/`next_version`） | 2 条以上记录，含已应用事件 ID |

媒体链（`test_publish.py`）：合成主文 SI 的 PDF 由手工构造的合法 PDF（`pypdfium2` 可渲染）、
裁图由 Pillow 生成 PNG，**摘要写回 fixtures**，所以上传/复算是真实的：
`crop` + `source:main` + `source:si` 进 `media_ids`，上下文页 `page__src_main__3` 按
`page_png(dpi=150)` 渲染后上传但**不进 `media_ids`**（v2 媒体模型无页槽位），映射记在
`publication.json#page_media`。

## 4. 去重与冲突的具体判定

**顺序**（`patch.plan_patch`，在 `append_guarded` 的 writer 事务内，与追加同一把锁）：

1. `model.patch.schema.json` 结构校验；`project_id`/`paper_id` 必须等于导入路由；
   `event_id` 在补丁内唯一。→ 失败码 `invalid_payload`。
2. **基线**：`patch.paper_snapshot_sha256` 必须等于本地发布记录（`publications/<id>/publication.json`）
   的 `papers[*].paper_snapshot_sha256`；并用落盘快照字节复算 `sha256(JCS(paper))` 交叉验证记录未被篡改。
   不一致 → 每条事件记 `paper_snapshot_mismatch`（码 `baseline_mismatch`）。发布记录不存在/未 commit
   → 同样整份拒绝（`publication_unknown` 展开为每条事件的冲突）。
3. 逐事件（按补丁内顺序）：
   - 归属：事件 `project_id`/`paper_id` 必须等于本纸 → `foreign_event`。
   - **去重**：`event_id` 已在本地 → 规范 JSON 相同计 **duplicate**，不同 → **conflict**
     （`event_content_conflict`；同一 `event_id` 在补丁内重复 → `duplicate_event_id`）。
   - 版本 CAS：`base_version == 当前（虚拟）版本`，否则 `version_conflict`（带 `local_version`）。
   - 链：`before` 必须逐字节等于当前反应内容（含 `version`）；`after.version == next_version`、
     `next_version == base_version + 1`、`after.reaction_id/project_id/paper_id` 一致，否则
     `before_mismatch`/`after_mismatch`。补丁内同一反应的多条事件用**虚拟状态**推进（`[1,2]→[2,3]` 已测）。
   - 依赖：`operation.kind=="undo"` 的 `target_event_id` 必须在本地已应用或在本补丁更早处 → `dependency_missing`。
   - 归属反应未知 → `unknown_reaction`。
4. **任一冲突 → 整个导入零新增提交**：`PatchConflict` 从 builder 抛出，`append_guarded` 不落盘、不广播、
   不更新投影；错误体 `conflicts[]` 含 `{event_id, reaction_id, code, local_version, base_version, next_version}`，
   顶层 `local_versions` 给出每条反应的本地版本。
5. 全为 duplicate → `TransactionNoop`：`committed_event_ids=[]`、`duplicate_event_ids=全部`、`seq` 不变，
   **不新增 journal 行、不广播**（`test_replaying_the_same_patch_adds_nothing` 断言）。
6. 有可应用事件 → 追加**一条**纸级 `{"kind":"apply_patch","patch_id",events:[...]}`；投影按事件顺序重放，
   `LiveEvent(kind="patch_applied")` 由 store 的 `_live_event` 广播（seq=新行 seq、event_ids=本批事件）。

冻结夹具 `contracts/v2/fixtures/patch-conflict.json`（W0-A）实测被整份拒绝：
2 条事件全进冲突清单，本地 reaction version 与 journal 行数**完全不变**。

## 5. 导出追溯

`export-manifest.json` 的 `trace` 包含：`publication_id`、`paper_seq`、`patches[]`（patch_id/seq/event_ids）、
`reactions[]`（reaction_id、version、最新 `event_id`、`next_version`、该反应全部 `event_ids`）；
每个文件条目再带一份 `reaction_versions[]`。因此任一导出行都能回到「哪次人审、哪一版」。
`rph`/`ml-dataset` 的文件名与 `manifest.json` 由 **V1 exporter** 生成（`contract: review-package/0.1.0`、
`runId`/`revision`/`paperId` 齐全），本模块只负责把 V2 快照喂给 W1-C 的 `projectToLegacyPackage`。

## 6. 与 W3-A 云端的对齐（按 Lead 2026-12-02 的约定）

1. `paper_snapshot_sha256 = sha256Hex(canonicalJson(paper))`（JCS，Python 侧 `workspace/hashing.py`），
   **不是** `json.dumps` 文本哈希。`snapshot.paper_digest()` 是唯一实现；stub 在 commit 时复算。
2. `media_ids` = 所有 `Source.media_id` ∪ 所有 `SourceCrop.media_id`（`null` 跳过，如 p05 workbook），
   先按 `media/<sha256>` 上传成功才允许 commit；被引用但本地无字节 → `publish` 直接 `invalid_payload` 失败。
3. 任一资产失败 → 整体失败、不 commit；commit 失败 → 本地记录标 `pending`，`apply-patch` 拒绝以未提交发布为基线。
4. 不依赖云端 `proposals`（恒空）、`adopt_proposal`（404）、`sources pages`（404）：`apply-patch` 只对 `undo`
   做依赖检查；上下文页只落本地 `page_media`。
5. 注意：W0-A 冻结夹具 `patch-conflict.json` 的 `paper_snapshot_sha256` 用的是
   `p05.reactions.json` 的**文件字节摘要**（`99a0d086…82a9`），与 JCS(Paper) 不同口径。本实现选 W3-A 口径
   （能接真实 DO）；该分歧见 §7 第 3 条。

## 7. 集成请求（交 Lead，未越界修改）

1. **`POST P/papers/{paper_id}/patch/import`**：`api/content_routes.py` 现有实现是简化版（缺基线校验、
   缺补丁内链式版本、不写单条纸级日志语义之外的校验、无 `local_versions`）。建议改为调用
   `chemex_local.publication.patch.apply_patch(workspace, patch, project_id=..., paper_id=...)`，
   错误映射 `PublicationError.to_body()`（`patch_conflict`/`baseline_mismatch` → 409）。
2. **`__main__.py` 子命令**：`publish` / `apply-patch` / `export` 可薄封装
   `publication.publish` / `patch` / `export`（当前 CLI 已在 `scripts/chemex-release/publish.py` 提供等价能力）。
3. **摘要口径**：若 Lead 裁定沿用 W0-A 夹具的「ReactionFile 文件字节摘要」而不是 W3-A 的 `JCS(Paper)`，
   需要 W3-A 改 `apps/cloud/src/contracts.ts#digestJson` 的调用点与本文 §4；本地只需替换
   `snapshot.paper_digest` 一处 + stub 一行（当前以 W3-A 为准）。
4. **`GET P/exports/{format}` 的 `verified-sdf`**：`api/content_routes.py` 仍返回 501
   （`UNSUPPORTED_EXPORTS`）。可直接接 `publication.export_reviewed(..., formats=("verified-sdf",))`；
   `rph`/`ml-dataset` 若要换成 V1 exporter 产物，同理改走 `export_reviewed`（会写桥清单）。
5. **上下文页服务**：公网 `GET R/sources/{source_id}/pages/{page}` 恒 404，而本地发布已按内容寻址上传
   页字节（`page_media` 映射）。需要 W3-A 在快照/媒体模型里给页一个槽位，或提供
   `GET /media/<sha256>` 的直取接口，否则公网无法展示上下文页。
6. **本地 `GET R/patch`（`api/content_routes.py#export_patch`）与新基线口径不一致**：该路由用
   `sha256_hex(canonical_json(ReactionFile))` 且 `publication_id="local-unpublished"`，
   产出的 Patch 拿不到任何本地发布记录 → 本模块 `apply_patch` 会以 `baseline_mismatch` 整份拒绝。
   按 3.3，`GET R/patch` 本属公网导出；建议 Lead 删除/替换该本地导出路由，或让它调用
   `publication.patch` 里同一套 `paper_digest` + 发布记录（否则自环回流永远失败）。

## 8. 遗留风险 / 未达标（不谎报）

1. **未对真实 Cloudflare 端到端调用**：无账号/凭据/网络。`HttpPublicationClient` 按
   `POST /publications/{id}/assets/{sha256}` + `/commit` 实现但**未被门禁执行**；stub 只是等价状态机。
2. **`rph`/`ml-dataset` 依赖 Node 运行时**：`export_reviewed` 子进程调用 `node`（默认 DSH 运行时路径，
   可用 `CHEMEX_NODE` 覆盖）。无 Node 时 `export_failed`，不静默降级为自制 CSV。
3. **p05 的 `verified-sdf` 为 0 条**：公开基线参与者 `unresolved`、`source_crops: []`，不补结构；
   真实结构路径由合成主文 SI 夹具覆盖（2 条以上记录）。
4. **上下文页未进入 `media_ids`**：v2 媒体模型没有页槽位，云端 `referencedMedia()` 会拒绝多声明；
   页字节目前只在本地 `page_media` 里有映射（见 §7.5）。
5. **`adopt_proposal` 依赖未实现**：本地 `plan_patch` 只校验 `undo` 的 `target_event_id`；云端该路径 404，
   故当前无事件会触发，但将来云端支持提案时必须补这条依赖检查。
6. **`frozen fixture` 口径分歧**（§6.5 / §7.3）是本切片最大的跨端不确定性；需 Lead 一拍定音。
7. **本地发布记录与云端列表的弱一致**：commit 成功但响应丢失时，本地是 `pending`，需要重跑 `publish`
   才能翻成 `committed`（同一 publication_id 幂等），没有后台对账任务。
