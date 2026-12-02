# ChemEx v0.2.0 — 冻结决策书（主控，唯一规范源）

本文件由 Task Lead 维护，是 v0.2.0 实施期间**所有子 Agent 的强制约定**。与任务书冲突时以本文件为准。

- 基线提交：`245e3c5dcdc2aec03cc108e237d094028274c6ab`（`main`）
- 工作分支：`feat/v0.2.0`
- 仓库根：`E:\Calculations\AI4S_ML_Studys\Phobol\dsh-plugin-chemdata`
- 决策状态：**已冻结**，变更需 Lead 在本文追加 `## 变更记录` 条目。

## D1 · 工程策略

在 `main` 上**增量重构**。V1 资产按任务书第 1 节矩阵处置：

| 类别 | 处置 |
|---|---|
| ChemData 提取 Skill、11 个 `chemdata_*` Host Tools、V1 输入契约、下游导出器 | **保留** |
| 人工审核入口 | **迁到独立 Web 应用**（`apps/web`），走 `/api/v2` |
| `src/rpc.js` + `client/client.js` 的 DSH 面板 | 保留 `client/client.js` 作为**行为与回归基准**；默认 `main` slot 挂载在 DSH 联调验收后切走 |

根目录继续作为 DSH bundle：`index.js`、`package.json`、`cordis.patch.yml` 的加载链**不得破坏**。
根 `package.json` **零 npm 依赖**必须保持（V1 契约测试会检查）。

## D2 · 环境事实（与任务书的偏差，已裁可）

| 项 | 任务书要求 | 本机实际 | 处置 |
|---|---|---|---|
| Node | 22 | **24.21.0**（DSH 运行时自带） | 采用 24，`engines.node` 写 `>=22`。Node 24 原生类型剥离，`node --test` 可直接跑 `.mjs` 导入 `.ts` |
| 包管理器 | npm | **无 npm 二进制**；pnpm 11.28.5 可用 | `apps/web`、`apps/cloud` 一律用 **pnpm**。任务书里的 `npm --prefix X` 一律改写为 `pnpm -C X`（等价语义） |
| Python | 3.11 | **3.12.14**（DSH 运行时自带，含 RDKit / FastAPI / pydantic / torch-cpu） | 采用 3.12。`apps/local` 以 `pyproject.toml` 声明 `requires-python = ">=3.11"` |
| PDF 光栅化 | `pypdfium2` | 已装 | 固定使用 `pypdfium2` |
| MolScribe / torch 模型 | 真实推理部署 | torch 在，**checkpoint 不可获取** | 实现 provider 适配层 + 确定性 stub，真实模型测试 `skip` 并写明原因（沿用仓库既有 blocked 惯例） |
| ChemDraw / pywin32 | 真实双向剪贴板 | **无 ChemDraw、无 pywin32** | 实现桥接模块 + 字节 fixture 契约，`-m native` 测试 `skip` 并写明原因 |
| Cloudflare 账号 | Worker / DO / R2 / Access | **无凭据** | 用 `wrangler` 本地运行时（miniflare/workerd）建可测状态机；真实部署记为 blocked |
| DSH Desktop 右侧 Browser 实测 | 必须 | 无桌面交互 | 记录为**人工验收项**，代码侧提供启动脚本与 URL 约定 |

### 可执行解释器绝对路径（子 Agent 必须使用，PATH 里没有）

```
NODE = C:\Users\彭扬超\.dsh\dsh-runtimes\dsh-primary-runtime\dependencies\node\bin\node.exe
PNPM = C:\Users\彭扬超\.dsh\dsh-runtimes\dsh-primary-runtime\dependencies\pnpm\bin\pnpm.mjs
PY   = C:\Users\彭扬超\.dsh\dsh-runtimes\dsh-primary-runtime\dependencies\python\python.exe
```

调用形式：`& $NODE $PNPM ...` / `& $PY -m pytest ...`。**不要**假设 `node`/`npm`/`pytest` 在 PATH。
Python 脚本入口 `*-scripts` 不在 PATH，一律 `& $PY -m ...`。

**关键坑（Lead 实测）**：`pnpm run <script>` 会走 shell 执行 `package.json` 里的命令（如 `tsc --noEmit && vite build`），
而 shell 里找不到 `node`。所以**跑任何 `pnpm run` 之前必须先把 node 目录塞进 PATH**：

```powershell
$env:PATH = 'C:\Users\彭扬超\.dsh\dsh-runtimes\dsh-primary-runtime\dependencies\node\bin;' + $env:PATH
```

另：pnpm 11 的 `onlyBuiltDependencies` 只认 `apps/*/pnpm-workspace.yaml`，`package.json` 的 `pnpm` 字段被忽略；
本机用 `pnpm install --ignore-scripts` 安装（esbuild 的平台二进制走 optional dep，不需要 postinstall）。
`apps/web/pnpm-workspace.yaml` 已设 `verifyDepsBeforeRun: false`，避免 `pnpm run` 触发二次安装失败。

## D3 · 目录与所有权（写作用域互斥）

新增路径一律相对仓库根：

