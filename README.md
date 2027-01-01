# ChemEx · P6-C

[104 篇统一精炼、原十篇逐条对照及离线查询](docs/unified_104.md)

[硝酮与氧化腈 [3+2] 实测、反应中心映射和批量复现](docs/cyclo32_results.md)

[面向 1,000+ 篇的 Agent 提取设计与离线查询原型](docs/agent_extraction.md)涵盖缓存、查表、篇内检索和两批样本回放。第 8 节提供试用命令。

[MCS 批量运行、CPU 与 GPU 实测及自研路线](docs/mcs_runtime.md)说明当前可用的缓存、并行核验、待复核状态和回退方式。

[MCS 加速与立体核验修改方案](docs/mcs_infrastructure.md)提供 625 对反应的并发实测、环约束剪枝实验和分批上线步骤。

| 目录 | 职责 |
|---|---|
| tools/ | PDF、MolParser、OPSIN、结构处理、HRMS 与缓存 |
| state/ | 按论文保存 SQLite 台账、节点、证据、候选、任务和人工裁决 |
| engine/ | 反应图校验、五层逐步核验、SI 绑定、三灯分级和验收 |
| workbench/ | 8765 统一审核工作台、Ketcher、生产库和提升器 |

所有命令都在 Phobol 根目录执行。宿主 Agent 加载 [chemex-extract-paper](skills/chemex-extract-paper/SKILL.md) 和按需加载 [chemex-review](skills/chemex-review/SKILL.md)。宿主看图并作判断，本地工具不调用模型服务。
工具层不依赖上层，状态层不依赖规则层，规则层不依赖工作台。
共享路径在 paths.py。兼容入口仍支持 python -m chemex.tool_cli。

## Windows、WSL 与 Linux

下文 `RUN` 代表当前平台的启动器。请求文件及 `--root` 建议使用项目相对路径，避免跨操作系统传递绝对路径。

| 平台 | 入口 | 解释器 |
|---|---|---|
| Windows | `.\chemex-run.cmd doctor` | 项目根 `.venv\Scripts\python.exe` |
| WSL 复用 Windows 环境 | `./chemex-run doctor` | 无 Linux 环境时调用上述 exe，要求会话允许 Windows 互操作 |
| 原生 Linux 或 WSL 隔离验收 | `CHEMEX_LINUX_PYTHON=/path/to/venv/bin/python ./chemex-run doctor` | 优先选显式解释器，其次查找已有的 `.venv/bin/python` |

本项目的 Linux 隔离验收使用项目外 Python 3.12。勿在 Windows 的虚拟环境中安装 Linux 依赖。核心 PDF 和结构工具依赖见 `code/chemex/pyproject.toml`。独立 Linux 环境可用该环境的 `python -m pip install -e './code/chemex[visual-review,unified-report]' -e ./code/litrxn pytest` 准备基础依赖。三栏图还需本地 Chromium 与 Ketcher 资源。完整视觉集成和特定 RDKit 版本测试另需对应依赖。

WSL 调用 Windows 时优先使用可用的 `/run/WSL/1_interop`，只影响该次进程，可用 `CHEMEX_WSL_INTEROP` 指定当前会话的有效套接字。禁用互操作的环境使用原生 Linux。启动器探测项目外可写临时目录，Windows 默认目录不可写时尝试 LocalLow。不会改系统设置或重复执行提交。

## 宿主三轮精读

```powershell
$run = ".\chemex-run.cmd"
$paper = "W2023729038"
& $run tool si-digest --paper-id $paper --compact
& $run tool si-index --paper-id $paper --compact
& $run tool si-recall --paper-id $paper --input recall.json
& $run tool reconcile --paper-id $paper --input observations.json --compact
& $run tool stereo-review --paper-id $paper --input structures.json
& $run tool discover-local --input search.json
```

请求是 UTF-8 JSON 对象，`--input -` 接收标准输入。以下为工作缓存用法，正式提交沿用技能契约。

