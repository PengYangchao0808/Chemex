# ChemEx v0.2.0 · 本地启动与联调（DSH Desktop）

本文是 **W1-C** 交付的本地启动手册：workspace 目录结构、本地服务（8765）、Web 开发服务器（5173）、
inbox 投递约定、导出命令，以及 DSH Desktop 右侧 Browser 的打开方式。
环境事实（Node 24 / pnpm 11 / Python 3.12、无 npm）见 `docs/chemex-v2/00-decisions.md` D2。

> **人工验收项**：**DSH Desktop 侧栏（右侧 Browser 内嵌 ChemEx）的实测属人工验收项**。
> 自动化测试无法驱动桌面侧栏，本文件只提供启动脚本、URL 约定与逐步操作说明；
> 三层菜单、全屏切换、左侧 Agent 投递后右侧原地更新必须在 Windows DSH Desktop 里人工确认。

## 1. 可执行解释器（PATH 里没有，必须用绝对路径）

```powershell
$NODE='C:\Users\彭扬超\.dsh\dsh-runtimes\dsh-primary-runtime\dependencies\node\bin\node.exe'
$PNPM='C:\Users\彭扬超\.dsh\dsh-runtimes\dsh-primary-runtime\dependencies\pnpm\bin\pnpm.mjs'
$PY='C:\Users\彭扬超\.dsh\dsh-runtimes\dsh-primary-runtime\dependencies\python\python.exe'
cd 'E:\Calculations\AI4S_ML_Studys\Phobol\dsh-plugin-chemdata'
```

`pnpm run <script>` 走 shell，壳里找不到 `node`，所以**跑 pnpm 前必须先把 node 目录塞进 PATH**：

```powershell
$env:PATH = 'C:\Users\彭扬超\.dsh\dsh-runtimes\dsh-primary-runtime\dependencies\node\bin;' + $env:PATH
& $NODE $PNPM -C apps/web run dev
```

## 2. workspace 目录结构

服务与 DSH Host 工具共用同一个 workspace 根（默认 `./workspace`，可用 `--workspace` 覆盖）：

```text
<workspace>/
  projects/<project_id>/
    project.json
    papers/<paper_id>/
      paper.json                 # L3 读模型（论文/反应投影）
      reactions.json
      review_log.jsonl           # 追加式审核日志（撕裂末行按长度+哈希恢复）
      source/<sha256>.pdf        # 原始文献/附件
      crops/<sha256>.png         # 证据裁图
      baseline/<sha256>.review-package.json   # 导入时的逐字节基线归档
      inbox/<import_id>.json     # DSH Host 投递入口（见 §4）
  exports/                       # 所有导出产物（服务端只会写这里）
    <paper_id>/<run_id>/r<rev>/
    v2/<paper_id>/<run_id>/      # v2→v1 投影（review-package.json + sidecar.json + manifest.json）
```

初始化：第一次 `serve` 或第一次投递时按需 `mkdir -p`；同一 project/paper 的写入由本地服务单进程 writer
串行化（`apps/local/chemex_local/workspace/store.py`）。

## 3. 启动本地服务（8765）

只需装一次（`apps/local` 是独立 Python 包，带 `dev` extras）：

```powershell
& $PY -m pip install -e "apps/local[dev]"
& $PY -m chemex_local --version
```

启动：

```powershell
& $PY -m chemex_local serve --workspace .\workspace --host 127.0.0.1 --port 8765 --log-level info
```

自检：

```powershell
Invoke-RestMethod http://127.0.0.1:8765/api/v2/health
Invoke-RestMethod http://127.0.0.1:8765/api/v2/session
```

- `GET /api/v2/session`、`GET /api/v2/health`、`/api/v2/docs` 在本波可用。
- workspace 层（`chemex_local.workspace`）由 W1-A 提供；若尚未落地，`create_app()` 会**显式降级**
  （`app.state.features.workspace = false` 并给出原因），不会假装成功。当前状态以
  `docs/chemex-v2/status/W1-A.md` 为准。

## 4. Web 开发服务器（5173）

```powershell
$env:PATH = 'C:\Users\彭扬超\.dsh\dsh-runtimes\dsh-primary-runtime\dependencies\node\bin;' + $env:PATH
& $NODE $PNPM -C apps/web run dev      # http://127.0.0.1:5173
```

`vite.config.ts` 已把 `/api`、`/ws` 同源代理到 `127.0.0.1:8765`（`ws: true`），所以开发时只开 5173 也能调到
本地 API。产物模式（侧栏推荐）：

```powershell
& $NODE $PNPM -C apps/web run build     # 先 tsc --noEmit，再 vite build → apps/web/dist
```

`dist/` 存在时，8765 的 `/` 直接托管审核工作台（`StaticFiles(html=True)`，API 优先）。

## 5. inbox 投递约定

- 路径：`<workspace>/projects/<project_id>/papers/<paper_id>/inbox/<import_id>.json`
- `import_id = sha256("<project_id>|<paper_id>|<run_id>|<package_sha256>")` 前 **32 hex**，纯确定性；
  Python 侧（W1-A `workspace/import_v1.py`）与 Node 侧（`src/chemex-v2/queue.js`）算出同一个 id。
