# ChemEx v0.2.0 — 波次状态板

> **状态文件约定（重要）**：每个任务**不要**改本文件。请在
> `docs/chemex-v2/status/<TASK_ID>.md` 写自己的小节（例：`status/W0-A.md`），
> 由 Lead 在波次集成时汇总到本文件。这样可以并行写入而不冲突。
> （历史波次记录保留在下方作为审计轨迹；**当前口径以本节为准**，历史数字不再回填。）

## V0.2.0 候选版 · 集成修复（Lead 实测 2026-12-02）

**分支** `feat/v0.2.0`，最后一个代码提交 `bcbeaa3`，其后仅文档提交（HEAD 以 `git rev-parse HEAD` 为准；基线 `245e3c5`；未推送远端，`main` 未改）。

| 阶段提交 | 内容 |
|---|---|
| `58e70bd` | 1·B 补丁回流统一走 `publication.apply_patch`；Web/CLI/DSH 六种导出统一真实实现；`verified_only` 不夹带未审数据 |
| `e283fdf` | 1·C Cloud `tsconfig` + 论文级 `GET /patch` + `GET /collaboration` 真实聚合；上下文页随发布上传并按 `source/page` 读取；CI 9 个 job |
| `50e9983` | 1·A 移除 `buildVerifyChecks` 自动 `matched`/自动理由；前后端强校验；`edit/pose` 统一命令通道；真实编辑器接入卡片；2 条 `fixme` 恢复为真实通过 |
| `90dc268` | 第二轮主控：`main.tsx` 按 `session.mode` 装配 Local/Cloud；真实闭环中发现并修复 6 个缺陷（见下）；DSH 侧栏显式可逆切换入口 |
| `bcbeaa3` | 发布 CLI 在 Worker 拒绝时带出结构化错误体 |

**真实闭环（`node scripts/chemex-e2e/real_closure.mjs`，38/38，退出码 0）**：真实本地服务（生产 `dist` + 真实 RDKit `/chem/*`）+ 真实 workerd（DO + R2，化学代理指向本地服务而非 stub）+ 真实 Chromium 三上下文 + 真实发布 CLI + 真实 HTTP/CLI 回流 + 真实导出。证据：`docs/chemex-v2/evidence/real-closure.json`。唯一非生产件是 8798 端口的本地 JWKS/Access JWT 签发器（离线无 Cloudflare 团队）。

**闭环中抓到并修复的真实缺陷**（单测/stub 都没暴露）：

1. `editorSlot.tsx` 把适配器方法解绑后传给粘贴钩子 → 真实首次粘贴崩溃（`reading 'chemistry'`）。
2. 结构保存从不填 `evidence_ids` → 真实服务端按契约拒绝（`field_state_violation`）。对话框新增证据多选（默认沿用参与者现有证据），无证据时客户端阻止保存；`source_crop_id` 不再冒充证据 id。
3. Ketcher 嵌套根在 React 提交阶段同步卸载 → 未捕获 `removeChild` NotFoundError（每个粘贴页 2 次）。改为提交后卸载，且粘贴候选直接 `setMolecule` 到已就绪画布，不再重挂对话框。
4. 发布 CLI 吞掉 Worker 的 400 错误体（只报 "Bad Request"）。现在原样带出。
5. 租约竞争：同主体刷新/卡片切换会**恢复同一 claim_id**，旧页面的"离开即释放"晚到会删掉新页面刚续期的租约 → 审核员莫名变只读。修复：服务端 `expires_at` 严格递增 + 释放请求 compare-and-release（`?expires_at=`，本地与 Worker 一致）；`useClaim` 改为按论文共享租约 + 引用计数；`CloudAdapter.releaseClaim` 只清理同论文、同到期的租约。
6. 项目级导出遇到 v2 原生摄取论文（无 V1 `legacy.run_id`）整体 409 `run_ambiguous`。改为派生确定 run id `v2-<paper_id>`。
7. 上下文面板默认打开第 1 页而发布包只含证据所指页 → 公网 404。默认打开当前反应证据页（本地同样受益）。

**当前门禁矩阵（全部真实执行，命令见 `00-decisions.md` D6；Node 24.21.0 / Python 3.12.14）**