1. **建档**。按 `next_cursor` 传 `--cursor` 翻页到底。批量预建用 `si-digest --paper-ids ID1,ID2 --workers 4`。精简段落为 `[ref, kind, quote]`。索引按 `kind` 选 `compounds`、`procedures` 或 `experiments`，只标候选。遇到 `main_first` 或 `thin_pages` 查原图。
2. **定向回读**。例如 recall.json 写 `{"label":"Table 1, entry 9[a]","field":"raw"}`。也可按 GP、实验编号、化合物标识、`terms`、`refs`、物理页或段落类型检索。用 `field` 指定 `hrms` 或 `stereo`。中性单分子 `smiles` 可给出质量候选，`MASS_ONLY` 和放宽前缀的 `UNVERIFIED_QUALIFIER` 均须核对原文。
3. **双向查漏**。observations.json 含 `si`、`main` 两组观察，可加 `procedures` 和 `compounds`。或带 `si_handle`，仅按实验 `id` 提供 `si` 补丁。每条用独立 `id`、有序 `product_cids` 或 `reaction_id`、`refs` 或 `evidence`。把宿主读到的 `yield_raw`、`ee`、`temperature` 等放进 `fields`，通法写 `procedure_id`。候选值不会自动升为事实。逐项复核 `aligned`、`si_only`、`main_only` 及冲突。
4. **立体核验**。structures.json 的 `items` 沿用 verify-batch 的 `reactants`、`products` 结构数组，另给等长 `product_cids`、`main` 和 `si` 裁片列表。每片含 `doc_id`、从 1 起的 `page` 和 PDF 点坐标 `bbox`。多产物可按 `cid` 选图。默认返回需复核项，`all:true` 展示全部，`render:false` 仅计算。合图取每栏首张，其他图见 `views`。缺图或归属存疑仍需回读。
5. **文献发现**。search.json 示例为 `{"terms":["nitrone","cycloaddition"],"all_terms":true,"seeds":["W4401793206"],"unreviewed":true,"limit":10}`。标题与摘要命中集合并入引用、被引邻居，可按 `exclude`、`year_min`、`year_max`、`local_only` 过滤。全文标记和提取登记分开。已登记实验文献用 `registered_only`，只找有 SI 的登记文献用 `has_si`。正式读入仍核对清单与 PDF 哈希。保留 LitScout 的标签写权。

同篇复用 `--root`，默认 `.cache/chemex/host-agent`。用 `handle` 读取固定快照，源文件改变后去掉它再请求。摘要、索引、对齐和立体复核可用 `since` 传上次句柄，仅返回变化和删除信息。SI 三个命令共享同一份原文快照。跨轮只传通法编号、实验差异及待核图。

`RUN test code/chemex/tests -q` 使用项目外临时目录。用 `RUN regression --root .cache/chemex/new-comparison --workers 6` 写入一个尚不存在的目录。comparison.json 分别记录 P6-C 十篇 SI 的文字复原、字符数、缓存与 HRMS 差异，以及统一快照另一组十篇 373 行的结构回放。命中历史页码和质量只能验证检索。模型端缓存、整篇提取完整性与人审结果需分别衡量。

## 跨仓补件与分篇复查

在根目录用 `RUN litrxn replenish --workbook --workers 6` 重放已有统一快照。也可单独运行 `RUN tool cohort-review --root .cache/chemex/scale/local --input request.json`，请求示例为 `{"catalog":".cache/chemex/host-agent/catalog.json","workers":6,"workbook":true}`。导出工作簿需要 XlsxWriter。独立重放只使用给定的本地 PDF，不会主动获取 SI。

以 `review.json` 中各篇的 `handle` 打开 `papers/<handle>.json`。保留历史反应有序产物槽、复算结果、宿主草稿、实验候选、通法、未关联项和正文页定位。使用同一批次目录与 `si_handle` 定点召回原文。报告中 `exact` 和质量复算仅统计历史行，`host_rows` 单列。稿件来源与哈希核验失败时先检查源文件。不能据此更新正式清单、签字或解冻。

## 递归草稿与兼容入口

