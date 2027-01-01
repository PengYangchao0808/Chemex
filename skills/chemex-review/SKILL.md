---
name: chemex-review
description: 使用 8765 统一工作台复核 P6-C 图、完成真实盲检并提升已确认步骤。
---

# P6-C 审核

在 Phobol 根目录运行 Windows 的 `.\chemex-run.cmd editor` 或 Linux 和 WSL 的 `./chemex-run editor`。使用项目授权的环境。
访问 [盲检](http://127.0.0.1:8765/blind) 或 [三栏审核](http://127.0.0.1:8765/?review=1)。
只启动一个服务。M4 冻结时仅预览和复检，禁止代签。

1. 人工完成 25 条随机样本和 12 条高风险样本。不要把机器判定暴露在盲检页。
2. 人工答完后运行 `.\.venv\Scripts\python.exe -m chemex.scripts.p6c_finalize`。
   失败时检查缺失答案、样本版本和预检报告。不得手改 m4_state。
3. 正式接管前确认旧生产库已另行备份、归档并初始化。
4. 在三栏页按论文、三灯、来源层级筛选。对照裁图、HRMS 摘录和逐步反应图。
5. Ketcher 修改后复核五层 step-verify、stereo_audit、条件及产率。
   标注的 RDKit 候选图只用于辅助判断。
6. 仅由审核人点击 Confirm、Edit & Confirm 或 Reject，并填写拒收原因。
   每次裁决追加到该论文 human_reviews，保留原始机器记录。
7. 只有已确认和修订后确认的步骤可以进入生产库。检查提升数和 LitRxn 统计。

```powershell
$py = ".\.venv\Scripts\python.exe"
& $py -m chemex.p6c_promote
& $py -m litrxn stats --json
& $py -m litrxn vault refresh
& $py -m litrxn freeze --project phorbol --version P6C_001
```

每次发布使用未占用的 version。禁止把演练结果移入正式目录。
