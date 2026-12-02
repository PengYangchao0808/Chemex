# W3-B · 云端 UI（CloudAdapter / 协作 / 补丁回流）—— 状态报告

**任务**：`task-11`。**执行**：W3-B（Cloud-UI-Agent）。
**结论：门禁四条全部真实跑通（build 0 / 单测 176、聚焦 33 / e2e 15+2skip、聚焦 4），V1 = 286 未退化。
公网侧后端是契约级 stub（无 Cloudflare 账号，W3-A 无法在本机起 Worker），已在 §3 显式标注。**

写作用域：`apps/web/src/adapters/cloud/**`、`apps/web/src/collaboration/**`、
`apps/web/tests/w3_cloud/**`、`apps/web/tests/w3_cloud_e2e/**`；另按要求写本文件。
`git status` 中本项目改动只有这四处 + 本报告，无越界。

## 1. 交付物清单

```
apps/web/src/adapters/cloud/
├── CloudAdapter.ts       DataAdapter 全量实现：把 HTTP/WS 映射到与 LocalAdapter 同一契约
├── signals.ts            云侧唯一状态通道：lease（held/other/lost + TTL）、live、chemistry、409
├── live.ts               /live 客户端：指数退避、after_seq 续传、resync/缺口 → 快照请求
├── chemistry.ts          化学代理断线门：记住失败操作，retry 用同一参数重放
├── collab.ts             协作聚合（进度/领单者/待审数）+ 解析器 + 缺失时返回 null 的降级
├── patch.ts              纸级补丁摘要（N 事件 / 发布版本 / 导出时间）+ 文件名 + 下载动作
└── index.ts              对外导出

apps/web/src/collaboration/
├── CloudWorkbench.tsx    组装：原样挂载 W1-B ChemexWorkbench + 协作层（唯一 remount 由显式动作触发）
├── useCollaboration.ts   会话/路由/聚合/租约倒计时/live/409/化学健康；resync 只重取快照
├── panels.tsx            协作条（L1 进度、L2 领单者、L4 你持有/他人持有 + TTL）、409 比较面板、
│                         化学断线重试、补丁下载
├── cloudEditorSlot.tsx   把 W2-B Ketcher 接到云端写入通道（租约 + expected_version + 稳定 client_op_id）
├── cloud.css             协作层样式（auto-fit，无固定宽度，600–900px 不溢出）
└── index.ts

apps/web/tests/w3_cloud/          vitest（契约级 stub，真实 HTTP）
├── stubSeed.ts                  用冻结 fixture 播种（p05 + 克隆出的 p06），node:fs 读取
├── stubRoutes.ts                §3.3 路由 + 真实并发协议（claim 互斥、client_op_id 幂等、CAS、undo）
├── stubServer.ts                node:http 服务 + `/` 静态首屏 HTML + JSON 404
├── cloudHarness.tsx             CloudAdapter + 注入 socket 的渲染 harness
├── cloudAdapter.test.ts         13 tests：契约/路径/租约/409/补丁/协作/化学
├── live.test.ts                 6 tests：退避阶梯、after_seq、resync、缺口、坏帧
├── collabLevels.test.tsx        6 tests：L1/L2/L4 协作 UI、423 只读、补丁摘要、化学重试保草稿
├── conflictLive.test.tsx        4 tests：409 本地/服务器比较、keep/discard/retry、resync 保卡保草稿保缩放
└── firstScreen.test.tsx         4 tests：静态 HTML vs JSON API、JSON 404、`%2D` 只编码一次、上下文页 404 降级

apps/web/tests/w3_cloud_e2e/      Playwright（真实 Chromium + 真实 HTTP）
├── harness.html / harness.tsx   真组件树 + CloudAdapter（/live 注入休眠 socket，见 §3）
└── cloud.spec.ts                4 tests：两上下文并行、同文献互斥只读、刷新保持身份与版本、静态/API
```

## 2. 门禁（真实输出，2026-12-02 本机；命令按 D2 改写后的 `& $NODE $PNPM ...`）

