# ChemData V0.1.0 — 实现情况报告

> 生成时间：2026-11-30 · 仓库：`<checkout>` · 提交：`749678c`（4 commits，184 个受版本管理文件）
> 目标平台：DeepSeek Harness `0.2.2-rc.5`，profile `desktop`（已安装并激活）

> **发布边界（2026-12-01）**：公开仓库只包含匿名化的 `papers.json` 索引和 **6 条 `p05` 演示包**
> （6 experiments / 6 outcomes / 6 evidence）。完整的 15 篇文献 / 47 个实验语料、`gold-seed.json`、
> `task-inputs/`、`recorded/`、`dev.json`、`release.json` 均为 **local-only**（被 `.gitignore` 排除，
> 干净 clone 中不存在）。下文凡出现 "15 篇 / 47 实验 / 14 条 p05" 的数字，都是**在本地语料上测得**，
> 不代表公开演示包的规模。

---

## 1. 一句话说明这是什么

一个**可安装的 DSH 插件（bundle）**，不是独立应用、不是 ReactionSeek/RxnMiner 的移植。它给 DSH 增加四样东西：

1. 一个专业化学 **Skill**（`chemdata`，融合两篇上游工作的领域方法 + 你的 nitrone [3+2] 语料）；
2. **11 个确定性化学工具**（RDKit / PDF / 归一化 / R-group / 渲染 / OCSR 适配 / 审核 / 导出）；
3. 一个**可视化审核工作台**（DSH Web GUI 内的面板，键盘优先，人工确认与纠错）；
4. 一套**诚实的评测设施**（契约、指标、消融配置、报告；模型跑分当前被外部条件阻断）。

数据流：

```
文献 (PDF / SI / 图 / 表格 / 工作簿)
        │  DSH Agent + chemdata Skill 决策
        ▼
   11 个 Host Tools（确定性执行）
        │  输出统一契约
        ▼
   ReviewPackage（不可变机器基线 r1）
        │  Workbench 人工审核 → ReviewEvent（append-only）
        ▼
   新 revision（human_confirmed）+ 导出（JSONL/CSV/xlsx/RPH）
        │  错误分类 + 候选改进 + 回归门禁
        ▼
   Skill / Tool 候选补丁（永远不自动改正式 Skill）
```

---

## 2. 已实现功能清单

### 2.1 领域知识层（Skill Bundle）

| 内容 | 实现 |
|---|---|
| `SKILL.md` | 180 行：任务定义 → 11 步可分支决策流程 → "何时加载哪个 reference" → 工具政策 → 证据规则 → 8 个硬停止 → 14 项自检 → 失败模式表 → 输出纪律 |
| 文本 vs 图像分支 | 先用 `document.py inspect` 判断每页是否可抽取文本；有文本层以文本为主、图为交叉验证；无文本走视觉路径并对每个结构做 `render.py` 自检；混合来源分别取证后对账 |
| 7 个渐进式 reference（636 行） | `visual-extraction` / `textual-extraction` / `reaction-association` / `rgroup-reconstruction` / `experimental-conditions` / `evidence-grounding` / `nitrone-3plus2` |
| 3 个错误经验库（192 行） | `stereochemistry` / `condition-inheritance` / `extraction-errors`：具体失败模式 → 检出 → 确定性修复 → 回归检查 |
| 契约副本 | `skills/chemdata/schemas/review-package.schema.json` 与 `contracts/` **字节一致**（有测试守护） |

三条核心反幻觉规则（工程化落实，不只是提示词）：

1. 每个已确认字段必须有证据锚点，或显式 `not_reported` + 告警；**页码永不臆造**（无 PDF 时只能标 `SEED_ROW_ANCHOR`）。
2. 任何数量值必须经 `normalize.py` 确定性解析（`<10%` ≠ 10；`n.r.` ≠ `n.d.` ≠ 0；`（2 steps）` → sequence 作用域）。
3. 八类不确定情形（结构不可读、文本与图冲突、立体化学不明、作用域歧义、SI 缺失……）一律 `needs_review` + flag，禁止猜测。

### 2.2 确定性化学工具（6 个脚本 / 38 个 CLI 子命令 / 4,106 行）

| 脚本 | 能力 | 实测 |
|---|---|---|
| `chemistry.py` | 校验、规范化、分子式、质量、InChI、反应校验、结构等价、子结构、MCS、molblock 互转 | RDKit 2026.03 |
| `normalize.py` | 温度/时间/产率/压力/浓度/当量/投料量；保留限定符与作用域；全角中文标点 | 真实语料 **295/297** 条可解析（修复前 6 条硬报错 + 29 条未解析） |
| `rgroup.py` | 模板展开、反向组装、反向 R 基、假原子识别 | 酯/酰胺 0.9 置信；[3+2] 成环反应**如实返回不可解**而非编造 |
| `render.py` | 分子/反应 SVG（`currentColor`、原子映射号、未映射原子标记、消毒） | 真实反应 SVG 输出 34 映射原子 |
| `document.py` | 页数、页文本、全文检索、sha256、PDF 体检（判断是否扫描件）、裁剪 | pypdf 真实抽取；无光栅器时返回 `provider_not_configured` |
| `ocsr.py` | UniParser Provider 适配（协议/重试/批量/裁剪/`--dry-run`） | 未配置时明确报错，**绝不编造结构** |

