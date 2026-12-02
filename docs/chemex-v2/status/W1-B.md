# W1-B · 审核工作台（四层导航、滑卡、证据面板、LocalAdapter）—— 状态报告

**任务**：`task-4`。**执行**：W1-B（Audit-Deck-Agent）。
**结论：三条门禁真实跑通（58 单测 / 8 e2e / build），作用域内无越界改动。**
`main.tsx` 的接线仍是 W0-B/Lead 作用域，见 §7「集成请求 #3」，未接线时独立页仍显示 W0-B 占位骨架。

## 1. 产物清单（组件树）

```
apps/web/src/
├── shell/                                 四层导航外壳
│   ├── router.ts                          hash 路由 #/ → /p/:p → /p/:p/paper/:paper → .../r/:reaction
│   ├── ChemexWorkbench.tsx                ProjectCatalog → PaperCatalog → ReactionCatalog → AuditDeck
│   ├── Breadcrumbs.tsx                    每层回退（真实 <a href>，中键/书签/刷新都成立）
│   ├── StatusChip.tsx                     四种冻结状态 chip、CountsLine、异常计数
│   ├── useAsyncData.ts                    加载/失败/重试，丢弃过期 key 的迟到响应
│   ├── scrollMemory.ts                    L3 滚动位置 + 网格/表格与筛选的返回记忆
│   └── chemex.css                         外壳与目录样式（min-width:0 / 无横向溢出）
├── catalog/
│   ├── ProjectCatalog.tsx                 L1 项目列表 + Counts
│   ├── PaperCatalog.tsx                   L2 DOI/年份/期刊/通讯作者/状态 五项筛选
│   ├── ReactionCatalog.tsx                L3 缩略图 ⇄ 紧凑表、分组、筛选、返回位置
│   └── ReactionThumb.tsx                  真实 /chem/render 缩略图；无 molblock 时如实说明
├── deck/
│   ├── AuditDeck.tsx                      L4 卡片 + dispatchCommand 唯一写入入口
│   ├── DecisionBar.tsx                    常驻决策条、saving/错误/草稿/重试/重新 claim
│   ├── DeckFigure.tsx                     白底反应式 + 正文/SI 切换 + 缩放 + 卡内上下文页
│   ├── FlagMenu.tsx                       异常标签菜单（待修 needs_fix ⇄ 排除 reject）
│   ├── SwipeCard.tsx                      Motion useDragControls（拖动只绑 deck-grip）
│   ├── commands.ts                        DeckIntent、键位解析、滑动分类、全四项核对
│   ├── useDeckCommands.ts                 唯一输入监听 → intent（键盘/手势同一出口）
│   ├── useClaim.ts                        文献级 claim：进入即取、30s 续租、离开释放
│   ├── draft.ts                           sessionStorage 草稿（含 client_op_id）
│   ├── editorSlot.ts                      W2-B Ketcher 注入缝
│   └── deck.css                           600–719 上下排 / 720–900 并排
├── evidence/
│   ├── FieldsPanel.tsx                    字段（reported/not_reported/unresolved + 证据入口）
│   ├── EvidencePanel.tsx                  四项核对 + 异常 + 证据（page/seed_row/unresolved）
│   ├── anchors.ts                         三态锚点判定与文案
│   └── svgData.ts                         SVG → data-URI（<img>，不注入 HTML）
└── adapters/local/
    ├── LocalAdapter.ts                    DataAdapter 全量实现（/api/v2）
    ├── http.ts                            {ok,value} 信封解包、错误归一、204/二进制
    └── errors.ts                          ChemexApiError + 面向审稿人的失败原因

apps/web/tests/
├── w1_ui/   fakeFixture.ts / fakeAdapter.ts（契约 fake）+ 7 个测试文件
└── w1_e2e/  harness.html / harness.tsx + deck.spec.ts（真实 Chromium）
```

## 2. 门禁（真实输出，2026-12-01 本机）

| 门禁 | 命令 | 退出码 | 计数 |
|---|---|---|---|
| Web 单测 | `pnpm -C apps/web run test -- tests/w1_ui` | **0** | **7 文件 / 58 测试全通过** |
| Web e2e | `pnpm -C apps/web run test:e2e -- tests/w1_e2e` | **0** | **8 用例全通过**（自起 server，无手工前置） |
| Web 构建 | `pnpm -C apps/web run build` | **0** | `tsc --noEmit` 通过；`dist/assets/index-*.js` 145.27 kB / gzip 47.34 kB |

单测分布（58）：

