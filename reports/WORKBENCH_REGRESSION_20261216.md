# ChemEx × Obsidian 审核工作台 1.4 改造与回归说明

> ⚠️ **历史快照（已被最新收口报告取代）**：本文件描述的是其标注日期的状态（数字/行为/口令等可能已过期）。当前真值、本轮修复与验收证据见 [FINAL_CLOSURE_ACCEPTANCE_20261216.md](../../60_reports/FINAL_CLOSURE_ACCEPTANCE_20261216.md)。

日期：2026-12-16（America/Guatemala，UTC 证据时间见 JSON）

## 1. 结论摘要

- 已确认实际链路不是旧仓库 `dsh-plugin-chemdata/apps/web` 的旧三栏页面，而是
  `chemex/editor.py` 的 loopback 服务（`/` 与 `/edit`）、`chemex/static/workbench.html` 内联
  JS、`/ketcher_frame` iframe 和 Obsidian 阅读视图内嵌 `03_obsidian_vault/审核工作台.md`
  的 iframe。独立页与 Obsidian 共用同一个 `/` 入口，已在这个入口完成真实前端改造。
- 宿主限宽根因不是 iframe 自身 `width:100%`，而是 Obsidian 阅读模式的
  `--file-line-width:700px` / `.markdown-preview-sizer { max-width:700px }`；同时 sizer 被
  Obsidian 写入内联 `min-height:1578px`、`padding-bottom:657px`，父级 preview 有 32px
  padding 且 `overflow:auto`。只改内页无法突破。
- 仅对 `cssclasses: [chemex-workbench-host]` 的专用笔记与
  `iframe.chemex-workbench-embed` 生效的 snippet 已启用。真实 Obsidian 实测：右叶窗
  1370px 时 iframe 1338px，左右各 16px，外层 preview 无滚动条；左反应卡保持自己的
  662px/32px 阅读样式，`allPvCount=2` 中只有一个获得 `chemex-workbench-host`。
- 数据页、队列浮层、重绘页、模板/还原、冲突与错误提示、诊断、只写结构接口均在本机真实
  服务上实现；自动化结果：pytest **48 passed / 2 skipped**，Node 纯函数 **8 passed**，
  隔离数据 + 真实 Chrome 端到端 **52 passed / 0 failed**，Ketcher 真实浏览器 smoke
  **4 passed**。

## 2. 入口与真实宿主定位

1. 根目录 `start_review.bat` / 当前登录自启命令 → `python -m chemex editor --port 8765`。
2. `chemex/editor.py:make_server` 把 `/`、`/edit` 指向
   `chemex/static/workbench.html`；`/ketcher_frame` 来自 `chemex/static/ketcher_frame.html`，
   `/legacy/assets/*` 指向 `90_Assets/chemex/legacy_ketcher`。
3. `chemex/editor.py` 原服务只提供 `/api/reactions`、`/api/reaction`、
   `/api/chemdraw/paste`、`/api/ocsr`、`/api/apply-review-patch`；`review.apply_review_patch`
   是唯一审核写入口。
4. Obsidian 笔记由 `chemex/review.py:render_card` 只读投影反应卡；工作台笔记本身由新增的
   `chemex/workbench_note.py` 生成/定向更新，不再由 `render_card` 改写。
5. 旧 `dsh-plugin-chemdata` 仅作为已冻结的旧提取/剪贴板/OCSR 引擎被 Python `legacy.py`
   懒加载，未改旧仓库，也没有引入 LitScout / LitRxn / RPH 运行依赖。

### 2.1 改造前宿主实测（真实 Obsidian，2560×1392 窗口）

证据：[obsidian_host_before_metrics.json](obsidian_host_before_metrics.json)