- 投递顺序：**先用 frozen V1 契约校验**（`contracts/review-package.schema.json`）→ 算文件字节 sha256 →
  写 `.<import_id>.tmp` → `fs.renameSync` 到 `<import_id>.json`。
  校验失败**不落盘**（连 `projects/` 都不创建）；watcher 只认最终 `.json`，点文件是未提交的半成品。
- 幂等：目标已存在且字节 sha256 相同 → `state: "identical"`，不覆盖、零新增；同 id 不同字节 → 报错，不静默覆盖。
- 谁来投递：DSH Host 工具 `chemdata_import`（校验并入库后自动投递）或 `src/chemex-v2/queue.js#enqueueReviewPackage`
  （`chemdata_project_export` 只写 `exports/`，不碰 inbox）。

## 6. 导出命令

DSH Host 工具（推荐，返回结构化 JSON，manifest 里的 sha256 从磁盘回读校验）：

| 工具 | 用途 |
|---|---|
| `chemdata_export` | V1 既有格式导出（`review-package` / `experiments` / `ml-dataset` / `rph` / `xlsx`），写 `<workspace>/exports/**` + `manifest.json` |
| `chemdata_export_reviewed` | 同上，但支持 `verifiedOnly: true`（只导出 `human_confirmed` 记录，输出到 `r<rev>-verified/`），并额外写 `reviewed-export.json`（含每个文件的真实 sha256、sidecar 摘要、过滤计数） |
| `chemdata_project_export` | V2 `Paper`/`Reaction` JSON → 契约合法的 V1 `ReviewPackage` + `sidecar.json` + `manifest.json` |

示例（在 DSH 左侧 Agent 里直接调用）：

```text
chemdata_project_export(paperFile="contracts/v2/fixtures/p05.paper.json",
                        reactionsFile="contracts/v2/fixtures/p05.reactions.json",
                        outDir="bridge/p05")            # → <workspace>/exports/bridge/p05/
chemdata_export_reviewed(runId="B02-p05-r1", format="ml-dataset", verifiedOnly=true)
```

`chemex-local import/export/publish/apply-patch` 子命令目前仍是**显式的 `not_implemented`（退出码 2）**，
不会假装成功；`import`/`export` 的服务端实现由 W1-A / W3-C 在后续波次填入。本波本地闭环走
「`chemdata_import` 投递 inbox → 本地服务导入 → Web 审核 → `chemdata_export_reviewed` 导出」。

## 7. DSH Desktop 右侧 Browser 打开（人工验收项）

1. 先起本地服务（§3）；要成品界面就先 `pnpm -C apps/web run build`（§4），否则 8765 只有 API。
2. DSH Desktop 窗口内打开右侧 Browser：Windows 默认快捷键 **`Ctrl+T`**（若被占用，用右侧栏的
   「Browser / 浏览器」按钮）。**快捷键与侧栏实测属人工验收项**。
3. 地址栏输入 `http://127.0.0.1:8765`（成品）或 `http://127.0.0.1:5173`（开发）。
4. 左侧 Agent 投递一包（`chemdata_import`），右侧工作台应在不刷新的情况下原地更新对应卡片
   （WS 只广播已提交变动）。
5. 三层菜单（项目 → 论文 → 反应）与全屏切换各点一遍。

**人工验收清单（必须由人在 Windows DSH Desktop 上确认）**

- [ ] 右侧 Browser 能打开 `http://127.0.0.1:8765`，`/api/v2/health` 返回 `ok`
- [ ] 左侧 Agent 投递 `p05` 后，右侧原卡原位更新（不整页刷新、不丢滚动位置）
- [ ] 三层菜单导航与返回位置保持可用
- [ ] 全屏切换可用，退出全屏后仍可继续审核
- [ ] 键盘决策（`D/→` 通过、`A/←` 异常、`W/↑` 跳过、`J/K` 浏览、`Ctrl+Z` 撤回）与按钮提交同一命令
- [ ] 人工确认只在 Web 侧提交（Agent 工具无法把记录改成 `human_confirmed`，会返回 `human_only_action`）

## 8. 常见问题

- **`pnpm run` 报找不到 node**：忘了按 §1 把 node 目录塞进 PATH。
- **8765 的 `/` 返回 404**：`apps/web/dist` 不存在，先 `pnpm -C apps/web run build`。
- **投递成功但服务里看不到**：检查 `inbox/` 里的文件是否为非点文件、`import_id` 是否与
  `sha256(project|paper|run|package_sha256)[:32]` 一致；本地服务未接入 workspace 层时
  `/api/v2/session` 会给出 `features.workspace=false` 及原因。
- **重复投递留下多份文件**：不该发生——同字节重投是 `identical`（零新增）；出现多份说明字节变了
  （内容变化会得到新的 `import_id`，这是设计行为，不是幂等失败）。
