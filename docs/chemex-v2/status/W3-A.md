# W3-A · 云端状态（Worker 路由、DO 事务、发布校验、媒体）— 状态报告

**任务**：`task-10`（`task-6..9` 已完成，依赖满足）。**分支**：`feat/v0.2.0`（未 commit）。
**写作用域**：`apps/cloud/{src,migrations,tests}/**`。未修改 `apps/cloud/{package.json,wrangler.jsonc}`、未碰 `apps/web/**`、未改 V1 任何文件。
**结论**：**门禁全绿（48/48，3 文件，EXIT=0）**；**workerd（wrangler dev --local）真实跑起来了**，并用真实 Worker + SQLite Durable Object + R2 完成 18 项端到端 smoke（18/18）。**未做真实 Cloudflare 部署**（无账号凭据，D2）：真实 Access team JWT、线上 R2/DO 仍是部署阶段人工验收项。

## 1. 文件清单（42 个新文件，约 4 300 行）

| 分组 | 文件 | 作用 |
|---|---|---|
| 入口 | `src/worker.ts` | Worker 默认导出：`/api/*` 走 `createApp`，其余交给 `ASSETS`（SPA fallback），同时导出 `PaperReviewObject` |
| 路由 | `src/app.ts` | 路由表 21 条 + 认证前置 + **API 永不出 HTML** 兜底断言 |
| | `src/context.ts` | `AppDeps` / `RouteContext` 注入点 |
| | `src/routes/catalog-routes.ts` | session、projects、papers、reactions、media、patch |
| | `src/routes/review-routes.ts` | claim 三动词、`POST X/review`、`GET R/live`（WS 升级转 DO） |
| | `src/routes/publication-routes.ts` | 资产上传、commit |
| | `src/routes/chem-routes.ts` | `/chem/{render,parse,ocsr}` 代理入口 |
| 鉴权 | `src/auth.ts` | Access JWT：`Cf-Access-Jwt-Assertion` 头 / `CF_Authorization` cookie；RS256 JWKS 验签（WebCrypto）+ `aud`/`exp`/`nbf`/`iss`；groups→reviewer/publisher；`requireRole`（含 publication ACL 收窄）；401/403 语义 |
| 状态机 | `src/state/sql.ts` | DO SQLite 接口（`sql.exec` / `transactionSync`）+ 版本化 `migrate()` |
| | `src/state/rows.ts` | 单篇基线行读取、RFC 3339 秒级时间、过期判定 |
| | `src/state/claims.ts` | TTL 120s claim：acquire/续租保留 claim_id/过期接手/释放/require/peek，错误码与本地一致 |
| | `src/state/review-ops.ts` | 7 种 Operation 纯函数（verify 要求四检查项有证据或理由；实质修改重置 check 并把 verified 打回 pending；pose 不重置；undo 为补偿） |
| | `src/state/review-commands.ts` | **幂等 → claim → CAS → 事件/投影/seq/live 全在同一 `transactionSync()`** |
| | `src/state/engine.ts` | `ReviewState`：seed 基线、snapshot、summary、backlog、exportPatch、claim 门面 |
| DO | `src/paper-review-object.ts` | workerd 外壳：构造真 `ctx.storage`、WebSocket 升级（先回放后推送）、异常转 JSON 信封 |
| | `src/do-handler.ts` | 与 workerd 解耦的内部路由（测试夹具直接复用） |
| | `src/do-client.ts` | Worker→DO 的纯 TS 客户端；从 DO 错误信封还原 `ApiError` |
| 发布/媒体 | `src/publications.ts` | R2 布局、commit 校验、不可变发布、项目指针最后写 |
| | `src/media.ts` | `media/<sha256>` 内容寻址；上传摘要不符即拒 |
| | `src/catalog.ts` | 已发布索引 + DO 聚合计数（projects/papers/reactions 过滤与分页） |
| 其它 | `src/errors.ts`、`src/http.ts`、`src/env.ts`、`src/contracts.ts` | 冻结错误码与信封、游标分页/路径匹配、绑定结构类型、W0-A runtime 校验器封装 |
| 迁移 | `migrations/0001_initial.ts` | v1：`schema_migrations` / `papers` / `projection` / `proposals` / `events` / `ops` / `claims` / `live`，全部 `IF NOT EXISTS` |
| 测试 | `tests/helpers/{sqlite,fixtures,fakes}.ts` | `node:sqlite` 适配器（真 SQL + 真回滚 + 事务计数）、W0-A 冻结 fixture、内存 R2 / 内联 DO / token 认证器 |
| | `tests/state.test.ts`（18）| 状态机与事务边界 |
| | `tests/http.test.ts`（20）| 认证/角色/JWKS 验签/JSON 非 HTML/媒体/化学代理/HTTP 协同 |
| | `tests/publication.test.ts`（10）| commit 校验、不可变、未完成不可见、计数聚合 |
| | `tests/workerd-smoke.mjs` | 手动 workerd 端到端冒烟（18 项，见 §4） |