| 节点 | 实测 |
|---|---|
| 右叶窗 `.workspace-leaf.mod-active` | x=843，1717×1352 |
| `.markdown-preview-view.is-readable-line-width` | 1717×1313.125，`padding:32px`，`overflow:auto` |
| `.markdown-preview-sizer` | **700px 宽**，`max-width:700px`，inline min-height 1578px，`padding-bottom:657px`，总高 2236px |
| `.el-iframe` / iframe | x=1345.5，700×1242；iframe inline `width:100%; height:calc(100vh - 150px); min-height:720px` |
| 外层滚动 | sizer 2236px > preview 1313px → Obsidian 正文层出现滚动条；iframe 内还有自己的滚动 |

结论：`width:100%` 只拿了 sizer 的 700px，不是叶窗 1717px。单独改 iframe 必然无效。

### 2.2 改造后宿主实测（真实 Obsidian，2032×1105 内容区）

证据：[obsidian_host_after_metrics.json](obsidian_host_after_metrics.json)、
[obsidian_host_split_after.png](obsidian_host_split_after.png)（真实桌面截图）。

测试时把临时 Obsidian 实例的叶窗调到左 662px / 右 1370px（不修改用户其他笔记；仅测试实例）。

| 节点 | 实测 |
|---|---|
| 右叶窗（工作台专用笔记） | x=706，1370×1065 |
| 预览 `.markdown-preview-view.chemex-workbench-host` | 1370×1026.4，padding `0 16px`，`overflow:hidden`，`max-width:none` |
| sizer | 1338×1026.4，`max-width:none`，`min-height:0`，`padding:0`，`flex:1 1 0` |
| iframe 包装 `.el-iframe` | x=722，1338×997.9，`min-height:0`，`overflow:hidden` |
| `iframe.chemex-workbench-embed` | **1338×997.9**，距叶窗左/右 **16px / 16px** |
| 外层 scroll | `scrollHeight == clientHeight == 1026`、`scrollWidth == clientWidth == 1370`；无外层滚动条 |
| iframe 内视口 | 1336×996；应用根 1336×996，顶栏 49px，数据面板 1336×947；`documentElement.scrollWidth==1336` |
| 左反应卡 | 662px，仍为原 `padding:32px`、`overflow:auto`，未获得 host class |
| 作用域 | `.markdown-preview-view` 共 2 个，只有 1 个带 `chemex-workbench-host` |

宿主 snippet 每条规则都以 `.markdown-preview-view.chemex-workbench-host` 开头，且只让
`:has(> iframe.chemex-workbench-embed)` 的 `.el-iframe` flex 填充；不使用 `vh/vw`，内页不读取
父窗口高度；`.markdown-reading-view` 自带的 100% 高度被继承成
`preview → sizer → .el-iframe → iframe` 的显式高度链。

## 3. 实际实现

### 3.1 前端结构与职责

- `chemex/static/workbench.html`：单一共用外壳，顶栏第一行始终在应用布局顶部；仅
  「反应数据」「结构重绘」两个 role=tab 同级视图。
- `chemex/static/workbench.css`：主题属性挂 `#cxApp.cx-workbench[data-theme]`，容器查询
  `container: review / inline-size`；≥760 单行 49px 顶栏、760 以下两行 87px；样式含减少动态
  效果、focus-visible、不靠颜色单独表达状态。
- `static/js/app.js`：宿主协调器/控制器（状态、队列、编辑、保存/冲突、诊断）；
  `fields.js`：纯字段账本、来源摘要、三段 SMILES 拒绝、队列位置；`api.js`：同源请求超时/
  取消/分类；`dialogs.js`：原生 `<dialog>` 焦点恢复、菜单、Toast（含弹窗内可见的 toast 区域）；
  `dom.js`：安全 DOM 构建（`textContent`，数据 SVG 只经 `<img>`）；`editor.js`：Ketcher iframe
  消息适配。