| 套件 | 命令 | 结果 |
|---|---|---|
| V1 JS 契约+审核 | `node --test tests/contracts tests/review` | **105 passed / 0 skip** |
| V1 UI 单元 | `node --test "tests/ui/*.test.mjs"` | **39 passed / 0 skip**（38 + 切换入口用例） |
| V1 Python（分三进程） | `pytest tests/chemistry` / `tests/skill` / `tests/regression` | 41 + 22 + 80 = **143 passed / 0 skip** |
| **V1 合计** | | **287 passed / 0 failed / 0 skipped** |
| V2 契约 | `node --test tests/v2/contracts/wire.test.mjs` + `pytest tests/v2/contracts` | 29 + 22 = **51 passed** |
| DSH 桥 | `node --test tests/v2/dsh/*.test.mjs` | **25 passed** |
| 本地服务（分三进程） | `pytest apps/local/tests/w1_core` / `w2_depiction` / `w3_roundtrip` | 137 + 47 + 43 = **227 passed** |
| Clipboard | `pytest apps/clipboard/tests -m "not native"` | **88 passed**，4 native deselected |
| OCSR 非 model | `pytest apps/ocsr/tests -m "not model"` | **44 passed**，4 deselected |
| OCSR model | `pytest apps/ocsr/tests -m model -rs` | 1 passed，**3 skipped**（MolScribe 需 torch<2.0 + checkpoint） |
| Web 类型检查 | `pnpm -C apps/web exec tsc --noEmit` | **退出码 0** |
| Web 单元 | `pnpm -C apps/web exec vitest run` | **187 passed / 24 files** |
| Web 构建 | `pnpm -C apps/web run build` | **退出码 0**；首屏 `index-*.js` 378 kB，Ketcher/Indigo WASM 仍为按需 chunk |
| Playwright 真实 Chromium | `pnpm -C apps/web exec playwright test --workers=1` | **18 passed / 0 skipped / 0 fixme**（最终连续 2 次） |
| Cloud typecheck | `pnpm -C apps/cloud run typecheck` | **退出码 0** |
| Cloud 单测 | `pnpm -C apps/cloud run test` | **55 passed** |
| Wrangler workerd 冒烟 | `pnpm -C apps/cloud run smoke:workerd` | **23 passed / 0 failed** |
| Wrangler deploy dry-run | `pnpm -C apps/cloud exec wrangler deploy --dry-run` | **退出码 0**（191 KiB / gzip 42 KiB） |
| 真实端到端闭环 | `node scripts/chemex-e2e/real_closure.mjs` | **38 passed / 0 failed** |

**已观察到的偶发项（不隐瞒）**：Chromium 全量套件在**同一 shell 内紧跟 `vite build` 之后**启动时，`ketcher.spec.ts › Escape asks before discarding` 两次命中 Indigo `setMolecule` 30 s 未返回（单独跑、以及与 `w1_e2e` 一起跑均通过；最终全量连续 2 次 18/18）。CI 的 Chromium job 与构建 job 分离，且 `retries: 2`；若复现请先查 Indigo worker 冷启动耗时。

**环境阻塞项（显式 skipped / pending-manual，不计入通过总数）**：真实 MolScribe 推理（3 skipped）；真实 ChemDraw 剪贴板往返（4 deselected，`-m native` 需 `CHEMEX_NATIVE_CLIPBOARD_TESTS=1`）；真实 Cloudflare 线上部署与 Access 双人领单；Windows DSH 侧栏真机验收。启动命令与预期现象见 `docs/chemex-v2/local.md` §9。

**DSH 入口切换（V1 仍为默认，可逆）**：`window.__CHEMEX_WORKBENCH__='v2'` 或 `localStorage.setItem('chemdata.workbench','v2')` → `main` 槽注册 `chemdata-review-v2`（iframe 嵌入本地服务托管的生产工作台，默认 `http://127.0.0.1:8765/`，可用 `__CHEMEX_V2_URL__`/`chemdata.v2url` 覆盖），面板内有「Back to V1 workbench」；`client/client.js` 的 V1 `main` 注册（`PANEL_ID`）原样保留。

---

## 集成请求

> 需要修改别人写作用域的文件时，在这里追加一行：
> `- [W1-A] 需要 apps/web/src/main.tsx：注册 /reactions 路由`

（空）

## Wave 0 · 契约与脚手架

- [x] W0-A 契约落盘 —— JS 28/28、PY 22/22，V1 四 schema 字节未变（见 `status/W0-A.md`）
- [x] W0-B 构建脚手架 —— web build/test 4 绿、CLI 五子命令、V1 286 未退化（见 `status/W0-B.md`）

## Wave 1 · 本地核心闭环