## 2. 交付逐条对照

1. **`worker.ts` 分流**：`/api` 前缀判断在资产绑定之前；`/api/v2/*` 未匹配 → JSON 404；方法不符 → JSON 405；任何 handler 若产出 `text/html` 会被替换为 JSON 502（`src/app.ts` 末尾兜底）。Access JWT 校验见 `src/auth.ts`；角色不足 → 403（`invalid_payload` 状态码 403）。`GET /api/v2/session` → `mode:"cloud"`、`workspace_write:false`，其余能力按角色（`reviewer/publisher`）计算。
2. **R2 媒体**：键固定 `media/<sha256>`；`POST /publications/{id}/assets/{sha256}` 先算上传字节摘要再写入，不符 → 400 且 R2 无对象（单测与 workerd 冒烟均断言）。
3. **commit**：`PublishCommitRequest` 契约校验 → 每篇 `paper_snapshot_sha256 === sha256(canonicalJson(paper))`（RFC 8785）→ `media_id → sha256` 只能来自快照自身（`Source.sha256` / `SourceCrop.sha256`）且资产必须已在 R2 → 逐篇 seed DO → 写 manifest → **最后**写 `projects/<project_id>.json` 指针。任何一步失败都不产生项目指针，因此**未完成 commit 不进列表**（单测 + workerd 冒烟覆盖）。
4. **`PaperReviewObject`**：`acquireClaim/renewClaim/releaseClaim/submitReview/exportPatch/WS` 全部实现；TTL 120s；被占 423（带 `claim_expires_at`）；版本不符 409（带 `current_version`）；同主体同 `client_op_id` 同载荷返回原 `{event, seq}`。事务边界见 §3。
5. **migrations**：版本号 + `schema_migrations` 记录 + `IF NOT EXISTS`，`migrate()` 幂等（单测断言 `appliedMigrations=[1]`，重复 seed/重连不重复建表）。
6. **化学代理**：转发到 `CHEM_SERVICE_URL/api/v2/chem/{op}`，带 `Authorization: Bearer $CHEM_SERVICE_TOKEN` 与 `x-chemex-service`；超时 30s；后端不可达 / 非 JSON / 非信封 → **502 `provider_unavailable` JSON**；结构化 4xx 原样透传。workerd 冒烟实测了「转发成功」与「后端关闭 → 502」两条。
7. **目录列表**：`GET /projects`、`/papers`、`/reactions`（含单条、`query/year/journal/corresponding_author/status`、`status/abnormal_only/scope_label` 过滤、游标分页）读取已发布索引 + 每篇 DO `summary` 聚合计数。

## 3. 事务边界（具体代码位置）

**唯一**的 claim/CAS/幂等/事件/投影/seq 事务：`src/state/review-commands.ts` 第 52 行
`return storage.transactionSync(() => { ... })`，闭包内顺序为

1. `loadPaperRow` + `loadReactionRow`（`src/state/rows.ts`）
2. `ops` 幂等查询 → 同载荷回原 event/seq，异载荷 409（`review-commands.ts:71-86`）
3. `claimRequire`（`src/state/claims.ts`）
4. CAS `expected_version !== current.version → 409 + current_version`
5. `applyOperation`/`applyUndo`（`src/state/review-ops.ts`）+ `runtime.validateReviewEvent`
6. 五处写入：`events`、`ops`、`projection`、`papers.seq`、`live`（`review-commands.ts:165-193`）