| 门禁 | 命令 | 退出码 | 真实计数 |
|---|---|---|---|
| 构建 | `pnpm -C apps/web run build` | **0** | `tsc --noEmit` 0；`dist/index.html` 0.51 kB，css 13.89 kB，js **317.71 kB / gzip 101.10 kB**（与 W2 之后一致：云端壳未接 `main.tsx`，见 §6） |
| Web 单测（全量） | `pnpm -C apps/web run test` | **0** | **24 files / 176 tests 全通过**（基线 19/143 + 本次 5/33，无退化） |
| Web 单测（W3-B 聚焦） | `pnpm exec vitest run tests/w3_cloud` | **0** | **5 files / 33 tests 全通过** |
| Web e2e（全量） | `pnpm -C apps/web run test:e2e` | **0** | **15 passed, 2 skipped**（基线 11 + 本次 4；2 skipped 是 W2-B 既有 `test.fixme`） |
| Web e2e（W3-B 聚焦） | `pnpm exec playwright test tests/w3_cloud_e2e` | **0** | **4 passed**（3.5 s） |
| V1 JS 契约+审核 | `node --test tests/contracts tests/review` | **0** | **105 pass / 0 fail** |
| V1 UI 单元 | `node --test "tests/ui/*.test.mjs"` | **0** | **38 pass / 0 fail** |
| V1 Python | `python -m pytest tests/chemistry tests/skill tests/regression -q` | **0** | **143 passed**（3.59 s，未跑 `benchmark/run.py`，符合 D7.1） |
| **V1 合计** | — | — | **286 pass / 0 fail / 0 skip，未退化** |

单测稳定性：`conflictLive.test.tsx` 曾有一次 1/3 概率的竞态（409 后服务器快照 `loading…` 未落地就读文本），
改成 `waitFor` 后连跑 4 次全绿；全量套件连跑 2 次均 176 passed。

> 备注：`pnpm -C apps/web run test -- tests/w3_cloud` 在本机 **不会把位置参数传给 vitest**（实测跑的是全量 24/176，
> 退出码 0）。要聚焦请用 `pnpm -C apps/web exec vitest run tests/w3_cloud`（33/5）。两种跑法都通过。

## 3. e2e / stub 状态（不粉饰）

- **公网侧后端 = 契约级 stub**。本机无 Cloudflare 账号（D2），W3-A 的 Worker/DO 是 workerd 单测交付物，
  W3-B 的浏览器侧验证对 `tests/w3_cloud/stubServer.ts` 发起**真实 HTTP**：同一 `{ok,value}`/`{ok,error}`
  信封、同一 §3.3 路径、真实 423/409/410、真实 `client_op_id` 幂等与 CAS、真实 claim 互斥。
  stub 不是生产后端：无 Access JWT、无 R2、无 DO 隔离。
- **`/live` 在 e2e 中没有真跑**：stub 不升级 WebSocket，harness 注入「休眠 socket」，`collab-live` 会显示
  `connecting`。续传阶梯/`after_seq`/`resync`/缺口全部在 `tests/w3_cloud/live.test.ts` 用**注入 socket 工厂**
  验证（6 条）。与 W3-A 的帧形状已按代码核对：`{project_id,paper_id,seq,kind:"resync"|"review_committed",
  reaction_ids,event_ids}`（`apps/cloud/src/paper-review-object.ts`），与 `parseLiveFrame` 一致。
- **e2e 页面经 Vite dev server + `/api` 同源代理**（与生产同源一致，避免 CORS 掩盖问题）。
- **两上下文并行**：A 审 p05、B 审 p06，各自 `Entry 11` 前进，服务端 2 条事件分属两篇、两名 actor。
- **同文献互斥**：A 持 p05，B 打开同一卡 → `collab-lease=other`、`deck-verify` disabled、
  `evidence-panel`/`deck-split` 可见、页面无 `[role="dialog"]`，B 零写入。
- **刷新**：A 决策后回到原卡 `v2`，硬刷新后仍 `cloud · cloud-reviewer-a`、`v2`、租约恢复为 `held`（同主体恢复）。

## 4. 与 `LocalAdapter` 的差异表（只允许这几处）