使用 `--mode recursive` 保存宿主草稿。按技能指定 `--state-root .cache/chemex/host-agent/skills` 并在后续命令中保持一致。旧草稿未显式指定时位于 `.cache/chemex/recursive/skills/<paper_id>/state.sqlite3`。每篇只设一位写者。以下为兼容已有草稿的调用示例。

```powershell
$py = ".\.venv\Scripts\python.exe"
$draft = @("--paper", "W2968626954", "--mode", "recursive")
& $py -m chemex skill-init @draft
& $py -m chemex skill-commit @draft --payload draft.json
& $py -m chemex skill-next @draft --since 0 --limit 10
& $py -m chemex skill-next @draft --focus T3-16
& $py -m chemex skill-audit-view @draft
& $py -m chemex.tool_cli analyze-reaction --reaction "C=CC=C.C=C>>C1=CCCCC1"
```

从初始化结果取 `revision` 和文件 ID。以下示例在空草稿提交一条负例。文件 ID 占位符应替换为返回的主文 ID。

```json
{"paper_id":"W2968626954","revision":0,"items":[
  {"id":"T3-16","group":"T3","reactants":["1a","2q"],"products":[],
   "outcome":"not_formed","yield_raw":"N.R.","notes":"target 3aq",
   "evidence":[{"doc_id":"<main doc_id>","page":4,"quote":"3aq, N.R."}]}
]}
```

- 可用 `--payload -` 从标准输入读取。顶层可用 `item` 或 `items`。每个元素独立入账，一组关联修改可作为嵌套数组原子提交。每篇一个写入者。同一版本同内容重试会返回 `replayed`。混合结果退出码 1，请查看 `results` 并只修订失败项。已有项按 ID 顶层合并，列表和对象整体替换。组 ID 不可改，过期版本被拒绝。
- `evidence` 至少一条。页码按 PDF 物理页从 1 开始，`bbox` 是左上原点 PDF points 的 [x0,y0,x1,y1]，`quote` 按规范化文本定位。区域合法性不代表引文语义正确。可附 `field_path`。物种可以写标签字符串或含 `label` 的对象，另可给 `smiles`、`node`、`role`、`amount`、`drawn`。同组显式共享节点时必须一致。保留多产物顺序与参与次数，`step` 从 1 开始。无实际产物的 `not_formed` 使用空数组，目标写在备注里。其余结果支持 `formed`、`trace`、`complex_mixture` 或 null。
- `conditions` 可含原文 `conditions_raw` 和有序阶段。保留 `yield_raw`、`yield_scope`、`selectivity`、`notes`。反应名 `reaction_type` 可省略。推断另写 `inference`，疑点放入字符串列表 `issues`。可选 `hrms` 仅用于单一产物，含从 0 起的证据索引 `ref`、`adduct`、`observed_mz` 和可选 `observed_formula`，须有实测 found 引文。冲突保留待查。两个端点都有完整候选时本地执行 step-verify。经验规则只做诊断。
- `skill-next` 支持 `--cursor`、`--limit`、`--since` 和 `--focus`。审计返回未引用的页码，不能据此判断实验是否齐全。草稿不自动取得来源等级、人工裁决或 M4 权限。原有审核与发布要求不变。
- `analyze-reaction` 对照实际端点，支持 `--full`、可选 `--template` 和批量 `--batch`。批量记录用 `reaction` 或 `reactants` 与 `products`。OPSIN 优先使用 `CHEMEX_OPSIN_JAR`，其次查找工作区 `.cache/chemex/opsin/opsin-cli.jar` 和 `data/assets/opsin/opsin-cli.jar`，最后兼容原有路径。

## 既有 P6-C 台账与预检

```powershell
$py = ".\.venv\Scripts\python.exe"
$paper = "W2023729038"
& $py -m chemex skill-init --paper $paper --p6c
& $py -m chemex skill-next --paper $paper
& $py -m chemex.tool_cli --help
```

示例 ID 已存在，默认续跑。根据返回的任务查看原图和 SI，把对应 JSON 写入任务指定路径。
将 $payload 设为该路径，按批循环提交并查看下一组任务。完整协议见 skills/chemex-extract-paper/SKILL.md。

