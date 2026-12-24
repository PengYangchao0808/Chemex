---
name: litscout-run-and-review
description: 跟踪 LitScout 文献入库和 ChemEx P6-C 抽取、审阅与正式发布的进度。
---

# 文献与反应进度

在 Phobol 根目录运行。按任务实际范围更新进度，保留已有错误记录。
开始时探测 8765，按需打开进度页。逐篇静默刷新，结束时刷新 vault。
使用 -NoObsidian 可全程避免打开窗口。

```powershell
$hook = ".agents\skills\litscout-run-and-review\scripts\workbench_hook.ps1"
& $hook -Phase start -Task "P6-C 单篇提取" -Total 1
& $hook -Phase progress -Done 1 -Total 1 -Stage "ChemEx P6-C 抽取" -Current $paper
& $hook -Phase finish -Status success -Done 1 -Total 1 -Summary "已进入待审队列"
```

每次写入 03_obsidian_vault/00_Live_Progress.md 前调用根解释器运行 chemex.workbench.progress。
按以下口径展示两类数据。

- 02_reactions/p6c_state/skills/*/state.sqlite3 中尚无正式裁决的图边计入待审。
- 02_reactions/chemex.sqlite3 的 v_reactions_v1 中 review_status 为 human_confirmed 的记录计入生产库确认数。

计数失败需显示不可用。抽取量、已裁决量、生产确认量分别展示。
从 LitScout 获取论文和 SI 后使用 chemex-extract-paper，交给 8765 的 chemex-review。
冻结期间不做生产提升。失败时以 -Status failed 和 -Errors 记录原因。
