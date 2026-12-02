# 公网发布与补丁回流（W3-C）

本文是 ChemEx v0.2.0 **发布链路**的运维与实现说明：`publish → 公网审核 → 导出补丁 →
本地回流 → RPH/ML 导出`。代码在 `apps/local/chemex_local/publication/**`，CLI 在
`scripts/chemex-release/publish.py`，门禁在 `apps/local/tests/w3_roundtrip/**`。

> **公网侧当前是 stub。** `apps/cloud/src/**`（W3-A 的 Worker + SQLite DO + R2）在本切片
> 落地时还没有代码，因此整链用 `chemex_local.publication.cloud_stub.StubCloud` 验证。
> 它模拟的是**可观察状态机**（未 commit 不可见、资产按 SHA-256 内容寻址、claim + CAS +
> `client_op_id` 幂等、patch 绑定发布快照摘要），不是 Cloudflare 部署。真实 Worker 上线后，
> 发布端只需实现 `PublicationClient` 的 `put_asset` / `commit` 两个方法（见 §6）。

## 1. 端到端链路

```
本机 workspace                       公网（Worker + DO + R2）
──────────────                       ─────────────────────
publish  ── assets(media/<sha256>) ─▶  存储媒体字节
         ── commit(PublishCommit)  ─▶  快照校齐后开放阅读
                                      │
                                    两人审核（claim + CAS + 幂等）
                                      │
         ◀── GET R/patch (Patch) ─────┘
apply-patch（预演 + 单条纸级日志）
         │
export（rph / ml-dataset / verified-sdf）
```

关键约束（TASKBOOK §3.3-4）：

1. 发布固定基线：`Patch.paper_snapshot_sha256` 必须等于**发布那一刻**的本地快照摘要。
2. 补丁严格回放：首个事件 `base_version == 发布快照版本`，后续事件 `base_version == 前一事件 next_version`。
3. 任何冲突 → **整份本次导入零新增提交**，返回冲突事件清单与每条反应本地版本。

## 2. 命令

```powershell
$PY='C:\Users\彭扬超\.dsh\dsh-runtimes\dsh-primary-runtime\dependencies\python\python.exe'
$CLI='scripts\chemex-release\publish.py'

# 2.1 预演：只生成清单，不上传、不提交、不落本地发布记录
& $PY $CLI publish --workspace W:\chemex-workspace --project proj_public_demo --dry-run

# 2.2 真实形态：对进程内 DO 等价 stub 上传资产并 commit（离线可用）
& $PY $CLI publish --workspace W:\chemex-workspace --project proj_public_demo --stub

# 2.3 真实 Worker（需要部署凭据；本仓库门禁未覆盖）
& $PY $CLI publish --workspace W:\chemex-workspace --project proj_public_demo `
    --endpoint https://chemex.example.workers.dev --token $env:CHEMEX_TOKEN

# 2.4 导出补丁（公网 `GET R/patch` 的产物先落盘）
#     在 W3-A 的 DO 实现提供 GET R/patch 之前，用 stub 的 export_patch 产出等价 Patch。

# 2.5 本地回流：先预演后提交
& $PY $CLI apply-patch --workspace W:\chemex-workspace --patch patch.json --dry-run
& $PY $CLI apply-patch --workspace W:\chemex-workspace --patch patch.json

# 2.6 导出（默认 verified-only）
& $PY $CLI export --workspace W:\chemex-workspace --project proj_public_demo --paper p05 `
    --publication-id pub_xxxxxxxxxxxxxxxx
```

`--config scripts\chemex-release\config.example.json` 可替代重复参数：
`{"workspace": "...", "project_id": "...", "publication_id": null, "endpoint": null, "token": null}`。
所有子命令输出**单个 UTF-8 JSON 对象**（`{"ok":true,...}` / `{"ok":false,"error":{...}}`），
退出码 `0` 成功、`1` 失败。失败体里的 `error.conflict_event_ids` 直接可用于前端高亮。

## 3. 产物位置