```powershell
& $py -m chemex skill-commit --paper $paper --payload $payload
& $py -m chemex skill-next --paper $paper
& $py -m chemex skill-audit-view --paper $paper
& $py code\chemex\scripts\p6_acceptance.py --precheck --strict
```

CHEMEX_P6C_STATE_DIR 默认指向 data/reactions/p6c_state。每篇使用 skills/<paper_id>/state.sqlite3。
生产库 CHEMEX_PROD_DB 默认指向 data/reactions/chemex.sqlite3。两个目录的写入职责分开。
缓存位于 .cache/chemex。禁止改动或移动 dsh-plugin-chemdata。

预检覆盖旧缓存、逐步槽位、绿色步骤核验、已报道 HRMS 绑定率和立体审计。
已报道绑定率按 MATCH / (MATCH + MISMATCH + UNBOUND) 计算，要求至少 90%。
有明确证据的 NOT_REPORTED 排除在该分母外。质量不符为 RED。全局覆盖率只作观察。

## 统一工作台与人工签字

双击根目录 start_review.bat，或运行下列命令。

```powershell
& $py -m chemex editor --port 8765
```

- [统一工作台](http://127.0.0.1:8765/?review=1) 是唯一审核前端（独立单页盲检与 37 卡 M4 盲检门禁已于 2027-01-01 退役）。左侧显示原文和证据，右侧显示反应与条件；点击“返回列表”可按论文、候选状态、灯色和结构来源筛选。旧布局参数自动移除，原论文和反应链接继续有效。
- 默认审核库为 `data/unified_reactions`（101 篇 / 3,748 条，全部开放人工审核）。`chemex editor` 在未设置 `CHEMEX_P6C_STATE_DIR` 时自动选它，并在存在时挂载 `.cache/chemex/v23_review`；旧 `/blind` 仅 302 跳到 `/?review=1`。
- [健康检查](http://127.0.0.1:8765/health) 应显示 version 为 P6-C。若仍为旧服务，先关闭旧 ChemEx 审核进程，再启动工作台。
- 旧 `blind_review_all10/` 与 `p6c_state/` 作为受保护档案原样保留，不再参与审核，也不得手改 M4 状态。
- 已有人工裁决的统一库不能随意重建：`build_unified_library.py` 默认拒绝（除非先备份并显式 `--allow-rebuild-reviews`）。

## 正式入库与 LitRxn

审核通过、修订后通过、拒收分别追加到各论文 human_reviews。
提升器只导入前两类，按 paper_id 与 graph_edge_id 去重，保留图像、来源层级与核验证据。
下游通过 v_reactions_v1 读取。每次发布选用新的 version。

```powershell
& $py -m chemex.p6c_promote --state-dir data\reactions\p6c_state --prod-db data\reactions\chemex.sqlite3
& $py -m litrxn stats --json
& $py -m litrxn vault refresh
& $py -m litrxn freeze --project phorbol --version P6C_001
```

任一命令失败应停止后续步骤。笔记位于 vault/30_Reactions，导出位于 data/exports/verified_only。

注意：`p6c_promote` 目前仍只接受旧的 `data/reactions/p6c_state`（该来源库保持冻结）；统一库 → `verified_only` 的新出口尚待接线，不要把上面的命令指向 `data/unified_reactions`。

## 测试、进度与同步

```powershell
.\chemex-run.cmd test code/chemex/tests -q -rs
.\chemex-run.cmd test code/chemex/tests/test_p6c_pipeline.py -q
& $py -m chemex.workbench.progress
& $py code\chemex\skills\sync_skills.py
& $py code\chemex\skills\sync_skills.py --check
```

隔离回归测试复制论文状态库，模拟审核，使用 --staging 提升至临时库，再运行 LitRxn 统计、笔记刷新与导出。
生产库、旧盲检档案和正式裁决不能作为测试写入目标。
同步命令需要 .agents/skills 写权限，会将退役的两套指引移至 archive/skills。
工作区只读时可用 --workspace 指定临时目录演练。历史说明见 CHANGELOG.md。
