# ChemEx · P6-C

| 目录 | 职责 |
|---|---|
| tools/ | PDF、MolParser、OPSIN、结构处理、HRMS 与缓存 |
| state/ | 按论文保存 SQLite 台账、节点、证据、候选、任务和人工裁决 |
| engine/ | 反应图校验、五层逐步核验、SI 绑定、三灯分级和验收 |
| workbench/ | 8765 三栏审核、盲检、Ketcher、生产库和提升器 |

所有命令都在 Phobol 根目录执行。只用根目录的虚拟环境。
工具层不依赖上层，状态层不依赖规则层，规则层不依赖工作台。
共享路径在 paths.py。兼容入口仍支持 python -m chemex.tool_cli。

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

- [盲检](http://127.0.0.1:8765/blind) 使用同一服务。既有样本保存于 blind_review_all10。不要重抽或覆盖已答记录。
- [三栏工作台](http://127.0.0.1:8765/?review=1) 默认按黄、红、绿排序。支持按论文、灯色与来源层级筛选。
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