- 队列：编号按钮打开 `position:fixed` 浮层，宽 `min(360px, 可用宽度-24)`、最高
  `min(480px, 可用高度×65%)`（窄屏自动改底部面板）；自动聚焦搜索；方向键/Enter/Esc/点击外部/
  焦点归还；搜索 220ms 防抖；状态/搜索保留在队列控制器；过滤/搜索不会自动换当前记录。
  顶部位置是筛选队列内真实位置，当前不在筛选内显示「不在筛选」；队列底部显示
  「筛选 X 条 · 共 Y 条」或「共 Y 条」。清空筛选不清当前记录。
- 数据页：全宽浅色 `img` 绘图区（等比 contain、不注入未清洗 SVG）；放大层可拖拽平移/缩放/复位；
  证据与提示条；来源摘要分别标「文献报告 / 产物由名称解析 / 模板反推 · Retro-[3+2] / 人工修改 /
  待核对」；缺项可操作跳转聚焦；产率/ee/dr/结果四列指标；条件单表面；审核备注默认两行摘要，
  展开可编辑；高级字段默认折叠（产率原文/上下限/type/scope、raw flags、只读结构文本可复制并
  直达重绘页文本抽屉、来源与标识）。高级字段错误会展开并定位。
- 重绘页：`40px 导入栏 / minmax(0,1fr) Ketcher / 32px 状态栏`；实际 1280×800 与 900×720
  下编辑器外框占重绘内容高度 90.4% / 89.3%（依据实测；含 Ketcher 工具条）。底栏只留
  「还原画布」「诊断」；「应用到草稿」在导入栏而非底栏。
- 主题：`auto / light / dark` 三选项；`auto` 优先尝试同源宿主 DOM/可验证消息桥（校验
  `origin===location.origin` 且 `source===window.parent`、消息结构），Obsidian 的 `app://`
  父级跨域读不到，故回退 `prefers-color-scheme`；可手动覆盖。Ketcher 画纸保持浅色，周边 chrome
  跟主题。未新增任何遥测/外部请求；诊断只在内存中保留最近 40 条，不记录完整剪贴板/Cookie/密钥。

### 3.2 字段/结构行为要点

- 产率编辑是一个共享账本：单值 `82/82/82 → 82%`；区间 `78/82` → `78–82%`，不取中点；
  `>99%`、`trace`、`not reported`、`0%`、空字符串、null 分别保留。切 type/scope 会弹出
  「将改变哪些字段」确认表，再按现有 `standardize_yield` 契约同步。原文只改原文时才重推账本；
  直接改数值会保留原文证据，由界面显示不一致的核对提示（提示仅在前端草稿层，不修改原始证据）。
- 只改 ee 时只将该字段送入 `changes`；其余草稿、结构、审核元数据不动；`ee`/`dr` 保持文本，
  可输入 `>99`、`90.0`、`13:1`；温度可负值；温度/时间仅接受数值，室温/文字原值继续留在证据里。
- `flags` 从不被前端删除或改写；`ENTRY_TEMP_TIME_NOT_RESOLVED` 只在高级字段/诊断显示原码。
  缺项提示从当前草稿值推导，逐项显示缺温度和时间/缺温度/缺时间；补齐后本地提示消失，若服务端
  仍保留 flag，则显示「条件待核验」；撤销后提示恢复。`PRODUCT_NAME_TO_SMILES_OPSIN` →
  「产物由名称解析」；`RING_ASSIGNMENT_AUTO_DERIVED` → 「环系自动推断」，只有 notes/ring
  description 明确含 Retro-[3+2] 时才并列显示 Retro-[3+2]；未知 flag → 「待核对」并显示原码。
- 画布一次性延迟加载；ResizeObserver 只发 `resize` → `editor.render.resizeViewBox()`（已安装
  Ketcher 3.21.0/standalone 1.49.0 的真实接口），不 fit、不重载、不覆盖；程序 set/clear 后调用
  `editor.clearHistory()`。用户内容变化事件带生成序号校验；切记录清理之前返回值、加载状态与
  撤销历史；连续切换 20 次只保留 1 个 iframe、0 次重新加载/日志增长。