断言：`tests/state.test.ts`「transaction boundary」两条 —— 命令前后 `MemoryStorage.transactions` 恰好 +1；CAS 失败后 `events/ops=0`、`papers.seq=0`、claim 仍在（真 `BEGIN IMMEDIATE`/`ROLLBACK`）。
claim 三动词、seed、backlog、exportPatch 也各自包在 `transactionSync()` 内（`src/state/engine.ts`），读多表快照同事务，避免读到半更新状态。

## 4. 门禁（真实输出）

### 4.1 单元/集成门禁（任务书命令，真实执行）

```powershell
$env:PATH = '<node bin>;' + $env:PATH
& $NODE $PNPM -C apps/cloud run test -- tests/state.test.ts tests/http.test.ts tests/publication.test.ts
```

```
 RUN  v4.1.12 E:/Calculations/AI4S_ML_Studys/Phobol/dsh-plugin-chemdata/apps/cloud
 ✓ tests/state.test.ts (18 tests) 50ms
 ✓ tests/publication.test.ts (10 tests) 54ms
 ✓ tests/http.test.ts (20 tests) 253ms
 Test Files  3 passed (3)
      Tests  48 passed (48)
NODE_EXIT=0
```

覆盖任务书全部通过标准：
两人同时领单（HTTP 层 423 + `claim_expires_at`）· TTL 过期可接手（+121s，新 claim_id）· 过时版本 409 带 `current_version` 且状态未改 · 同 `client_op_id` 重试返回**同一 event_id/seq** 且零新增行、异载荷 409 · WS 重连按 `after_seq` 追齐（0→[1,2,3]、1→[2,3]、99→`resync`）· 未 commit 发布不出现（资产上传后列表为空）· `/api/v2` 错误响应显式断言 `content-type: application/json`（401/403/404/405/409/423/426/500/502 全覆盖，且 `GET /` 才是 HTML）· 资产 sha256 不匹配被拒且 R2 无对象。

### 4.2 workerd 真实运行（**真跑了，不是退化方案**）

`apps/cloud/node_modules` 里 workerd 2026-11-27 可执行、wrangler 4.169.1 `dev --local` 正常：

- `wrangler dev --local --ip 127.0.0.1 --port 8799` → `Ready on http://127.0.0.1:8799`，绑定全部就绪（`PAPER_DO` Durable Object / `MEDIA` R2 / `ASSETS`）。
- 捆绑阶段还抓到过一个真实缺陷（`src/routes/catalog-routes.ts` 从错误模块导入 `readAcl`），修复后每次改动都能热重建：`⎔ Local server updated and ready`。
- **`tests/workerd-smoke.mjs` 18/18**：脚本自建 127.0.0.1:8798 的 JWKS + 化学 stub，用 `--var ACCESS_JWKS_URL:http://127.0.0.1:8798/certs --var CHEM_SERVICE_URL:http://127.0.0.1:8798` 起 Worker，RS256 私钥签发 Access 形状 JWT（`iss/aud/exp/groups`）后走真实 HTTP：

```
ok 1  - session is cloud with workspace_write=false
ok 2  - SPA root is HTML
ok 3  - unknown API route is JSON 404
ok 4-6 - 三个 media 资产上传（content-addressed）
ok 7  - mismatched asset digest rejected
ok 8  - publication commit accepted
ok 9  - committed project is listed with DO counts
ok 10 - claim acquired in the Durable Object
ok 11 - review committed at seq 1
ok 12 - same client_op_id replays the same event
ok 13 - paper counts aggregate the DO projection
ok 14 - paper-level patch exported from the DO
ok 15 - published media served byte-identically from R2
ok 16 - chemistry proxy forwards to the tunnel backend
ok 17 - identical commit replays the original committed_at
ok 18 - chemistry proxy down is a JSON 502 provider_unavailable
18 checks passed, 0 failed (NODE_EXIT=0)
```

