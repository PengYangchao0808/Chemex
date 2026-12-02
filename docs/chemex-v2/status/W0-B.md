# W0-B · 构建脚手架、CLI 入口与 CI —— 状态报告

**任务**：`task-2`。**执行**：原派 Build-Agent 写完了 `apps/web` 与 `apps/local` 后在
最后三个文件前崩溃；Lead 接手补齐 `apps/cloud`、CI、`dev.lock`，修掉装配与构建问题并跑完全部门禁。
**结论：门禁全绿，已验收。**

## 1. 产物清单

| 路径 | 内容 |
|---|---|
| `apps/web/package.json` | React 18 + TS + Vite 7 + Vitest 4 + Motion 12 + Playwright |
| `apps/web/vite.config.ts` | 5173 严格端口；`/api`、`/ws` 同源代理到 `127.0.0.1:8765`（`ws:true`）；vitest jsdom |
| `apps/web/pnpm-workspace.yaml` | pnpm 11 设置：`onlyBuiltDependencies:[esbuild]`、`verifyDepsBeforeRun:false` |
| `apps/web/tsconfig.json` | strict + `noUncheckedIndexedAccess` |
| `apps/web/index.html`、`src/main.tsx`、`src/mount.tsx` | 独立页入口 + 宿主嵌入 `mountChemex()`/`unmountChemex()` |
| `apps/web/tests/{setup.ts,smoke.test.tsx}` | jsdom 冒烟（4 条） |
| `apps/local/pyproject.toml` | `chemex-local` 0.2.0，`requires-python>=3.11`，console script，dev extras |
| `apps/local/dev.lock` | 本机真实版本锁（见下） |
| `apps/local/chemex_local/{__init__,__main__,app}.py` | `create_app()` + 5 子命令 CLI + `/api/v2/session`、`/api/v2/health`、静态托管 |
| `apps/cloud/package.json` | wrangler 4 + vitest + typescript |
| `apps/cloud/wrangler.jsonc` | 静态资产(`run_worker_first:["/api/*"]`) + `PaperReviewObject` DO + R2 + vars |
| `.github/workflows/chemex-ci.yml` | 5 个独立 job |

## 2. 版本锁（实测）

| 类别 | 版本 |
|---|---|
| Node / pnpm / Python | 24.21.0 / 11.28.5 / 3.12.14 |
| npm | **不存在**（本机唯一包管理器是 pnpm） |
| react / react-dom | 18.3.1 |
| typescript / vite / vitest | 5.9.3 / 7.3.8 / 4.1.12 |
| motion / jsdom / @playwright/test | 12.43.0 / 30.1.3 / 1.65.2 |
| fastapi / uvicorn / watchfiles | 0.141.1 / 0.55.0 / 1.3.0 |
| pypdfium2 / pydantic / rdkit | 5.15.2 / 2.13.4 / 2026.3.3 |
| wrangler | 4.169.1 |

## 3. 门禁（真实输出）

| 门禁 | 结果 |
|---|---|
| `pnpm -C apps/web install` | ✅ 退出 0（212 包） |
| `pnpm -C apps/web run build` | ✅ `tsc --noEmit` 通过；`dist/assets/index-*.js` 145.27 kB / gzip 47.34 kB |
| `pnpm -C apps/web run test` | ✅ **4 passed**（1 文件） |
| `pip install -e "apps/local[dev]"` | ✅ 成功（先 `--no-deps` 报缺 `annotated_types`，改带依赖安装通过） |
| `python -m chemex_local --help` | ✅ 列出 `serve, import, publish, apply-patch, export` 五子命令 |
| Playwright chromium | ✅ **已下载**（`%LOCALAPPDATA%\ms-playwright\chromium-1255`），e2e 可用 |
| V1 回归 | ✅ **105 / 38 / 143 = 286**，0 失败 |
| 根 `package.json` 依赖为空 | ✅ 未改动 |

## 4. 装配中修掉的问题（Lead）

1. **pnpm 11 不再读 `package.json` 的 `pnpm` 字段** → `ERR_PNPM_IGNORED_BUILDS: esbuild` 导致 install 退出 1。
   改为在 `apps/web/pnpm-workspace.yaml` 声明，并用 `--ignore-scripts` 安装（esbuild 平台二进制走 optional dep，不需要 postinstall）。
2. **`pnpm run` 走 shell，壳里找不到 `node`** → `tsc`/`vite` 启动失败。
   已写入 `00-decisions.md` D2：跑 `pnpm run` 前必须把 node bin 目录塞进 PATH。
3. **`mountChemex()` 的契约是假的**：`renderChemex` 用异步 `root.render()`，`await mountChemex()` 返回时 DOM 还没提交，
   smoke 测试因此失败。这不是测试的错，改用 `flushSync` 让「await 返回即已挂载」成立。
4. **`pip install -e --no-deps` 导致 pydantic 缺 `annotated_types`** → 改为带依赖安装。
5. `apps/web/package.json` 里残留的 `pnpm` 字段已删除，消除每次调用的告警。

## 5. 交付给 W1 的接口约定

```ts
// apps/web/src/mount.tsx
mountChemex(element: HTMLElement, options?: { sessionEndpoint?: string; replace?: boolean })
  : Promise<{ container: HTMLElement; unmount(): void }>   // 返回时已 flushSync 提交
unmountChemex(): void
isChemexMounted(): boolean

// apps/web/src/main.tsx
renderChemex(container, props): Root
unmountChemexFrom(container): void
ChemexRoot                                 // W1-B 替换其 body，保留 data-testid="chemex-root"
DEFAULT_SESSION_ENDPOINT = '/api/v2/session'
```

```python
# apps/local/chemex_local/app.py
create_app(workspace: Path | None = None) -> FastAPI
# app.state.workspace, app.state.features["web_assets"]
# 已有路由：GET /api/v2/session, GET /api/v2/health；/ 挂载 apps/web/dist（若存在）
```

CLI：`chemex-local serve --host --port --workspace --log-level`；`import/publish/apply-patch/export`
已注册但返回 `not_implemented` 的结构化 JSON 并退出码 2（不假装成功），由 W1-A / W3-C 填实现。

## 6. 遗留风险

- `apps/web/vite.config.ts` 的 vitest `include` 只扫 `tests/**`，所以各波的组件测试要放在 `apps/web/tests/<wave>/`；
  W2-B 若把测试放在 `src/` 下需同步改 `include`（已在其任务书里提示）。
- Playwright 浏览器装好了，但 `test:e2e` 目前没有用例；`pretest:e2e` 会先 `vite build`，首次 e2e 会比单测慢。
- CI 里用了 `pnpm/action-setup` + `--frozen-lockfile`；本机 `pnpm-lock.yaml` 已生成，首次推 CI 前需提交该锁文件。