- 文本抽屉三栏 + CDXML/Molfile/SMILES 原文导入；编辑反应物/产物显式重建完整式；两边都改动时
  先选择方向；三段含试剂 `A>B>C` 原样显示在文本但不压缩、不应用；关闭抽屉保留文本与画布草稿。
  单分子画布必须选择目标侧；目标侧替换只动目标侧和产物/反应物数组，条件和 reagents 不动。
- 被覆盖前保存可恢复快照（含未应用画布的原始 SMILES 捕获尝试）；Toast 带「恢复快照」。
  「还原画布」基准明确为当前记录最近已载入或已保存的结构，当前草稿先快照，取消/恢复路径均有。

### 3.3 真实保存语义与接口

| 用户动作 | 实际调用 | 结果 |
|---|---|---|
| 「应用到草稿」 | `POST /api/structure/preview`（只读） | RDKit 校验、返回规范结构+预览 SVG；不写库，Toast「已应用到草稿 · 尚未提交」 |
| 重绘页「保存并返回」 | `POST /api/reaction-structure` | `review.apply_structure_patch` → 现有 `apply_review_patch(decision="draft_edit", changes={"reaction_smiles": ...})`；仅结构写、不确认、不提交其他字段；revision+1、写 review 行、结构哈希变化时写 invalidation、重绘 SVG/刷新只读卡，返回权威 `reaction`+revision 新基线；随后回数据页 |
| 数据页「保存修改」 | `POST /api/apply-review-patch`，decision=`draft_edit` | 提交差异字段一次；写库、刷新卡；停留当前条 |
| 已通过后再次修改「重新确认」 | 先独立结构写（如只是结构改），再 `apply-review-patch` decision=`confirm` | 进入已有 confirm 语义，状态 `human_confirmed`，不重复确认 |
| 「确认通过」 | `POST /api/apply-review-patch`，decision=`confirm`，同源 loopback | 只以 reviewer 提交一次，状态 `human_confirmed`；成功后停留当前条，Toast 提供「下一条 · RXN-…」 |
| 「标记异常 / 需修」 | decision=`needs_fix` | 状态 `needs_fix` |
| 「排除及原因」 | decision=`reject`，`changes.notes` 必填 | 空原因 400；不自动拆分/覆盖人工备注，写同一 notes |
| 「请求重提取」 | decision=`reextract` | 写 reextract 请求文件，状态 `needs_review` |

接口新增/扩展：

- 新增 `POST /api/structure/preview`：`{reaction_id, reaction_smiles}` → `{ok, structure,
  structure_status, flags, structure_changed, preview}`，无效化学返回 `structure_status="invalid"`、
  `preview=null`，不改 revision/review。
- 新增 `POST /api/reaction-structure`：`{reaction_id, expected_revision, reaction_smiles,
  reviewer, request_id}` → 成功返回 `{ok, revision, review_status, decision, structure_changed,
  invalidation, reaction, preview_failed}`。`preview_failed=true` 时结构已保存但 SVG 未生成，
  UI 只提供「重试预览」（GET 回读，不重发保存）。
- `POST /api/ocsr/image`：`{image_base64,filename?}`，复用 `legacy.ocsr_recognize`；MolScribe
  未装时 503 且不返回占位结构；成功返回 provider/候选人/能力声明，不写库。
- `GET /documents/<doc_id>`：只服务 DB 登记的 PDF（本数据目录父路径）；证据 `source_url` 支持
  `#page=N` 定位；不暴露任意路径。
- `GET /api/reaction` 增加 `last_review`、`review_count`、evidence `doc_type/source_url`，保留原字段；
  raw SMILES/structure hash/provider/flags 只在高级字段或诊断中显示。
- 新 `chemex note` 子命令与 `python -m chemex.workbench_note`：生成/定向更新工作台宿主笔记、
  snippet、appearance；`--replace-body` 仅用于迁移旧长排障说明；重复运行幂等。

错误/并发语义：

