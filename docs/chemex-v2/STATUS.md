# ChemEx v0.2.0 — 波次状态板

> **状态文件约定（重要）**：每个任务**不要**改本文件。请在
> `docs/chemex-v2/status/<TASK_ID>.md` 写自己的小节（例：`status/W0-A.md`），
> 由 Lead 在波次集成时汇总到本文件。这样可以并行写入而不冲突。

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

- [ ] W3-A 云端状态
- [ ] W3-B 云端 UI
- [ ] W3-C 发布与补丁回流

## V1 基线锁定值（Lead 实测 2026-12-01）

| 套件 | 命令 | 基线 |
|---|---|---|
| JS 契约+审核 | `node --test tests/contracts tests/review` | 105 pass |
| UI 单元 | `node --test "tests/ui/*.test.mjs"` | 38 pass |
| Python | `python -m pytest tests/chemistry tests/skill tests/regression -q` | 143 pass |
| **合计** | | **286 pass / 0 fail / 0 skip** |