| 文件 | 数量 | 覆盖的门禁断言 |
|---|---|---|
| `fakeAdapter.test.ts` | 8 | 契约 fake 自检：13 条 fixture 条目、五项筛选、版本冲突、client_op_id 幂等、三态锚点、reload 持久化 |
| `router.test.ts` | 4 | 四级 URL 往返、非法 hash 回退、刷新复原、parent |
| `commands.test.ts` | 11 | 键位表、overlay/输入框隔离、72px 与 1.25 轴比、写入 intent 分类、四项 verify 载荷 |
| `deck.test.tsx` | 14 | 卡片结构/白底/证据三态、键盘与按钮同一命令、ACK 前不前进、冲突与断线保留草稿+同 `client_op_id` 重试、跳卡零写入、J/K 零写入、A 菜单（待修/排除）、E 注入编辑缝、Ctrl+Z 撤回且刷新仍可见、草稿重挂恢复、按钮 aria-label |
| `workbench.test.tsx` | 7 | L1→L2→L3→L4、五项筛选、缩略图⇄表格、返回位置（scrollTop 180 复原）、刷新复原、面包屑 |
| `localAdapter.test.ts` | 10 | 路径/查询串、`%` 二次编码、claim POST/PATCH/DELETE、信封解包→ChemexApiError、network_error、媒体字节、`/chem/render`、`/live` WS、导出 blob |
| `smoke.test.tsx`（W0-B 原有） | 4 | 未改动 |

## 3. 三档宽度实测（真实 Chromium，`tests/w1_e2e/deck.spec.ts`）

Playwright 输出的实测值（越界元素扫描到 `body *` 逐个 `getBoundingClientRect().right - innerWidth`）：

```
[W1-B overflow] 600px -> root 600/600, body 600/600, widest overflow 0px (BODY)
[W1-B overflow] 768px -> root 768/768, body 768/768, widest overflow 0px (BODY)
[W1-B overflow] 900px -> root 900/900, body 900/900, widest overflow 0px (BODY)
```

断点断言（同一用例，`getComputedStyle(deck-split).gridTemplateColumns`）：

| 视口 | `.deck-split` 列数 | 期望 |
|---|---|---|
| 600px | 1 | 600–719 证据与字段上下排 ✔ |
| 768px | 2 | 720–900 并排 ✔ |
| 900px | 2 | 720–900 并排 ✔ |

L3 紧凑表同样三档断言（`the compact table has no horizontal overflow at 600 / 768 / 900 px`）通过。
白底断言：`getComputedStyle(deck-figure-white).backgroundColor === 'rgb(255, 255, 255)'`。

## 4. e2e 状态

**8/8 通过，自包含**：Playwright 用仓库配置自己起 `vite preview --host 127.0.0.1`（Lead 已修），
我的 spec 另起一个 Vite dev server 渲染 `tests/w1_e2e/harness.html`（真实 React + 真实 CSS + 契约 fake），
因此不需要 W1-A 服务、不需要网络，也不依赖 `dist/` 的具体 chunk 名。

| 用例 | 覆盖 |
|---|---|
| no horizontal overflow at 600/768/900 | 三档溢出 + 断点 + 白底 |
| compact table overflow | L3 表格三档 |
| keyboard D | 一条 verify、`client_op_id` 唯一、ACK 后才前进到 Entry 11 |
| Verify button | 与键盘同形命令（同 operation、同 expected_version） |
| real right-drag on grip | 40px 拖拽 **零写入**；160px 拖拽 → 一条 verify 并前进 |
| skip / J / K | 三档浏览，写入 0 条 |
| abnormality menu at 600px | 无溢出、备注框输入不触发决策、待修/排除两组、提交 flag |
| reload restores the card | 硬刷新后同一张卡（hash 可复原） |

## 5. 关键实现决策（可直接复核）

- **单一写入入口**：键盘、决策条按钮、Motion 滑动都只产生 `DeckIntent`，唯一调用 `adapter.submit` 的是
  `AuditDeck.submitIntent`；`pendingRef` 保证「一次用户动作 = 一条 `ReviewCommand`」，ACK 未回时第二次决策被忽略而不是排队。
- **`client_op_id` 语义**：每个动作铸一次；**重试复用同一个 id**（草稿里存着），服务端可据此幂等。撤回是新动作 → 新 id。
- **ACK 前不前进**：`onExit` 只在 `adapter.submit` resolve 后调用（单测用闸门 Promise 断言过）。
- **失败保留草稿**：提交前先写 `sessionStorage`（`chemex.deck.draft.<reaction_id>`）；版本冲突/租约丢失/断线一律保留，
  按 `describeApiFailure` 展示具体原因；重挂组件会把草稿读回来。
- **claim**：文献粒度，进入取、30s 续租、卸载释放；续租失败 → `claimLost`，决策按钮禁用并可 Re-claim，浏览不受限。
- **手势**：`useDragControls` + `dragListener={false}`，拖动只从 `data-testid="deck-grip"` 开始；
  `classifySwipe` 要求主轴 ≥72px **且** 主轴/次轴 ≥1.25，右=通过、左=异常菜单、上=跳卡、下=无操作。
