# W2-B · Ketcher 结构编辑器 —— 状态报告

**任务**：`task-7`。**执行**：原派 Ketcher-Agent，写完全部代码与测试后在收尾阶段崩溃（未跑完门禁、未写本报告）；
由 Lead 接手复核、修 3 处装配缺陷、跑完门禁并如实标注遗留项。
**结论：编辑器本体与浏览器验证通过；「接入产品页」差一处 Deck 写入通道缺口，已列为 Wave 2 出口项。**

## 1. 产物清单

| 文件 | 作用 |
|---|---|
| `apps/web/src/editor/StructureEditorDialog.tsx` | 对话框主体：懒加载 Ketcher、`onInit`→`setMolecule`、保存走 `getMolfile('v3000')`→`/chem/parse`→`structure` edit |
| `apps/web/src/editor/ketcherCanvas.tsx` | Ketcher `<Editor>` + `StandaloneStructServiceProvider` 的挂载点 |
| `apps/web/src/editor/ketcherRequireShim.ts` | 修 Ketcher ESM 产物里残留的 `require('raphael')`（见 §4.3） |
| `apps/web/src/editor/useKetcherMount.ts` | 挂载/卸载生命周期，开关不残留监听 |
| `apps/web/src/editor/keyboardScope.ts` | Modal 独占键盘作用域（进/出计数，供 e2e 断言） |
| `apps/web/src/editor/loadCandidate.ts` | `loadCandidate()` 统一入口（粘贴 / 原生桥 / OCSR 候选） |
| `apps/web/src/editor/editorSlot.tsx` | `createStructureEditorSlot()`：把 W1-B 的 `EditorSlotContext` 变成真实对话框 |
| `apps/web/src/editor/{draft,errors,types,PreviewPane,structureEdit}.*` | 草稿、错误映射、类型、并排预览、结构保存 |
| `apps/web/scripts/stage-ketcher.mjs` | 把 Ketcher 静态资源从 node_modules 复制到 `public/ketcher/`（幂等，输出 18.95 MB / 4 文件的 sha256 清单） |
| `apps/web/tests/w2_editor/`（10 个文件） | 对话框、作用域、候选、结构保存、deck 集成、构建产物断言 |
| `apps/web/tests/w2_editor_e2e/ketcher.spec.ts` | 真实 Chromium + 独立 harness（`harness.html`）的 5 条 e2e |

### 锁定版本

```
ketcher-core 3.21.0 · ketcher-react 3.21.0 · ketcher-standalone 3.21.0   # 三包同版本
events 3.3.0 · raphael 2.3.0 · @types/raphael 2.3.4
```

## 2. 门禁（Lead 复核后的真实输出）

| 门禁 | 结果 |
|---|---|
| `pnpm -C apps/web exec tsc --noEmit` | **退出码 0** |
| `pnpm -C apps/web run test`（全量） | **143 passed / 19 files** |
| `pnpm -C apps/web run test:e2e`（全量） | **11 passed, 2 skipped(fixme), 退出码 0** |
| `pnpm -C apps/web run build` | 退出码 0；首屏 `index-*.js` **317.71 kB / gzip 101.10 kB**，**不含 Ketcher chunk、不含 Indigo WASM** |

e2e 关键通过项（真实浏览器）：

- `first screen ships no Ketcher, and opening the editor downloads it` —— **首屏无 Ketcher，打开才加载**（这是本波最核心的断言，已实测通过）
- `Indigo round-trips a V2000 molblock to V3000 without changing the SMILES` —— 旧 Molblock 往返稳定
- `drawing shortcuts and Ctrl+Z never write a decision` —— 绘图快捷键与 Ctrl+Z 不外泄给 Deck

## 3. 未达标项（不粉饰）

1. **编辑器没有接进产品页**（Wave 2 出口项 #1，最重要）。
   `main.tsx` 可以传 `editorSlot`，但 `createStructureEditorSlot()` 需要一个 `submitEdit` 写入通道，
   而 **`AuditDeck` 的 `WriteIntent` 只有 `verify | flag | reject | undo`，根本没有「结构编辑」这一种 intent**。
   因此 `EditorSlotContext` 里没有可用的写入回调，产品页无法在不改 Deck 的前提下接上编辑器。
   当前状态：编辑器与候选管线在自己的 harness 里完整可用（e2e 已证），产品页 `E` 键仍打开空槽。
   补齐需要：给 `DeckIntent` 增加 `edit` 变体 → `AuditDeck.submitIntent` 支持它 → `EditorSlotContext` 带上 `submitEdit` → `main.tsx` 传槽。属跨 W1-B/W2-B 的联动改动。
2. **2 条 e2e 显式 `test.fixme`**（Wave 2 出口项 #1 的同一根因）：
   `Escape asks before discarding...` 与 `20 open/close cycles...`。
   根因已定位：测试模拟「画一个原子让画布与已存结构不同」时，`setMolecule(ETHANOL_V2000)` 用的**就是卡片上已存的那个结构**，
   对话框永远不会变脏，`editor-discard-prompt` 自然不出现。测试的前提是对的，代码没有实现它。
   用 `test.fixme` 而不是 `skip`，是为了让这条欠账在每次跑 e2e 时都显式可见。
3. 首屏「无 Ketcher chunk」部分是因为编辑器尚未从应用入口可达；接进产品页后必须重新验证「首屏不含 Indigo WASM」仍然成立（**这条断言不能因为没接线而变绿**）。
4. 无 RDKit.js 预览；浏览器侧一律服务端 SVG（任务允许）。

## 4. Lead 修掉的装配缺陷

1. **`tsc --noEmit` 整体失败（13 处）**：测试与 harness 用了 `node:child_process`/`fs`/`path`，
   但 `apps/web` 没有 `@types/node`，且 `tsconfig.json` 显式写了 `"types": ["vitest/globals"]` 把自动类型引入关掉了。
   已加 devDependency `@types/node@^22.10.0` 并把 `types` 改为 `["vitest/globals", "node"]`。
2. **`pnpm 11` 不读 `package.json` 的 `pnpm` 字段**，安装曾报 `ERR_PNPM_IGNORED_BUILDS`；沿用 D2 的 `--ignore-scripts` 方案。
3. **`ketcherRequireShim.ts` 类型冲突**：装上 `@types/node` 后 `globalThis` 自带 Node 的 `require`
   （带 `cache/extensions/main/resolve`），与这里的一参桥接函数取交集必然不兼容。改为经 `unknown` 重新窄化该槽位。
4. **Ketcher 静态资源不入库**：`public/ketcher/` 是 18.95 MB 的 Indigo WASM，由 `stage-ketcher.mjs` 从 node_modules 生成。
   已加 `.gitignore` 规则，并在 `package.json` 里加 `stage:ketcher` / `prebuild` / `prepreview`，保证 `build`、`preview` 前自动就位。
5. **临时构建产物**：`tests/w2_editor_e2e/{.e2e-dist,.probe-dist}` 会各生成 ~20 MB，
   已加忽略规则并清理；`test-results/` 亦然。

## 5. 遗留风险

- Ketcher 3.21 的 ESM 产物对 `require` 的依赖是**打补丁式**规避的（§4.3 的 shim）。升级 Ketcher 时必须重跑
  `ketcher.spec.ts`，否则可能出现白画布且没有明显报错。
- `stage-ketcher.mjs` 依赖 node_modules 里的精确目录结构，Ketcher 大版本升级时可能失效。
- harness 里 `window.__chemexHarness` 是测试专用注入，生产代码不依赖它。