统一 JSON 信封 `{"ok":true|false,…}` + 闭合错误码集，可作为 Python API 直接 import。

### 2.3 Host 运行时（11 个工具 / 3,790 行 / 零依赖）

| 工具 | 子命令 | 说明 |
|---|---|---|
| `chemdata_chem` | 12 | RDKit 校验/规范化/比较 |
| `chemdata_normalize` | 7 | 单一 measure 确定性解析 |
| `chemdata_rgroup` | 4 | Markush 模板化学 |
| `chemdata_render` | — | 主题无关 SVG |
| `chemdata_document` | 7 | PDF/图像取证 |
| `chemdata_ocsr` | 3 | 结构识别适配（默认离线） |
| `chemdata_import` | — | 契约校验 + 写入不可变机器基线 |
| `chemdata_review` | 5 | **只读 + 仅可附加 agent note**；改数据一律拒绝 |
| `chemdata_export` | — | 5 种格式 + sha256 清单 |
| `chemdata_task` | — | 生成契约合法 TaskSpec（文件/目录 → 输入哈希） |
| `chemdata_feedback` | 4 | 错误分类/候选改进/训练集 |

其他运行时能力：

- **Skill 注册**：`ctx.skills.register({name:'chemdata', …, resourceBase})`，实测出现在会话 skill 目录。
- **存储**：`storageDomain` + `storage-json` 按记录落地 `~/.dsh/storages/chemdata_review/`（5 张表：review_packages / review_events / packages_index / feedback_candidates / export_jobs），原子写入、单写链、域内唯一。
- **审核服务**：ReviewEvent 应用 → 生成新 revision；模板修改**级联**把依赖实验重新置为 `needs_review`；VRPH = 已确认实验数 ÷ 人工审核小时；错误分类统计。
- **6 条数据不变量**在写入时强制：稳定 ID、证据或显式缺失、机器不可确认、基线不可变（r1 字节不变）、导出可回溯 revision、无证据的页锚必须带 `SEED_ROW_ANCHOR`。
- **RPC**（客户端 ↔ Host，9 个端点）：`reviews/list`、`review/get`、`review/apply`、`review/stats`、`review/reopen`、`render/template`、`chem/validate`、`document/text`、`export`；**owner-peer 门禁 fail-closed**，导出路径限制在工作区 `exports/` 内。
- **导出**：review-package / experiments / ml-dataset / rph / xlsx，附 manifest（paperId/runId/revision/sha256/行数），在本地语料上实测 p05 导出 14 行 JSONL+CSV；公开演示包为 6 行。
- **Python 桥**：绝对解释器、超时、进程树清理、stderr 尾部、错误映射，永不把异常直接抛给模型。

### 2.4 审核工作台（Client 半，单文件 2,633 行）

| 区域 | 实现 |
|---|---|
| 布局 | 顶部（面包屑 / 机器徽章 / `n/N` 进度 / 实时 VRPH / provenance / 导出）；三栏：条目录 · 证据 · 反应与数据 |
| 结构展示 | 模板 RDKit SVG（缓存、原子映射、未映射标记），共享骨架只审一次 |
| 证据 | 三种真实状态：页码+引文高亮 / **种子行锚点**（sheet+row+逐字单元格）/ 明确"来源未挂载"；**不渲染假证据** |
| 编辑 | 行内编辑、SMILES/Molfile 粘贴经 Host 校验（canonical/formula/stereo 预览）、模板改动提示"N 条将重新进入审核" |
| 键盘 | `A` 确认并前进 · `E` 编辑 · `R` 驳回（1–9 分类）· `D` 挂起 · `N` 跳过 · `S` 补录 · `J/K` 上下 · `?` 快捷键 · `Esc` 关闭；输入框内不触发 |
| 正确性 | **确认是两步的**：本地 pending → Host ack 后才置 `human_confirmed` 并计入 VRPH；失败回滚 + 可重试 + 显示服务端错误码 |
| 降级 | Host 不在时加载真实 p05 数据并显示 "MOCK DATA — 不持久化"，动作标注"模拟" |
| 样式 | 仅主题 token（`var(--dsw-alias-*)`）、暗色兼容、`<style>` 随组件卸载 |

### 2.5 契约层