- **输入隔离**：overlay（异常菜单/编辑器/缩放）打开时只认 Escape；文本输入框吞掉所有决策键；deck 只在真正用掉按键时 `preventDefault`。
- **无障碍**：所有决策按钮 `<button>` + `aria-label` + `kbd` 提示；焦点环 `:focus-visible` 2px；菜单 `role="dialog" aria-modal`。

## 6. 未达标 / 遗留风险（不粉饰）

1. **jsdom 没有布局引擎与指针管线**：三档「无横向溢出」与真实拖拽只在 e2e 断言；单测覆盖的是同一份
   `classifySwipe` 阈值表、`deck-split` 结构契约与 `dispatchCommand` 汇聚，不是像素级等价。
2. **左滑 / 上滑只做了分类器单测**：e2e 真机只跑了右滑拖拽（Motion 的拖动路径与阈值共用，风险低但确实是缺口）。
3. **`LocalAdapter` 未与 W1-A 真服务联调**：W1-A 尚未交付 `/api/v2` 端点；本次用记录型 fetch 断言
   路径、查询串、信封解包、claim 方法、`/live` 建连与 204，属于客户端半边验证。
4. **`verify` 的 checks 理由**：p05 迁移基线里 `structures`/`conditions` 无锚点也无理由，D 键通过时
   写入 `reason = "approved by <actor>: no per-check anchor in the migrated baseline"`。这是把人审动作写清楚，
   但「逐项填理由」的 UI 属 W2 细化项，目前没有。
5. **`A` 菜单只能选标签，不能逐字段挑异常**：字段→证据高亮做了，字段级勾选留给 W2。
6. **W2/W3 能力显式 `unsupported`**：契约 fake 对 OCSR / 剪贴板 / patch / 数据集导出直接抛 `unsupported`，
   没有假数据兜底；`editorSlot` 只是注入缝，W2-B 接 Ketcher 前 E 键打开的是空对话框。
7. **`importPackage` 的 UI 未接**：适配器有实现，界面没有导入按钮（属 W1-C 投递链，不在本卡范围）。

## 7. 集成请求

- **[已由 Lead 完成] `contracts/v2/api.ts`**：删除未使用的 `Actor` 导入。此前没人把 api.ts 拉进
  `apps/web` 的 tsc program，W1-B 从 api.ts 取 `DataAdapter/Page/PaperQuery/ReactionQuery/ReviewAck/ApiErrorBody`
  后 `tsc --noEmit`（`noUnusedLocals`）报 `TS6196`。Lead 已修，现已退出 0（W1-C 也会受用）。
- **[已由 Lead 完成] `apps/web/vite.config.ts` + `playwright.config.ts`**：`vite preview` 默认只监听 `[::1]`，
  而 webServer 探活 `http://127.0.0.1:4173` 连不上 → 180s 超时。Lead 已加 `preview.host: '127.0.0.1'`
  并在 webServer command 上加 `--host 127.0.0.1`，现门禁自包含跑通。
- **[待处理 · 接线，W0-B/Lead 作用域] `apps/web/src/main.tsx`**：把 `ChemexRoot` 的占位面板换成工作台，并注入 `LocalAdapter`。
  建议最小改法（保留 `data-testid="chemex-root"` 与 `useSession` 的既有契约）：

  ```tsx
  import { ChemexWorkbench } from './shell/ChemexWorkbench'
  import { LocalAdapter } from './adapters/local/LocalAdapter'

  // 模块级单例：adapter 无状态，重复渲染不应重复建对象
  const adapter = new LocalAdapter({ baseUrl: '/api/v2' })

  export function ChemexRoot({ sessionEndpoint = DEFAULT_SESSION_ENDPOINT }: ChemexRootProps) {
    return (
      <div data-testid="chemex-root" data-chemex-version="0.2.0">
        <ChemexWorkbench adapter={adapter} />
      </div>
    )
  }
  ```

  两点说明：
  1. 工作台有自己的 session 行（`data-testid="workbench-session"`），`useSession()`/`sessionEndpoint`
     可以保留给宿主嵌入方，或一并退休——`sessionEndpoint` 目前对我没有约束；
  2. W2-B 接 Ketcher 时把 `editorSlot={() => <KetcherPanel />}` 传给 `ChemexWorkbench` 即可，不需要再改 W1-B 代码。

- **[无需改动] `apps/web/package.json`**：本次没有新增依赖（React 18 / Motion 12 / vitest 4 / Playwright 1.65 均已就位）。

## 8. 自检噪声（说明，非失败）

- e2e 干净跑时 stderr 有 8 条 `NO_COLOR ... FORCE_COLOR` 警告，来自 Playwright 子进程环境，不影响退出码。
- `apps/web/test-results/` 是 Playwright 的失败截图/轨迹目录（本次最终跑无失败，目录为空），已被 git 忽略。
- 单测里 `Motion` 只在 `SwipeCard` 挂载时初始化（jsdom 下无指针事件），断言放在分类器与 `dispatchCommand` 汇聚处；
  真实手势在 e2e 覆盖。