- [x] W1-A 本地服务 —— 134 passed（workspace 日志/replay、V1 导入、claim/CAS/幂等、undo/pose、WS、PDF 裁图、16 个 REST 端点）；见 `status/W1-A.md`
- [x] W1-B 审核工作台 —— vitest 58/58、playwright e2e 8/8、build 通过；三档 600/768/900px 零横向溢出；见 `status/W1-B.md`
- [x] W1-C DSH 桥 —— inbox 投递 + V2→V1 兼容桥 + 已审导出，24/24；V1 三套计数不变；见 `status/W1-C.md`

### Wave 1 集成验收（Lead 实测）

| 验收项 | 证据 |
|---|---|
| CLI `import` → `export` 全链 | p05 导入 **6 条**、二次导入 `created:false / new_reaction_count:0`；`export ml-dataset` 产出 ZIP，manifest 逐文件 sha256 全部复算通过；`verified-sdf` 诚实返回 `unsupported` |
| `serve --watch` 真机 HTTP | `/api/v2/session`、`/health`、`/projects`（counts=papers1/reactions6/pending6）正确；`/` 返回 SPA（200，含 `#root`）；`/api/v2/nonexistent` 返回 **404 + application/json**（不是 HTML） |
| DSH 桥 → watcher → REST | 桥投递 15 687 B 包 → 服务自动导入 → `/projects` 见 6 条待审；`inbox/imported/` 同时保留原始包与记录 |
| 工作台接线 | `main.tsx` 渲染真实 `ChemexWorkbench`（317.74 kB / 101.12 kB gzip），不再是 W0-B 占位骨架 |

**集成中修掉的真实缺陷（Lead）**

1. `import_v1_package` 把导入记录写进 `inbox/` 顶层 → `--watch` 重启时把自己的记录当成待导包重导（12 条校验错误）。
   记录改为 `inbox/imported/<import_id>.import.json`，并加回归测试 `test_import_record_stays_out_of_the_inbound_inbox`。
2. CLI `EXPORT_FORMATS` 是 W0-B 的旧列表（jsonl/xlsx/rph/zip），与 3.2 冻结的 `ExportFormat` 不符 → `export --format jsonl` 报 `unknown export format`。已对齐契约六个值。
3. `main.tsx` 模块级 `LocalAdapter` 单例在构造时捕获 `fetch`，导致测试间串味；改为每次挂载构造。
4. `vite preview` 只监听 `[::1]` 导致 e2e webServer 180s 超时（W1-B 定位，Lead 修配置）。
5. `contracts/v2/api.ts` 未使用的 `Actor` 导入触发 `noUnusedLocals`（W1-B 定位，Lead 修）。
6. `benchmark/runs/smoke-fixture-w1c` 让 V1 报告回归从 143 掉到 141（见 00-decisions D7.1）。

**Wave 1 后完整计数**：V1 105 + 38 + 143 = **286**；V2 契约 29 + 22 = **51**；本地服务 **134**；Web 单元 **58**；Web e2e **8**；DSH 桥 **24**。

## Wave 2 · 绘图/编辑/剪贴板/OCSR

- [x] W2-A 绘图与对齐 —— 51 passed（47 W2-A + 4 V1 render）；原生坐标逐位不变、模板锚点偏差 0.0 Å、四次 90° 回转 ≤1e-9；`no_match/ambiguous/timed_out` 显式返回
- [x] W2-C 剪贴板 —— 88 passed / 4 native deselected；构造的 CDX/CDXML/MDLCT fixture 可用；原生桥因缺 pywin32/ChemDraw 显式 skip
- [x] W2-D OCSR —— 44 passed（非 model）+ 1 passed / 3 skipped（model）；粘贴与框选同一像素得到同一 `input_sha256`
- [ ] W2-B Ketcher —— 编辑器本体通过（143 单测 / e2e 11 passed），**但未接入产品页**，见下方出口项

### Wave 2 集成验收（Lead 实测）

| 门禁 | 结果 |
|---|---|
| `pytest apps/local/tests -q` | **181 passed** |
| `pytest apps/ocsr/tests -q -m "not model"` | **44 passed, 4 deselected** |
| `pytest apps/ocsr/tests -q -m model -rs` | 1 passed, **3 skipped**（molscribe 需 torch<2.0，本机 torch 2.15） |
| `pytest apps/clipboard/tests -q -m "not native"` | **88 passed, 4 deselected** |
| `pnpm -C apps/web exec tsc --noEmit` | 退出码 **0** |
| `pnpm -C apps/web run test` | **143 passed / 19 files** |
| `pnpm -C apps/web run test:e2e` | **11 passed, 2 skipped(fixme), 退出码 0** |
| `pnpm -C apps/web run build` | 退出码 0；首屏 317.71 kB / gzip 101.10 kB，无 Ketcher、无 Indigo WASM |
| V1 回归 | **105 + 38 + 143 = 286**，未退化 |