即：**真实 workerd 下 SQLite Durable Object 的 claim/CAS/幂等/事件/seq/投影、R2 内容寻址与读回、JWKS 验签链路、化学代理的 200 与 502 都被真跑过**。为让本地能注入签名密钥，`Env` 增加了可选 `ACCESS_JWKS_URL`（生产不设即用 `https://$ACCESS_TEAM_DOMAIN/cdn-cgi/access/certs`）；这是配置项，不是鉴权旁路——没有合法 JWT 依然 401。
另实测（未覆盖在 18 项里）：真实网络下 `ACCESS_TEAM_DOMAIN=chemex.cloudflareaccess.com` 的 JWKS 可被 workerd 拉取并解析，伪造 kid 的 JWT 被拒为 401，说明部署后验签路径可用。

### 4.3 部署打包 dry-run（不需要账号）

```
& $NODE node_modules/wrangler/bin/wrangler.js deploy --dry-run --outdir %TEMP%\chemex-dryrun
✨ Read 11 files from the assets directory ...\apps\web\dist
Total Upload: 182.29 KiB / gzip: 40.64 KiB
env.PAPER_DO (PaperReviewObject)  Durable Object / env.MEDIA (chemex-media) R2 Bucket / env.ASSETS Assets ...
--dry-run: exiting now.
WRANGLER_EXIT=0   (worker.js 186 668 B)
```

即「同一 `wrangler.jsonc` + `src/worker.ts`」的产物可被打包为可部署 Worker；只差账号凭据真正上传。

### 4.4 V1 回归

本波未改 V1 文件（`git status` 中我的改动只在 `apps/cloud/{src,migrations,tests}` 与 `docs/chemex-v2/status/W3-A.md`），未跑 `benchmark/run.py`（D7.1 禁止）。

## 5. 云端端点（供 W3-B/W3-C 对接）

`GET /api/v2/session` · `GET /projects` · `GET /projects/{p}` · `GET /projects/{p}/papers` · `GET /projects/{p}/papers/{paper}` · `GET .../reactions` · `GET .../reactions/{r}` · `GET .../media/{media_id}` · `GET .../sources/{s}/pages/{n}`（见 §6）· `GET .../reactions/{r}/patch` · `POST .../claim` · `PATCH/DELETE .../claim/{claim_id}` · `GET .../live?after_seq=n`（WS）· `POST .../reactions/{r}/review` · `POST /publications/{pub}/assets/{sha256}` · `POST /publications/{pub}/commit` · `POST /chem/{render,parse,ocsr}`。
所有 `/api/v2` 端点要求 Access 身份（无 token → 401 JSON）；`POST /projects` → 405（公网只读，项目由 commit 产生）。

## 6. 未达标项（不谎报）

1. **没有真实 `wrangler deploy`**：无 Cloudflare 账号凭据（D2）。真实 Access application/team、线上 R2 bucket、线上 DO 均未创建；join 真实 Access JWT（Access 签发的 RS256）未验、线上 R2 一致性未验。
2. **`GET .../sources/{s}/pages/{n}` 目前恒返回结构化 404**：`PublishCommitRequest` 没有「预生成上下文页」字段，发布器侧（W3-C）也没上传页图；当前返回 `not_found` 而不是假装成功。需要契约加字段后才能真出图。
3. **云端 `proposals` 恒为空**：`PublishCommitPaper` 没有 proposals 字段，commit 只能 seed `proposals: []`；因此公网 `adopt_proposal` 会 404、`GET .../reactions/{r}` 的 `proposals` 为空。属契约缺口（见 §8）。
4. **WebSocket 长连接未在 workerd 冒烟**（Node 侧无带自定义头的标准 WS 客户端）：升级路由、先回放后推送、`after_seq` 追齐/`resync` 已由单测覆盖（`backlog` 语义 + `GET live` 无 Upgrade → 426 JSON），但真实浏览器/DO hibernation 双端联调留 W3-B e2e 与部署验收。
5. **角色模型**：`reviewer/publisher` 由 Access group（默认 `chemex-reviewers`/`chemex-publishers`，可用 `CHEMEX_*_GROUP` 覆盖）决定；publication ACL 存在时再收窄（ACL 由 commit 写入 publisher=提交者、reviewers=[]，即未配置成员时按全局角色）。细粒度「每篇文献成员表」属部署阶段 Access Policy/ACL 配置。
6. **限流/缓存**：目录列表每请求对每篇文献调一次 DO `summary`，未加缓存与限流；小规模可用，部署前建议加 Cache API/限流。