`TaskSpec`（人类目标 → Agent）、`ReviewPackage`（Agent → 审核端）、`ReviewEvent`（人工行为 → 学习系统），JSON Schema draft 2020-12，共 380 行，附 6 条不变量与 ID/单位/锚点约定。

### 2.6 评测设施（benchmark，81 文件 / 22,394 行含数据）

- **三类接口**：`AgentRunner`（FixtureRunner 回放 / CommandRunner 子进程 / DshRunner 真调 `dsh headless`）、`PredictionAdapter`（→ 官方预测格式 / → 本地金标）、`BenchmarkScorer`（严格反应 F1、字段、运行健康）。
- **指标**：严格反应 Macro-F1（立体化学、一对一匹配、失败计 0）、Connectivity F1、反应召回、条件准确率、产率准确率（含限定符保留率）、失败反应召回、证据准确率、合法 JSON 率、Token、耗时、VRPH。
- **数据档位**：**公开 smoke = 1 任务 / 6 实验（p05 演示包）**；dev 5 任务（18 实验）与 release 10 任务（29 实验）属于**本地语料**（git-ignored，未发布），固定种子 `20261130` 的 5 dev + 10 release 划分；ChemRxn-Bench 以"声明但不可用"清单存在（0 假条目 + 解锁步骤）。
- **消融配置 13 个**：B00 / B01 / B02-S / B02 / B03 / B04 / B05 + 5 个注入错误变体 + smoke。
- **合成管线验证**：干净集全指标 1.000；注入 `<10%`→`10%` 时产率 0.9524、限定符 0.9524 而条件保持 1.0；立体交换只降严格 F1（0.9762）不动连通性；删一条实验 → 召回 0.9524 且列出缺失 ID；删证据 → 证据 0.9524。**报告全部标记 `mode:"synthetic-fixture"`、`notAModelResult:true`**。
- **诚实的空位**：B00–B05 均为 `blocked`，逐字记录原因；外部论文数字只作 `referenceOnly`，不进入聚合。

### 2.7 真实数据（本地语料；公开仓库只发布 6 条演示包）

本地语料：15 篇文献（DOI 来自工作簿）、47 个编号实验（49 个产物行）、17 个底物描述、19 对底物片段；产率限定符分布：数值 41、`<10%` 1、`54%（2 steps）` 1、`n.r.` 3、`n.d.` 1、缺失 3。p05 在本地语料中有 14 个实验 + 14 条逐行证据锚点；**公开演示包是其中 6 条**（entries 10–15，rows 13–18）。以上统计均在本地语料上测得，完整语料不随仓库发布。

---

## 3. 验证证据

| 类别 | 结果 |
|---|---|
| 自动化测试 | **281 全绿**：Host 104、Client 38、Python 139（0 skipped / 0 xfail）；另有 3 项存储 spec 守卫。此为本地语料在场时的历史测量；干净 clone 中需要本地语料的用例会带明确 reason 显式 skip |
| 语法/编译 | 24/24 JS `node --check`；`compileall` 通过 |
| 安装 | `install_bundle` → `application: applied`，0 warnings；`remove+install` 重载后仍正常 |
| Skill | 会话 skill 目录出现 `chemdata`（可被模型调用） |
| 工具 | `import`(本地语料 14/14/14；公开演示 6/6/6) · `stats`(ok) · `export`(本地 14 行 + sha256) · `render`(SVG) · `normalize`(全角修复后 ok) 均真机通过 |
| 权限 | Agent 调 `reopen` → `human_only_action`（无法自证确认） |
| 前端 | 客户端 slot 检查：`main/chemdata-review` 已注册且 `active` |
| 审计 | 独立审计员：0 P0 / 4 P1 / 10 P2 → 全部修复；另修复一个仅真机重载才暴露的存储缺陷 |

---

## 4. 完成度

| 版本 | 完成 | 说明 |
|---|---|---|
| V0.0.0 | 4/5 | 版本固定、许可核查、评测器、基线框架完成；官方数据集未获取（HF gated） |
| V0.0.1 | **5/5** | Skill + 工具 + 契约 + 原生注册 + 消融配置 |
| V0.0.2 | 4/5 | 自主工具/复用/预算/恢复完成；B03/B04 报告需模型跑分 |
| V0.0.3 | **5/5** | 工作台全部 8 项交互 + VRPH |
| V0.1.0 | 5/6 | 闭环/反馈/导出/发布完成；B05 独立测试报告待真实基线 |

**23/26（88%）**；未达成的 3 项全部是外部资源，不是代码。

### 未实现（按设计排除）

自研 OCSR 模型、OCR、ReactionSeek/RxnMiner Runtime、固定提取流水线、多用户服务器、RL 算法、大型知识图谱、RPH 机理推断（属于下游 RPH-P/C/F/T 的边界）。

### 外部阻塞（需你提供资源）