- 写入期间 `state.writing` 同步置位并禁用导航/切换/提交；绑定记录 ID、请求 id、generation/seq
  守卫，迟到响应不会写入新记录。
- 超时/网络错误先 GET 回读；确认已写入则安全合并权威返回；未确认则保留草稿、显示未知结果/
  重试，不自动盲重试。409 版本冲突弹出本地字段 vs 服务端新版本对比表，选项为「重载服务端
  （放弃本地）」或「保留草稿，继续编辑」；不会静默覆盖。403 权限、400 校验、5xx/网络分别显示。
- 首次无数据连接失败才居中显示「尚未收到工作台响应」+ 重试/独立打开；已有数据时只显示非阻塞
  离线横幅，保留草稿并禁用写入；重连先核对 revision，不同则走冲突对比。无高频轮询。
- `preview_failed` 与独立结构保存成功/失败分开，Toasts 约 3 秒（带动作/警告的留到明确关闭）;
  成功 Toast 约 3.2 秒，确认后带明确「下一条」。

## 4. 命令与运行结果

在工作区根 `E:\Calculations\AI4S_ML_Studys\Phobol`：

| 命令 | 结果 |
|---|---|
| `E:\Anaconda\python.exe -m pytest chemex/tests -q -p no:cacheprovider` | **48 passed, 2 skipped**（2 skipped 是 Anaconda 环境未装 Playwright 的浏览器 smoke） |
| `$env:CHEMEX_KETCHER_BROWSER_SMOKE='1'; dp4plus\python.exe -m pytest chemex/tests/test_ketcher_frame.py -q -p no:cacheprovider` | **4 passed**（含 ready 后立即 set、resize 不改内容、clearHistory） |
| 绑定 Node 24：`node --test chemex/static/js/fields.test.mjs` | **8 passed** |
| `node --input-type=module --check` 扫描全部 `static/js/*.js`（以及 app 的语法） | 无语法错误 |
| `E:\Anaconda\python.exe -m chemex note --vault-dir 03_obsidian_vault --port 8765`（连续两次） | 两次均 `changed=false, note_changed=false, snippet_changed=false, appearance_changed=false` |
| `dp4plus\python.exe chemex\scripts\verify_review_workbench.py --server-python E:\Anaconda\python.exe` | **52 passed, 0 failed**（隔离 `_scratch/wb_verified_ws`，真实 Chrome；见 [workbench_ui_verification.json](workbench_ui_verification.json)） |
| 真实 Obsidian 桌面 `E:\Obsidian\Obsidian.exe`（独立临时 profile）阅读模式 split 实测 | 右叶窗 1370、iframe 1338×997.9、左右 16px、外层无滚动（见第 2.2 节） |

UI 验收覆盖：样例 RXN-933201 的 82%/90%/dr 缺失/产物/分离/单步/CH₂Cl₂/缺温度和时间；只补
温度后只显示缺时间、撤销恢复、补齐后保留条件待核验且 raw flags 不变；负数温度；ee `>99`
与 `90.0`；产率单值/区间及原文-数值冲突提示；多行备注；保存草稿→确认且确认后停留并给下一条按钮；队列搜索无匹配
不清当前、空结果清除筛选、方向键/Enter；延迟 Ketcher、resize 不改内容、文本抽屉→画布→草稿→
保存并返回；产物覆盖确认+快照恢复；单分子选角色；还原基准+快照；撤销栈清空；OCSR 503 明示且
不写库；1280/900/760/759/560/480/360/1024 各宽度无水平溢出、顶栏不重叠、列数切换；
760/759 断点两行切换；360 下导入栏无溢出。

## 5. 截图与证据

- 真实 Obsidian 分屏宿主：`obsidian_host_split_after.png`（真实桌面截图；左只读反应卡，右工作台
  1338px，无外层正文滚动条）
- 数据页：`wb_1280_light.png`、`wb_1280_dark.png`、`wb_900x720_data_light.png`、
  `wb_900x720_data_dark.png`