| 项 | `LocalAdapter` | `CloudAdapter` | 测试 |
|---|---|---|---|
| `session().mode` | `local` | **`cloud`** | `cloudAdapter.test.ts` |
| `capabilities.workspace_write` | 服端给值 | **强制 `false`**（公网无工作站） | 同上（服端即使回 true 也压成 false） |
| `capabilities.native_clipboard` | 服端给值 | **强制 `false`** | 同上 |
| `importPackage` | `POST P/imports` | **抛 `unsupported`**（公网只由发布包写入） | 同上 |
| 其余 17 个 `DataAdapter` 方法 | §3.3 路径/查询串/信封 | **完全委托给 `LocalAdapter`**（零路径复制） | 路径逐条相等 + `/live` URL 相等 |
| 侧信道（非契约） | 无 | `state()/onSignal()/tick()/currentConflict()/retryChemistry()/collabSnapshot()/downloadPatch()` | 全部单测覆盖 |

## 5. §3.3 并发协议 → 实现 → 断言

| 规则 | 实现 | 断言 |
|---|---|---|
| 1 claim 互斥/423/30s 续租/离开释放 | `CloudAdapter.acquireClaim/renewClaim/releaseClaim` + `signals.leaseOther/lost`；deck 的 `useClaim` 30s 心跳复用不变 | 第二客户端 423 → `lease.status='other'` + `blocked_until`；UI 只读但不弹框；e2e 同条 |
| 2 版本 + `client_op_id` 幂等同事务 | 原样 POST `X/review`；409 记 `currentConflict()`（含服务器版本），**不自动重试** | 409 后事件数不变；同 `client_op_id` 重放返回同一 `event_id`；比较面板显示 v1↔v2 |
| 2/3 409 保留草稿 | deck 自己写 `sessionStorage` 草稿；协作层只读不写；`ConflictCompare` 由用户选 keep/discard/**re-apply**（新 `client_op_id` + `expected_version=服务器版本`） | keep 草稿仍在；discard 清草稿并回到 v2；re-apply 后 v3 且面板关闭 |
| 3 撤回是补偿事件 | 委托 `LocalAdapter`（stub 校验「只能是自己的、且是最后一条」） | 幂等/冲突路径已覆盖；undo 具体语义属 W1-A/W1-B |
| 4 补丁严格回放 | 公网只导出：`downloadPatch(ref)` → `{events, publication_id, exported_at, sha256}` + 文件名 + 下载动作（交给 W3-C `apply-patch`） | 摘要「1 event · publication pub_demo_… · exported …」；导入路径显式 `unsupported` |
| 5 热刷新游标 | `LiveStream` 自持最后已应用 `seq`，重连带 `after_seq`；`resync`/缺口 → **只重取聚合快照**，deck 不 remount | resync 通知出现、聚合再取、缩放仍 150%、草稿仍在；只有点「Reload this card」才 remount |

## 6. 集成请求（都不在我作用域，请不要由我改）

1. **`apps/web/src/main.tsx`（Lead）**：把占位面板换成云端协作壳，并注入 `CloudAdapter`：

   ```tsx
   import { CloudAdapter } from './adapters/cloud/CloudAdapter'
   import { CloudWorkbench } from './collaboration/CloudWorkbench'

   const adapter = new CloudAdapter({ baseUrl: '/api/v2' }) // 公网同源
   // ...
   <CloudWorkbench adapter={adapter} title="ChemEx · public review" />
   ```

   `CloudWorkbench` 默认已经注入 W2-B Ketcher（`createCloudEditorSlot`），宿主无需再传 `editorSlot`。
   首屏仍然不会被 Ketcher/Indigo 污染（编辑器按需动态加载，构建产物与 W2 后一致）。
2. **`apps/web/vite.config.ts`（Lead）**：dev 代理目前指向 `127.0.0.1:8765`（本地服务）。做公网 UI 联调时
   需要把 `/api` 指到云端 origin；建议用 `VITE_CHEMEX_API_TARGET` 环境变量切换，默认保持本地不变。
3. **`GET R/patch` 路径不一致（W3-A / Lead 裁决）**：契约 §3.3 是**纸级** `GET P/papers/{paper_id}/patch`，
   `LocalAdapter`/`CloudAdapter` 都按此发；W3-A 只注册了**反应级**
   `GET P/papers/{paper_id}/reactions/{reaction_id}/patch`（实现内部仍按 paper 取补丁）。
   请在 Worker 加一条纸级 alias（最省事），否则真实公网 `exportPatch` 会 404，补丁回流断链。
4. **协作聚合端点缺失（W3-A / Lead）**：§3.3 没有「谁领了哪篇、待审多少」的端点。W3-B 按下列形状实现并已降级：

   ```
   GET /api/v2/projects/{project_id}/collaboration
   -> { project:{...Counts, project_id, title, reviewers},
        papers:[{paper_id,title,state:"free"|"held_by_me"|"held_by_other",holder:{actor_id,display_name}|null,
                 expires_at,pending,verified,total}],
        seq, generated_at }
   ```

   形状常量与解析器在 `apps/web/src/adapters/cloud/collab.ts`（`parseCollabSnapshot`）。真实 Worker 若返回
   404/`unsupported`，UI 显示「collaboration aggregate unavailable — plain counts only」，不会假造领单者。
   L1 的进度已用 `GET /projects` 的 counts 兜底（不依赖该端点）。
5. **`DeckIntent` 缺「结构编辑」变体（Lead）**：W2-B 的 Wave-2 出口项仍在。云端编辑器写入通道暂由
   `collaboration/cloudEditorSlot.tsx` 提供（租约 + `expected_version` + 每卡稳定 `client_op_id`，
   ACK 后回调刷新），**它绕过了 `dispatchCommand` 唯一写入口**。建议 Lead 在 W1-B 的 `DeckIntent` 加 `edit`
   变体后，把我的 `submitEdit` 换成 deck 的通道，云端与本地行为即完全一致。
6. **`STATUS.md` 的 Wave 3 勾选（Lead）**：`docs/chemex-v2/STATUS.md` 由 Lead 维护，请按本报告回填 W3-B 一行。

## 7. 未达标 / 遗留风险

1. **公网后端是 stub**：真实 Worker 只按代码级对齐（路由、错误码 423/409/410、`%2D` 只编码一次、`/live` 帧形状），
   没有一次「真实 workerd + 真实浏览器」的联调。W3-A 的 workerd 测试与我的浏览器测试是两条独立证据。
2. **`/live` 真浏览器未验证**：e2e 注入休眠 socket，`live: connecting` 会一直显示。断线重连的**真实**网络行为
   （代理掐连接、Cloudflare 1006）没有机器验证，只验证了状态机与协议形状。
3. **租约 TTL 用的是客户端时钟**：倒计时由 `claim.expires_at` 与本地 `Date.now()` 求差；客户端时钟偏差会让倒计时
   偏大/偏小（服务端仍以自己时钟裁决，不会因此放行写入）。未做服务器时间同步。
4. **协作聚合缺失时 L2 无领单者**：真实 Worker 现在没有该端点（§6.4），所以对真实公网只有 L1 进度 + L4 自己的租约；
   「文献当前领单者」在 §6.4 落地前只在 stub 下成立。
5. **p05 六条都没有可绘制结构**（W1-B §6），所以「卡片中段反应式」在云端同样显示「No structure…」；
   化学代理断线因此走 **adapter 门 + 协作条重试**验证（`render` 失败→草稿保留→重试成功），
   而不是通过真实卡片缩略图触发。OCSR/Ketcher 的复用是「同一 `createStructureEditorSlot` + 同一 `parseStructure`」，
   编辑器本体未在 e2e 里真开（Indigo WASM 由 W2-B 自己的 e2e 覆盖）。
6. **补丁「交给本地导入」只到下载**：公网只 `downloadPatch` + 文件名约定
   `chemex.patch.<paper>.<publication>.<exported_at>.json`；`apply-patch` 的回流与去重属 W3-C。
7. **409 的「服务器版本」只有版本号**：§3.3 错误体不带服务器反应快照，所以面板里的服务器状态是紧接着
   `GET X` 重新取的；如果这期间又有人提交，面板显示的版本会落后一次（不会错写，`expected_version` 用最新值重试）。
8. **结构编辑写通道**是临时实现（§6.5），在 Lead 采纳 `edit` intent 前，它与 deck 的 `dispatchCommand` 单写入口
   有重复；两条路径都走同一 `client_op_id` 幂等语义，但审计上应合并。