```
contracts/v2/**                     W0-A
tests/v2/contracts/**               W0-A
apps/web/{package.json,...}         W0-B（仅根配置文件，见任务书）
apps/web/src/{main.tsx,mount.tsx}   W0-B
apps/local/{pyproject.toml,dev.lock} W0-B
apps/local/chemex_local/{__init__,__main__,app}.py W0-B
apps/cloud/{package.json,package-lock.json,wrangler.jsonc} W0-B   → 实际用 pnpm-lock.yaml
.github/workflows/chemex-ci.yml     W0-B
apps/local/chemex_local/{workspace,api,watch,document,review}/** W1-A
apps/local/tests/w1_core/**         W1-A
apps/web/src/{shell,catalog,deck,evidence,adapters/local}/**     W1-B
apps/web/tests/{w1_ui,w1_e2e}/**    W1-B
src/{index.js,tools.js} src/chemex-v2/** tests/v2/dsh/** docs/chemex-v2/local.md W1-C
skills/chemdata/scripts/render.py apps/local/chemex_local/depiction/** apps/web/src/depiction/** apps/local/tests/w2_depiction/** W2-A
apps/web/src/editor/** apps/web/scripts/stage-ketcher.mjs apps/web/tests/{w2_editor,w2_editor_e2e}/** W2-B
apps/clipboard/** apps/local/chemex_local/clipboard/** apps/web/src/clipboard/** W2-C
apps/ocsr/** apps/local/chemex_local/ocsr/** apps/web/src/ocsr/** skills/chemdata/scripts/ocsr.py W2-D
apps/cloud/{src,migrations,tests}/** W3-A
apps/web/src/{adapters/cloud,collaboration}/** apps/web/tests/w3_cloud_e2e/** W3-B
apps/local/chemex_local/publication/** apps/local/tests/w3_roundtrip/** scripts/chemex-release/** docs/chemex-v2/publish.md W3-C
docs/chemex-v2/00-decisions.md docs/chemex-v2/STATUS.md   Lead（本文件）
```

**跨作用域修改规则**：需要改别人作用域的文件时，**不要直接改**。在 `docs/chemex-v2/STATUS.md` 的
`## 集成请求` 段落追加一条 `- [Wx-Y] 需要 <path>：<理由>`，由 Lead 在波次集成时统一处理。

## D4 · 契约落盘方式（W0-A 必须遵守）

- `contracts/v2/model.ts`、`contracts/v2/api.ts`：**类型与常量来源**，必须是 **type-only + 纯常量**，
  不使用 `enum`、不使用参数属性、不使用 `namespace` —— 保证 Node 24 类型剥离可直接 import。
- 运行时校验器放 **`contracts/v2/runtime.mjs`**（纯 ESM，零依赖），`model.ts`/`api.ts` 不得含运行时逻辑分支。
- `contracts/v2/schema-manifest.json` 列出每个 schema 文件与 sha256。
- 每个端点请求/响应 JSON Schema Draft 2020-12，放 `contracts/v2/schemas/`。
- **V1 三个 schema 字节不得改动**：`contracts/task-spec.schema.json`、`contracts/review-package.schema.json`、
  `contracts/review-event.schema.json`。`skills/chemdata/schemas/review-package.schema.json` 同样字节不变。
- 禁止给 V1 schema 加 `additionalProperties`，V2 独立命名空间。

## D5 · ID、编码与哈希（W0-A 冻结，全队共用）

- `reaction_id` 由输入元组 `(project_id, paper_id, run_id, experiment_id)` 确定性生成；
  编解码函数名固定 `encodeReactionId` / `decodeReactionId`，放在 `contracts/v2/runtime.mjs`。
- 规范化哈希用 **RFC 8785 (JCS)**：函数名 `canonicalJson` / `sha256Hex` / `journalLineHash`。
- 日志链：`line_sha256 = sha256(canonicalJson({...body, previous_sha256}))`，首行 `previous_sha256 = null`。
- JS 与 Python **必须对同一黄金样例产出同一摘要**；Python 侧实现放
  `apps/local/chemex_local/jcs.py`，被 W1-A 使用，W0-A 提供黄金样例并断言跨语言一致。

### D5.1 · `paper_snapshot_sha256` 的唯一口径（W3-A/W3-C 分歧裁定）

W3-C 报告 §7.3 提出：W0-A 的冻结夹具 `patch-conflict.json` 用的是
`p05.reactions.json` **文件字节**摘要，而 W3-A 的云端 `commit` 用 **`sha256Hex(canonicalJson(paper))`**（RFC 8785 JCS）。
两者在真实回流时会对不上。**裁定：以 W3-A 的 JCS 口径为准。**

```
paper_snapshot_sha256 = sha256Hex(canonicalJson(paper))     // JCS，不是原始文本哈希
patch.baseline 校验与 publications/<id>/snapshot 均用这个值
```

理由：① 内容寻址必须与平台无关，文件字节摘要会被 CRLF/格式化改动打翻（参见 D5 与 `.gitattributes` 里基线副本的处理）；
② 云端是发布的权威方，本地回流必须接受云端的基线值；③ JCS 已在两语言实现并被 29+22 条契约测试钉住。

