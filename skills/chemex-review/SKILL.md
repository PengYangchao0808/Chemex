---
name: chemex-review
description: 使用 8765 统一主工作台复核 P6-C 图并提升已确认步骤。
---

# P6-C 审核

在 Phobol 根目录运行 Windows 的 `.\chemex-run.cmd editor` 或 Linux 和 WSL 的 `./chemex-run editor`。使用项目授权的环境。
访问统一主工作台 http://127.0.0.1:8765/?review=1 。独立单页盲检与 37 卡 M4 盲检门禁已于 2027-01-01 退役；`/blind` 仅 302 跳回主工作台。
只启动一个服务。人工审核是唯一签字入口，禁止代签或绕过 8765。

1. 审核库固定为 `data/unified_reactions`（`chemex editor` 默认；101 篇 / 3,748 条）。在「返回列表」按论文、三灯、来源层级筛选。对照原图裁片、HRMS 摘录和逐步反应图。
2. Ketcher 修改后复核五层 step-verify、stereo_audit、条件及产率；标注的 RDKit 候选图只作辅助判断。
3. 仅由审核人点击 Confirm、Edit & Confirm 或 Reject，并填写拒收原因。
   每次裁决追加到该论文 human_reviews，保留原始机器记录。
4. 只有已确认和修订后确认的步骤可以进入生产库。检查提升数和 LitRxn 统计。
5. 审核开始后不要重建 `data/unified_reactions`：builder 会拒绝（除非先备份并显式 `--allow-rebuild-reviews`）。旧 `data/reactions/p6c_state` 与 `blind_review_all10/` 只读封存。

导出仍以 `code/chemex/README.md` 为准；每次发布使用未占用的 version。禁止把演练结果移入正式目录。
