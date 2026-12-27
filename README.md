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
| workbench/ | 8765 双栏审核、盲检、Ketcher、生产库和提升器 |

所有命令都在 Phobol 根目录执行。只用根目录的虚拟环境。
工具层不依赖上层，状态层不依赖规则层，规则层不依赖工作台。
共享路径在 paths.py。兼容入口仍支持 python -m chemex.tool_cli。

## Agent 自主草稿（可选）

使用 `--mode recursive` 可绕过固定角色和反应类别要求。默认仍走原流程。草稿独立存放于 `.cache/chemex/recursive/skills/<paper_id>/state.sqlite3`。不使用生产目录，不能强制重置。需要 LitScout 实验清单、原始 PDF、PyMuPDF 和 RDKit。在仓库根目录使用已安装 ChemEx 的环境或把 `code` 加入 PYTHONPATH。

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

## 单篇提取与预检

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

- [盲检](http://127.0.0.1:8765/static/p6c_blind_review.html) 使用同一服务。既有样本保存于 blind_review_all10。不要重抽或覆盖已答记录。
- [双栏工作台](http://127.0.0.1:8765/?review=1) 左侧显示原文和证据，右侧显示反应与条件。点击“返回列表”可按论文、候选状态、灯色和结构来源筛选。UI 1.1.0 起旧布局参数自动移除，原论文和反应链接继续有效。
- [健康检查](http://127.0.0.1:8765/health) 应显示 version 为 P6-C。若仍为旧服务，先关闭旧 ChemEx 审核进程，再启动工作台。
- 预检不会解冻。人工完成 25 条随机与 12 条高风险盲检后，运行下列命令。缺失答案或未达标时停止上线。

```powershell
& $py -m chemex.scripts.p6c_finalize
```

解冻后按项目要求单独归档旧生产库，确认所有 SQLite 写入者已关闭，并初始化新库。
本次工程迁移保留原有草稿库。提升器不会自动清空它。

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

## 测试、进度与同步

```powershell
& $py -m pytest -q -rs
& $py -m pytest code\chemex\tests\test_p6c_pipeline.py -q
& $py -m chemex.workbench.progress
& $py code\chemex\skills\sync_skills.py
& $py code\chemex\skills\sync_skills.py --check
```

隔离回归测试复制论文状态库，模拟审核，使用 --staging 提升至临时库，再运行 LitRxn 统计、笔记刷新与导出。
生产库、盲检答案和正式裁决不能作为测试写入目标。
同步命令需要 .agents/skills 写权限，会将退役的两套指引移至 archive/skills。
工作区只读时可用 --workspace 指定临时目录演练。历史说明见 CHANGELOG.md。