| 阻塞 | 影响 | 解锁 |
|---|---|---|
| headless profile 无 `DEEPSEEK_API_KEY` | B00–B05 无模型跑分 | 配置凭据；并把 bundle 装进该 profile |
| 本地无 15 篇 PDF/SI | 只有"种子行"证据，无页码+引文 | 放入项目目录后重新导入 |
| ChemRxn-Bench 需人工批准 | 无法与官方 RxnMiner 数字对标 | 申请 HF 访问，放 `upstream/` |
| 尚无真人审核记录 | VRPH 无实测值（本地语料 p05 仍 14×pending；公开演示为 6×pending） | 在 Workbench 审一轮 p05（约 6 分钟） |

---

## 5. 怎么用

1. **看界面**：刷新 Harness 页面 → 侧边栏 **Chem Data Review**（首次安装后需要刷新以加载客户端文件）。
2. **审一轮**：`A` 确认并前进；遇到 `<10%` 这类限定符用 `E` 改，`R` 驳回并选错误类别。
3. **让 Agent 干活**（新会话）：直接说"用 chemdata 把这个文件夹里的文献提取成 ReviewPackage"，模型会加载 skill 并调用工具；也可显式调 `chemdata_task` / `chemdata_import` / `chemdata_export`。
4. **导出**：`chemdata_export {format:"ml-dataset", paperId:"p05"}` → `~/.dsh/.../exports/p05/.../manifest.json`（公开演示导出 6 行；本地语料导出 14 行）。
5. **跑评测**：`python benchmark/run.py --config benchmark/configs/smoke-fixture.json` → `score.py` → `compare.py`（该 config 回放本地 `recorded/` 夹具；公开 smoke 清单也可直接用演示包回放，见 `tests/regression/test_run_pipeline.py`）。
6. **卸载**：`plugin_manager {action:"remove_bundle", target:"dsh-plugin-chemdata"}`。

---

## 6. 关键设计决策

| 决策 | 原因 |
|---|---|
| 纯手写 JS，无构建、零 runtime 依赖 | profile 内无法可靠 bare-import `@deepseek-ai/*`，桌面版在 app.asar 内；模板证明未编译文件可直接加载 |
| 单一 bundle（skill + tools + UI） | 用户只需要装一个插件；DSH 负责 Agent Loop |
| 机器不可确认、基线不可变 | 科研数据的可信边界；审计可追溯 |
| 无 PDF 时用"种子行锚点"而非编造页码 | 宁可证据等级低，也不造假 |
| 报告区分 synthetic / blocked / referenceOnly | 避免把管线验证误读为模型能力 |
| 上游代码：ReactionSeek（MIT）可复用；RxnMiner 无许可证 | 只重述方法、不复制代码；`THIRD_PARTY_NOTICES.md` 明列义务 |

---

## 7. 已知风险 / 遗留

1. **前端仅经 slot 与单测验证**，未做真人视觉走查（没有浏览器截图能力）；主题 token、焦点、暗色需你刷新后实际看一眼。
2. **RPC 的"非 owner 对端"未在真实网络路径验证**（本 profile 只有 owner 主体）；单元测试覆盖 fail-closed 分支。
3. **OCSR/OCR 依赖外部 Provider**；未配置时工具明确报错（这是设计而非缺陷）。
4. **Benchmark 指标非官方逐字节兼容**：官方 scorer 在 gated 数据集内，当前是按论文方法重实现（`docs/BENCHMARK.md` 已声明差异）。
5. 存储"域已打开"竞态已加 close+retry 与诊断字段，但只在单进程内验证过。

---

## 8. 文件地图

```
dsh-plugin-chemdata/
├── index.js                       bundle 入口（ESM）
├── cordis.patch.yml               Loader patch（insert chemdata）
├── package.json                   exports / dsh.bundle / dsh.client / engines.dsh
├── src/                           11 文件，3,790 行（tools/store/review/rpc/feedback/export/python/schema/skill）
├── client/client.js               2,633 行（单文件 classic script + React.createElement）
├── skills/chemdata/               SKILL.md + references(7) + lessons(3) + scripts(6, 4,106 行) + schemas
├── contracts/                     3 份冻结 schema + 约定（380 行）
├── benchmark/                     8 模块 + scorers(3) + adapters(2) + 13 configs + 5 manifests + 6 reports + 真实数据
├── tests/                         42 文件，4,644 行（contracts/review/chemistry/skill/regression/ui）
├── docs/                          12 文件，829 行（API 简报、UX、BENCHMARK、DATA_NOTES、UPSTREAM_MAP、DETAIL、VERIFICATION）
├── upstream.lock.json             上游版本与许可快照
├── THIRD_PARTY_NOTICES.md         第三方义务
├── README.md / TRACKER.md         使用说明 / 26 项任务清单
└── LICENSE                        MIT（第三方位另行声明）
```