- 重绘页：`wb_1280_draw_light.png`、`wb_1280_draw_dark.png`、`wb_900x720_draw_light.png`、
  `wb_900x720_draw_dark.png`
- 窄屏：`wb_360x720_data_light.png`、`wb_360x720_data_dark.png`、
  `wb_360x720_draw_light.png`、`wb_360x720_draw_dark.png`、`wb_759x720_data_light.png`
- 浮层/抽屉/错误：`wb_queue_open_1280_light.png`、`wb_queue_no_match.png`、`wb_drawer.png`、
  `wb_ocsr_unavailable.png`、`wb_1280_edit_dirty.png`
- 测量/自动化：`workbench_layout_audit_1280.json`、`workbench_ui_verification.json`、
  `obsidian_host_after_metrics.json`、`obsidian_host_before_metrics.json`

## 6. 自动化 vs 真实环境 vs 未测项

**自动化/模拟**：pytest 单元/接口回归、Node 纯函数、隔离 DB 副本上的真实 Chrome Playwright
（拦截的是真实 HTTP/真实 DOM/真实 RDKit/SVG；审核写入只落在 `_scratch/wb_verified_ws` 副本，
没有写生产审核记录）。Ketcher 用真实浏览器加载本机共享 Ketcher 3.21.0 bundle 并实测真实实例
接口（非 mock）。

**真实环境**：本机真实 `127.0.0.1:8765` loopback 服务（已用新代码重启，PID 54480）、真实
Obsidian 桌面进程与真实阅读视图/分屏 DOM/实际 CSS 作用域实测、截图。真实发布数据上仅做只读
加载/截图；写入验收只在隔离副本。

**未测/不可宣称通过**：

1. **真实 ChemDraw 应用**未调用/未截图；本机剪贴板/文本测试使用旧仓库 CDX/MDLCT/CDXML
   夹具及文本 parser（含 SMILES/CDXML 返回）与 `/api/chemdraw/paste` 的既有链路，不等于真实
   ChemDraw 剪贴板导出实测。
2. **MolScribe/OCSR 成功识别**未测：生产环境 `molscribe=false`（包未安装），真实 UI 只验证
   了文件选择、进度、取消/重试、503 显式不可用且无占位结构。多候选/方向不明确的真实识别
   选择 UI 仅在代码路径与接口契约层实现，没有真实推理输出可跑；若部署模型后复测如下方最短
   步骤。
3. **Ketcher 真机化学往返**：真实 bundle 下已验证加载、resize、clearHistory、内容修改事件、
   SMILES 往返、切换不恢复旧撤销。已知限制：对未指定 E/Z 的 C=N 双键，Ketcher 导出可能
   额外写出明确的 `/`、`\` 标记（本次样本 RXN-234821 实测）；无编辑/未改图时不会调用写入
   或重序列化，仍保留服务端原结构；一旦用户改图并保存，Ketcher 输出成为结构来源。若需严格
   禁止任何新增立体标注，应在应用前加人工确认或使用能保留未指定立体化学的导出器；本报告
   不宣称所有复杂 E/Z/同位素/盐/原子映射都做了真实 Ketcher UI 全组合回归（后端 RDKit
   结构校验与 API 测试覆盖了结构规则，未穷举全部组合的 Ketcher 往返）。
4. **宿主实际主题**：Obsidian `app://` 父级跨域，无现成消息桥，应用不能读取其主题；`auto`
   回退系统主题，要跟随 Obsidian 可用「更多 → 主题 → 浅色/深色」手动覆盖。这是有意的
   跨域边界，不是已同步宿主主题。
5. **真实 iframe 完全离线失败页**：若本机服务在 HTML 加载前就不可用，跨域 iframe 无法由
   内页显示错误；`workbench_note` 模板保留的「独立打开工作台 · 连接帮助」和 `chemex` 入口
   可绕过。已有页面内的健康检查超时显示「尚未收到工作台响应」+ 重试；已加载数据后的断线是
   非阻塞离线横幅并保留草稿。不把 iframe load 当作服务可用。