## 7. 部署阶段待办（Access / R2 / DO / 凭据）

1. `wrangler r2 bucket create chemex-media`；DO 命名空间 `v1 new_sqlite_classes:[PaperReviewObject]` 首次 `wrangler deploy` 自动创建。
2. 建 Access application：`ACCESS_AUD`（application audience tag）、`ACCESS_TEAM_DOMAIN`；配置 policy 与 groups（默认 `chemex-publishers`/`chemex-reviewers`，或在 vars 里改名）。
3. `wrangler secret put CHEM_SERVICE_TOKEN`（Python 化学服务的独立凭据）；`CHEM_SERVICE_URL` 指向 Tunnel 公网主机名；Python 端需校验该凭据并实现 `/api/v2/chem/*`。
4. `ACCESS_JWKS_URL` 可不设（默认 `https://<team>/cdn-cgi/access/certs`）；仅在 Access 走自定义域名时覆盖。
5. 人工验收：真实 Access 登录 → session → 两人抢单 423 → 409 冲突 → WS 重连追齐 → 发布/commit → 补丁下载。
6. 中文本地冒烟命令见 `tests/workerd-smoke.mjs` 文件头注释（workerd 本地已实测）。

## 8. 集成请求（给 Lead / W3-B / W3-C，未直接改别人文件）

1. **W3-B（必需）**：`reaction_id` 路径段必须 `encodeURIComponent` 一次。canonical id 内含 `%2D`（如 `rx.proj.p05.B02%2Dp05%2Dr1.exp_10`），直接拼 URL 会被路由器解码一次而变成 `B02-p05-r1`，服务端按「body 与 path 不一致」回 `invalid_payload`。已在 `tests/http.test.ts` 里用 `encodeURIComponent` 断言。
2. **W3-C（必需）**：`paper_snapshot_sha256 = sha256Hex(canonicalJson(paper))`，其中 `paper` 就是 `PublishCommitPaper.paper` 本身（RFC 8785 JCS、UTF-8）；`media_ids` 必须是该快照里**被引用到的全部** media（`Source.media_id`+`Source.sha256`、`SourceCrop.media_id`+`SourceCrop.sha256`），且每个 `media/<sha256>` 必须先上传成功。多传/少传/重复都会被 400 拒绝。
3. **契约缺口（需 Lead 裁决，可选 v2.1）**：`PublishCommitPaper` 缺 `proposals`（云端 adopt_proposal 无法工作）、缺预生成上下文页字段（`GET sources/{s}/pages/{n}` 无法出图）。二者都不阻塞本波门禁，但 W3-C 的「发布后公网可看上下文页/采纳候选」需要它。
4. **无需新增依赖**：`node:sqlite` 是 Node 内置，测试只用既有 vitest/wrangler；`package.json`/`wrangler.jsonc` 无需改动（`ACCESS_JWKS_URL` 是可选 var，不设即默认行为）。

## 9. 遗留风险

1. **R2 无事务**：commit 的不可变性检查是「先读 manifest 再写」，同一 `publication_id` 的不同快照并发提交可能出现后写覆盖。发布 CLI 应保证 publication_id 唯一（内容/时间派生）；已用「项目指针最后写」保证半成品不可见，但 ID 冲突仍属发布端纪律。
2. **DO 是单篇单实例**：`publication_id|project_id|paper_id` 路由正确，但如果同一 paper 以两个 publication_id 发布两次，会出现两个互不相通的审核状态（设计上允许，产品需约束「同一论文只有一次在版发布」）。
3. `segmented JSON.parse` 后未再走一次全量 `validateReaction`（seed 时已校验），若手工改库可能读到不合法行；正常路径不触发。
4. `GET /projects` 每次全量读项目指针并对每篇文献调 DO；规模变大需要缓存层（见 §6.6）。
5. workerd 冒烟依赖本机 8798 端口与 `apps/web/dist` 存在（资产）；`apps/web/dist` 由 W3-B 构建产物提供，缺失时 wrangler 会报 assets 目录错误。