**集成中修掉的问题（Lead）**

1. W1-A 的 `test_render_alignment_is_unsupported` 断言 `alignment→501` 已过时；W2-A 的真实渲染器返回
   `200 + no_match`。同时 `test_render_returns_theme_neutral_svg` 原断言 `alignment=="native"` 是**旧桩在撒谎**——
   该 fixture 只有 SMILES、`molblock_v3000: None`，诚实答案是 `generated`。两条测试已按真实语义改写。
2. W2-B/W2-C 的路由用「各自提供 `register_*_routes`、Lead 在 `api/routes.py` 加一行」的方式接线，避免同文件写冲突。
3. `@types/node` + `tsconfig.types:["node"]` + `ketcherRequireShim` 类型窄化，三处一起才让 `tsc --noEmit` 归零。
4. Ketcher 的 18.95 MB Indigo WASM 与 ~40 MB 临时构建产物全部改为生成物：加忽略规则、清理、并把
   `stage-ketcher.mjs` 挂到 `prebuild`/`prepreview`。

### Wave 2 出口项（必须在 Wave 3 之前或同时解决）

1. **Ketcher 接入产品页**：`AuditDeck` 的 `WriteIntent` 只有 `verify|flag|reject|undo`，**没有「结构编辑」intent**，
   所以 `EditorSlotContext` 拿不到写入通道，`main.tsx` 无法传一个能保存的编辑器槽。
   需要：`DeckIntent` 增 `edit` 变体 → `submitIntent` 支持 → `EditorSlotContext` 带 `submitEdit` → `main.tsx` 传槽，
   然后**重新验证首屏仍不含 Indigo WASM**。
2. 上述接线补齐后，把 `ketcher.spec.ts` 里 2 条 `test.fixme` 恢复为正常测试（根因是测试用「已存结构」冒充「改动」）。

**Wave 2 后完整计数**：V1 286；V2 契约 51；本地服务 181；OCSR 44(+1/3 skip)；剪贴板 88；Web 单元 143；Web e2e 11(+2 fixme)。

## Wave 3 · 公网与回流

- [x] W3-A 云端状态 —— **48 passed**；`wrangler dev --local` 下 workerd 真跑（18/18 冒烟，含 R2 字节回读、Access 形状 JWT 验签、502 代理降级），`wrangler deploy --dry-run` 退出 0；见 `status/W3-A.md`
- [x] W3-B 云端 UI —— Web 单测 **176 passed / 24 files**、e2e **15 passed + 2 skip(fixme)**；`CloudAdapter` 17 个方法委托 `LocalAdapter`（零路径复制）；租约/409/WS 重连/补丁下载均有断言；见 `status/W3-B.md`
- [x] W3-C 发布与回流 —— **30 passed**（整链 1 条）；本地服务 181→**211**；`publish → 两人审核 → 导出补丁 → 本地回流 → RPH/ML/SDF 导出` 整链跑通；见 `status/W3-C.md`

### Wave 3 集成验收（Lead 实测）

| 层 | 命令 | 结果 |
|---|---|---|
| 本地服务 | `pytest apps/local/tests -q` | **211 passed** |
| OCSR | `pytest apps/ocsr/tests -q -m "not model"` | 44 passed, 4 deselected |
| 剪贴板 | `pytest apps/clipboard/tests -q -m "not native"` | 88 passed, 4 deselected |
| 云端 | `pnpm -C apps/cloud run test` | **48 passed** |
| V2 契约 | `node --test tests/v2/contracts/wire.test.mjs` / `pytest tests/v2/contracts` | 29 / 22 passed |
| DSH 桥 | `node --test tests/v2/dsh/*.test.mjs` | 24 passed |
| V1 回归 | 105 / 38 / 143 | **286 passed，0 失败，未退化** |
| Web | `pnpm -C apps/web run test` / `run build` / `run test:e2e` | 见下 |

**Lead 拍板**：`paper_snapshot_sha256` 统一用 **JCS 口径** `sha256Hex(canonicalJson(paper))`（记入 `00-decisions.md` D5.1）。
W0-A 的 `patch-conflict.json` 保留旧字节摘要，因它只作「基线不符必须被拒」的负例，取值不参与正向断言。

**Lead 接线**：`chemex-local publish`（`--dry-run/--paper/--publication`）与 `chemex-local apply-patch`
（`--dry-run/--project/--paper`）已从「not_implemented」接到 `publication.publish` / `publication.patch`，
`publish --dry-run` 在真实 workspace 上产出完整发布清单与 `commit_sha256`。