6. **触摸设备 / OS 125% 缩放**未在真实触摸屏或系统缩放上测；125% 仅用 1024×720 CSS 视口
   等效宽度检查响应式（通过），未宣称浏览器真实缩放全矩阵。
7. **真实 Obsidian 1.15.1 最终截图**用的是本机 Obsidian 可执行文件的临时 profile（进程报告
   1.14.5）；旧用户窗口 1.15.1 的启动状态此前只用于基线读测，不把未复测的 1.15.1 细节写为
   通过。snippet 仅使用标准 CSS + `:has`（Electron 43/Chromium 150 支持）。

## 7. 定向更新与最短复测

```powershell
# 1) 定向更新宿主（不碰其他笔记；幂等）
E:\Anaconda\python.exe -m chemex note --vault-dir 03_obsidian_vault --port 8765
# 2) 重启 loopback 服务（已用新 CLI/接口时需要；仅改 static 时无需重启）
E:\Anaconda\pythonw.exe -m chemex editor --port 8765 `
  --data-dir "E:\Calculations\AI4S_ML_Studys\Phobol\02_reactions" `
  --vault-dir "E:\Calculations\AI4S_ML_Studys\Phobol\03_obsidian_vault" --no-browser
# 3) 隔离副本上跑真 Chrome E2E（不写生产）
dp4plus\python.exe chemex\scripts\verify_review_workbench.py --server-python E:\Anaconda\python.exe
# 4) 全部后端/桥测试
E:\Anaconda\python.exe -m pytest chemex\tests -q -p no:cacheprovider
```

真实 Obsidian 最短复测：

1. 用 Obsidian 打开 `03_obsidian_vault`，打开 `审核工作台.md` 并切到**阅读视图**（不是实时预览）。
2. 右叶窗拖到约 1370px；检查 `iframe.chemex-workbench-embed` 宽约 1338（左右 16px），外层
   `.markdown-preview-view.chemex-workbench-host` 无滚动条；左侧 `30_Reactions/RXN-*.md` 的
   阅读宽度保持原值。
3. 在 iframe 内「更多 → 主题」切浅/深；打开队列搜索 RXN-933201 后清筛选，核对顶栏位置
   为筛选队列真实位置；切「结构重绘」应延迟加载一次 Ketcher，缩放叶窗后画布内容不被 fit/清空。
4. 若需真实 ChemDraw：在 ChemDraw 复制结构后点「ChemDraw 剪贴板」，分别选仅产物/仅反应物/
   整条；若 OCSR 已部署 MolScribe，再点「截图识别」用裁剪图试单分子、选择目标侧、取消/重试。
   当前本机未装 MolScribe，预期看到明确不可用而非占位结构。

## 8. 回滚

- **只回滚宿主限宽/启用**：在 Obsidian 设置 → 外观 → CSS 代码片段关闭
  `chemex-workbench-host`（或从 `.obsidian/appearance.json` 的 `enabledCssSnippets` 移除并删除
  `.obsidian/snippets/chemex-workbench-host.css`）；把 `审核工作台.md` 的 cssclasses/iframe
  class 按需要还原。其他笔记与其他 CSS snippets 未由本改造改动。
- **回滚代码**：把本次修改的 `chemex/editor.py`、`validate.py`、`review.py`、`cli.py`、
  `pyproject.toml`、`static/*`、新增 `workbench_note.py`/测试/脚本恢复到改造前版本，然后重启
  loopback 服务。数据库 schema 未改（SCHEMA_VERSION=1）；未在发布数据上执行审核写入，只有
  隔离 `_scratch` 副本被测试写过，所以无需回滚真实审核记录。
- 真实 Obsidian 测试在 `.obsidian/workspace.json` 留下了测试分屏布局（若不需要可由用户关闭
  分屏或删除该运行时文件，Obsidian 会重建）；没有改其他反应卡/文献卡/插件/全局设置。