| 步骤 | 产物 | 位置 |
|---|---|---|
| publish | 不可变发布记录（含 commit 清单、媒体摘要表、警告） | `<ws>/publications/<publication_id>/publication.json` |
| publish | 发布时的快照字节（摘要可事后复算） | `<ws>/publications/<publication_id>/snapshots/<paper>.reactions.json`、`<paper>.paper.json` |
| publish | 内容寻址媒体（公网侧键） | 远端 `media/<sha256>`（本地源仍是 `<ws>/projects/<p>/papers/<paper>/{source,crops}/<sha256>.*`） |
| 公网审核 | 审核事件 + Patch | 远端 DO；本地落盘为 `patch.json` |
| apply-patch | 唯一一条纸级 `apply_patch` 日志 | `<ws>/projects/<p>/papers/<paper>/review_log.jsonl` |
| apply-patch | 投影 + WS 广播 | `<ws>/.../paper.json`、`reactions.json`；`LiveEvent(kind="patch_applied")` |
| export | rph / ml-dataset（V1 exporter 产物 + 各自 manifest） | `<ws>/exports/publication/<pub>/<paper>/<run>/rph|ml-dataset/` |
| export | verified-sdf | `<ws>/exports/publication/<pub>/<paper>/<run>/verified-sdf/` |
| export | 桥清单（逐文件 SHA-256 + 事件追溯） | `<ws>/exports/publication/<pub>/<paper>/<run>/export-manifest.json` |

## 4. 摘要与媒体口径（与 W3-A 的云端状态机一致）

- `paper_snapshot_sha256 = sha256Hex(canonicalJson(paper))`——**RFC 8785 JCS 规范化哈希**，
  不是原始 JSON 文本的哈希。Python 侧用 `apps/local/chemex_local/workspace/hashing.py`
  的 `canonical_json` + `sha256_hex`（`publication/snapshot.py#paper_digest`）。
  W3-A 的 `POST /publications/{id}/commit` 会复算该值，不一致直接拒绝（`api.publish-commit` 的
  `papers[*].paper_snapshot_sha256`）。
- `media_ids` = 快照里**全部**被引用的媒体：所有 `Source.media_id` 与 `SourceCrop.media_id`
  的并集（`media_id` 为 `null` 的源不进入该集合，例如 p05 的 workbook 源）。本地 `publish`
  先按 `media/<sha256>` 逐字节上传，再提交；漏一个即 commit 失败。被引用但本地没有字节的
  `media_id` 会在 `publish` 阶段**直接失败**（`invalid_payload`），不会产出注定被云端拒绝的清单。
- **上下文页**（`page__<source_id>__<page>`）：按内容寻址上传，但**不进 `media_ids`**——
  v2 媒体模型里没有"页"这一槽位，W3-A 的 `referencedMedia()` 只认 `Source`/`SourceCrop`，
  多声明会被判 `media_id ... is not referenced`。因此页字节落在 `media/<sha256>`，
  映射记在本地发布记录的 `page_media` 里；`GET R/sources/.../pages/...` 在公网侧当前恒 404
  （W3-A 已声明），需要时由 W3-A 增加页媒体槽位。
- 媒体键 = 裸 SHA-256（`media/<sha256>`）；`publish` 会校验云端回执摘要，不一致即
  `asset_upload_failed`。
- 导出清单里每个 `sha256` 都是**导出完成后从磁盘回读重算**的；不一致是硬失败
  （`checksum_mismatch`），不降级为警告。

> 与 W0-A 冻结样例的差异：`contracts/v2/fixtures/patch-conflict.json` 的
> `paper_snapshot_sha256` 是 `p05.reactions.json` 的**文件字节摘要**（`99a0d086…82a9`），
> 而 W3-A 的云端状态机与本文采用 `JCS(Paper)`。本地导入端只认"发布记录里的摘要"，
> 所以两种口径在语义上都成立；但**跨端必须统一**。当前实现以 W3-A（真实 DO）为准，
> 该分歧已写入 `docs/chemex-v2/status/W3-C.md` 的集成请求。

## 5. 失败与恢复