### Wave 3 出口项（不谎报，交部署/后续阶段）

1. **未对真实 Cloudflare 部署**：无账号凭据（D2）。真实 Access team JWT、线上 R2/DO 属部署阶段人工验收；
   `wrangler deploy --dry-run` 已过。
2. **公网 UI 未接进产品页**：`main.tsx` 仍用 `LocalAdapter`。`CloudWorkbench` 与 `CloudAdapter` 已就绪且有
   176 条单测 + 4 条 e2e 覆盖，但接线需要一个模式开关，且 W3-B 的公网后端目前是**契约级 stub**。
3. **`DeckIntent` 仍无 `edit` 变体**（Wave 2 出口项 #1 未消）：云端结构写入暂由
   `collaboration/cloudEditorSlot.tsx` 绕过 `dispatchCommand` 提供，尚未并入单一写入通道。
4. **云端两处契约缺口**：`GET P/papers/{paper_id}/patch` 纸级路由未注册（只有反应级）；
   `GET /projects/{id}/collaboration` 聚合端点缺失（UI 显式降级为 `aggregate unavailable`，不造假）。
5. **本地 `POST R/patch/import` 仍是 W1-A 的简化实现**，与 `publication.patch.apply_patch` 的基线口径不一致；
   权威回流路径是 CLI `apply-patch` / `scripts/chemex-release`。已在 `status/W3-C.md` §7 记录。
6. 上下文页在公网恒 404（v2 媒体模型无页槽位），UI 已优雅降级。
7. **人工验收项**：DSH Desktop 右侧 Browser 实测、ChemDraw 往返、真实 MolScribe 模型、真实 Cloudflare 双人协同。

---

## 交付总览（Wave 3 时点的历史快照 —— 当前数字以上方「V0.2.0 候选版」矩阵为准）

> 下方各波次计数是当时的真实输出，保留作审计轨迹。它们与当前值的差异全部来自本次集成修复新增的用例
> （V1 UI 38→39；本地 211→227；Web 176→187；Web e2e 15+2 fixme→18/0/0；Cloud 48→55；DSH 24→25），没有删除或弱化任何断言。

| 层 | 测试计数 |
|---|---|
| V1 回归（不得退化） | 105 + 38 + 143 = **286** |
| V2 契约（JS + PY） | 29 + 22 = **51** |
| 本地服务 | **211** |
| 云端状态机 | **48** |
| OCSR | 44 + (1 model passed / 3 skipped) |
| 剪贴板 | 88 + 4 native deselected |
| DSH 桥 | **24** |
| Web 单元 | **176**（24 files） |
| Web e2e | **15 passed + 2 fixme** |
| **合计（不含 skip/deselect）** | **约 826 项自动化断言** |

### 环境阻塞项汇总（全部显式记录，无静默通过）

| 项 | 阻塞原因 | 记录位置 |
|---|---|---|
| MolScribe 真实推理 | `molscribe` 要求 `torch<2.0`，本机 torch 2.15.0+cpu；checkpoint 未下载（摘要已固定） | `status/W2-D.md` |
| Windows 原生剪贴板 | 无 pywin32、无 ChemDraw | `status/W2-C.md` |
| 真实 ChemDraw 往返验收 | 同上 | `status/W2-C.md` |
| Cloudflare 真实部署 | 无账号凭据 | `status/W3-A.md` |
| DSH Desktop 侧栏实测 | 无桌面交互 | `docs/chemex-v2/local.md` §7 |
| Ketcher 接入产品页 | ~~`DeckIntent` 缺 `edit` 变体~~ **已解决**（`50e9983`：`edit/pose` 统一命令通道，本地与云端均接真实卡片） | `status/W2-B.md` §3 |

## V1 基线锁定值（Lead 实测 2026-12-02，候选版，代码提交 `bcbeaa3`）

| 套件 | 命令 | 基线 |
|---|---|---|
| JS 契约+审核 | `node --test tests/contracts tests/review` | 105 pass |
| UI 单元 | `node --test "tests/ui/*.test.mjs"` | 39 pass（原 38 + 1 条 V0.2.0 切换入口用例） |
| Python | `python -m pytest tests/chemistry tests/skill tests/regression -q`（按约束分三进程独立运行） | 143 pass |
| **合计** | | **287 pass / 0 fail / 0 skip**（不得退化；CI 同时断言 287/0 与公开克隆 268/19） |