**遗留**：`contracts/v2/fixtures/patch-conflict.json` 的 `paper_snapshot_sha256` 仍是旧的字节摘要。
它只作为**负例**（基线不符必须被拒）使用，取值本身不参与正向断言，故不修改；
但任何**正向** Patch 夹具都必须用 JCS(Paper)。W3-C 的实现已在两侧按 JCS 对齐。

## D6 · 测试命令矩阵（本机可执行的真实命令）

```powershell
$NODE='C:\Users\彭扬超\.dsh\dsh-runtimes\dsh-primary-runtime\dependencies\node\bin\node.exe'
$PNPM='C:\Users\彭扬超\.dsh\dsh-runtimes\dsh-primary-runtime\dependencies\pnpm\bin\pnpm.mjs'
$PY='C:\Users\彭扬超\.dsh\dsh-runtimes\dsh-primary-runtime\dependencies\python\python.exe'
```

| 门禁 | 命令 |
|---|---|
| V1 JS 契约+审核（105） | `& $NODE --test tests/contracts tests/review` |
| V1 UI 单元（38） | `& $NODE --test "tests/ui/*.test.mjs"` |
| V1 Python（143） | `& $PY -m pytest tests/chemistry tests/skill tests/regression -q` |
| V2 契约 | `& $NODE --test tests/v2/contracts/wire.test.mjs` + `& $PY -m pytest tests/v2/contracts -q` |
| Web 单元 | `& $NODE $PNPM -C apps/web run test` |
| Web e2e | `& $NODE $PNPM -C apps/web run test:e2e` |
| 本地服务 | `& $PY -m pytest apps/local/tests -q` |
| 云端 | `& $NODE $PNPM -C apps/cloud run test` |

**V1 基线锁定值**：105 + 39 + 143 = **287 passed, 0 failed, 0 skipped**（Lead 已实测，候选版，代码提交 `bcbeaa3`；
UI 由 38 增至 39，新增的一条是 `client/client.js` 的 V0.2.0 显式切换入口用例，原 38 条断言未改）。
任何波次结束后 V1 三条命令必须仍为此值或更多，且**不得修改 V1 测试断言**。

## D7 · 完成定义（每波）

1. 本任务书列出的门禁命令**真实跑通**，Lead 复核。
2. 新增/修改文件全部落在本任务写作用域内（越界需走 `## 集成请求`）。
3. 环境阻塞项**必须**用显式 skip + 精确原因记录，禁止静默通过、禁止假数据兜底。
4. 交付 `docs/chemex-v2/STATUS.md` 追加一段：做了什么、跑通的命令与计数、阻塞项、下一步。
5. 不留 TODO 占位实现、不留不可达代码。

### D7.1 · 跑 benchmark 会打碎 V1 回归（Lead 实测的坑）

`tests/regression/test_reports.py` 会扫描 `benchmark/runs/*` 与 `benchmark/reports/*`，并断言
「已提交的报告 == 现在重新生成的结果」。因此**在本地多跑一次 `benchmark/run.py`（尤其用新的
`--run-id`）就会让 V1 的 143 变成 141**。`benchmark/runs/*` 被 gitignore，所以这不是提交内容的问题，
是本地状态的污染。

纪律：任何任务在**最后**跑 benchmark 门禁时，必须

1. 用 `--resume` 复用已有 run，或
2. 跑完把新建的 `benchmark/runs/<新 run-id>` 删掉，或
3. 重新生成 `benchmark/reports/*` 并接受报告改动（会改 V1 已提交产物，不推荐）。

并在自己的报告里写明用了哪种。Lead 复核时一律重跑 `pytest tests/chemistry tests/skill tests/regression -q`
确认回到 **143**。

## D8 · 代码约定

- Node 侧 ESM（`.mjs`/`.js` 均 `type: module` 继承根 `package.json`）。浏览器侧 TSX。
- **根 `package.json` 不得新增 `dependencies`/`devDependencies`**。前端依赖只进 `apps/web/package.json`。
- 数据一律 JSON UTF-8 无 BOM，行尾 `\n`。原子写：临时文件 + `fs.rename`。
- 时间戳一律 RFC 3339 UTC（`2026-12-01T00:00:00Z`）。
- 中文文档用中文；代码标识符、日志、注释用英文。
- 不引入新的全局状态；每个可测单元显式注入依赖（沿用 V1 `createStore`/`createReview` 风格）。

## 变更记录

| 日期 | 变更 | 理由 |
|---|---|---|
| 2026-12-01 | 初版冻结 | 基线实测 286 绿；环境偏差见 D2 |
| 2026-12-02 | V1 基线 286 → 287（UI 38 → 39） | 候选版新增 `client/client.js` 的 V0.2.0 显式切换入口及其用例；V1 `main` 注册原样保留，无断言改动 |
| 2026-12-02 | 租约释放改为 compare-and-release（`DELETE .../claim/{id}?expires_at=`，可选参数） | 同主体刷新/卡片切换恢复同一 claim_id，旧页面晚到的"离开即释放"会删掉新页面租约；本地与 Worker 同步实现，`expires_at` 严格递增 |