| 现象 | 行为 | 恢复 |
|---|---|---|
| 任一媒体上传失败 | `asset_upload_failed`（`publication_id`/`media_id`/`uploaded`/`total`），**不 commit**、不写本地发布记录 | 修复存储/网络后重跑 `publish`；已上传的未引用对象会被下次同摘要上传复用 |
| 上传成功但 commit 失败 | `commit_failed`；本地留下 `status:"pending"` 记录（含快照摘要），**apply-patch 拒绝**以未提交发布为基线的补丁 | 重跑 `publish`（同上 publication_id，检测到 pending 会重试上传并 commit） |
| 补丁基线不符 | `baseline_mismatch`，`error.conflicts[*].code="paper_snapshot_mismatch"` | 让公网从**当前**发布快照重新导出补丁；本地无需回滚（零新增） |
| 事件版本冲突 | `patch_conflict`，`conflicts[*].code="version_conflict"`、`local_version` 为本地版本 | 人工比较后由公网重放（撤回/重审），不得强推 |
| 同 `event_id` 异内容 | `patch_conflict` / `event_content_conflict` | 说明公网与本地分叉，需人工裁决 |
| 整份补丁都已应用 | `committed_count=0`、`duplicate_count=事件数`、`seq` 不变、**无** journal 行、**无** LiveEvent | 无需动作（幂等） |
| `undo` 目标缺失 | `patch_conflict` / `dependency_missing` | 先导入被撤回事件所在的更早补丁 |
| 导出摘要不一致 | `checksum_mismatch`（HTTP 500），不产出可交付清单 | 重跑 `export`；若复现则为磁盘损坏 |
| 无 `verified` 反应 | `nothing_verified` | 先完成人审（机器签核不算） |

**补丁无部分覆盖**的保证方式：`plan_patch()` 在 `append_guarded()` 的 writer 事务内部执行，
与追加共用同一把锁和同一份已提交状态；任一冲突直接抛出，builder 返回前不会写 journal。

## 6. 接真实 Cloudflare（W3-A）

发布端只需实现两个方法（`PublicationClient` 协议）：

```python
put_asset(publication_id, media_id, digest, payload) -> {"sha256": <digest>}
commit(publication_id, commit: PublishCommit) -> {"publication_id", "committed_at"}
```

- `commit` 报文 = `contracts/v2/schemas/api.publish-commit.schema.json`（`{publication_id, project, papers:[{paper, reactions, seq, paper_snapshot_sha256, media_ids}]}`）。
- DO 侧必须校验：`publication_id` 与路由一致；`papers[*].media_ids` 全部已上传；未 commit 的发布不进列表。
- 补丁导入端（本地）已实现 §1 的全部校验；公网侧若改用不同的 `paper_snapshot_sha256` 口径，
  必须在 `docs/chemex-v2/STATUS.md` 的集成请求里对齐，否则每次回流都会 `baseline_mismatch`。
- `StubCloud` 里的 claim/CAS/幂等/`export_patch` 是**测试支撑**，不替代 W3-A 的 `PaperReviewObject`；
  但它的 publish 校验是照 `apps/cloud/src/publications.ts#commitPublication` 复刻的：
  `sha256(JCS(paper))` 复算、`media_ids` 与 `referencedMedia()` 双向相等、未上传资产拒绝 commit、
  未 commit 不进列表。门禁通过即意味着本地清单能过真实 DO 的同名校验。
- 云端当前 `proposals` 恒为空、`adopt_proposal` 404、`sources pages` 404。本地 `apply-patch`
  **不依赖**这三项能力（只对 `undo` 做 `target_event_id` 依赖检查；页媒体只落在本地
  `page_media` 映射里）。

## 7. 不做假的地方

- `verified-sdf` 只包含真正被人工 `verify` 的反应里**有结构**的参与者；`unresolved`/解析失败会跳过并计数，
  绝不补结构。
- p05 的公开基线没有结构（`source_crops: []`、参与者 `unresolved`），所以它的 verified-sdf 是 0 条记录，
  这是数据事实（`records.verified-sdf.records == 0`）。
- 没有凭据/没有网络时不做"假装发布"：`--dry-run` 明确 `committed:false`，`--stub` 明确 `mode:"stub"`。
