# p05 迁移锚点核验（Lead 实测，2026-12-01）

迁移门禁要求：「`p05` 六条都可审、原字段与原锚点完整」。本文件是主控在实施前对**真实工作簿**做的独立核验，
不依赖任何 Agent 产出。

## 核验对象

| 项 | 值 |
|---|---|
| 公开包 | `benchmark/fixtures/nitrone-3plus2/paper-p05.review-package.json`（15 687 B，`schemaVersion 0.1.0`，`runId B02-p05-r1`，`revision 1`） |
| 源工作簿 | `E:\Calculations\AI4S_ML_Studys\Phobol\[3+2]dataset-20261130.xlsx`，单表 `Sheet1`，51 行 × 11 列 |
| 核验工具 | openpyxl（`data_only=True`） |

## 结论 1 · 六条 seed-row 锚点全部成立

| experiment | entryLabel | evidence | sheet | row | 工作簿 B 列（entry） | 工作簿 A 列（DOI） |
|---|---|---|---|---|---|---|
| `exp_10` | 10 | `ev_row13` | Sheet1 | 13 | `10` ✓ | `10.1021/jacs.6b13401` |
| `exp_11` | 11 | `ev_row14` | Sheet1 | 14 | `11` ✓ | （空） |
| `exp_12` | 12 | `ev_row15` | Sheet1 | 15 | `12` ✓ | （空） |
| `exp_13` | 13 | `ev_row16` | Sheet1 | 16 | `13` ✓ | （空） |
| `exp_14` | 14 | `ev_row17` | Sheet1 | 17 | `14` ✓ | （空） |
| `exp_15` | 15 | `ev_row18` | Sheet1 | 18 | `15` ✓ | （空） |

**判定**：`entryLabel == row - 3` 在六条上恒成立；每条 `evidenceRefs[0]` 指向的 `row` 都命中入口标签一致的
真实行。锚点是**可验证的出处**，不是编造。V2 迁移保留 `{kind:"seed_row", sheet:"Sheet1", row:<13..18>}` 合法。

## 结论 2 · 产率字段可逐条复现

公开包 `outcomes[*].yield`：

| outcome | experiment | raw | operator | value | basis / scope |
|---|---|---|---|---|---|
| `out_10` | `exp_10` | `n.r.` | `not_reported` | — | `not_reported` / `not_reported` |
| `out_11` | `exp_11` | `35%` | `=` | 35 | `not_reported` / `not_reported` |
| `out_12` | `exp_12` | `29%` | `=` | 29 | `not_reported` / `not_reported` |
| `out_13` | `exp_13` | `32%` | `=` | 32 | `not_reported` / `not_reported` |
| `out_14` | `exp_14` | `34%` | `=` | 34 | `not_reported` / `not_reported` |
| `out_15` | `exp_15` | `35%` | `=` | 35 | `not_reported` / `not_reported` |

工作簿第 13–18 行 I/J 列与上表一致（第 13 行 J 列为 `n.r.`；14–18 行为 `0.35 / 0.29 / 0.32 / 0.34 / 0.35`，
即 35% / 29% / 32% / 34% / 35%）。**V2 迁移必须原样保留 `raw` 与 `operator`，不得把 `n.r.` 变成 `0`。**

## 结论 3 · 模板没有可渲染结构，V2 不得凭空造 molblock

`templates[0] = {templateId: tpl_nitrone_3plus2, label, revision: 1, notes}` —— **只有标签，没有反应式结构**。
因此 V2 `Paper.templates` 必须为 `[]`，`Reaction.template_ref` 为 `null`；任何试图合成 molblock 的做法都是伪造。
模板对齐能力（W2-A）在 p05 上应诚实返回 `no_match`，而不是「找到模板」。

## 结论 4 · 结构只出现在证据文本里

`exp_10` 的 `ev_row13.text` 含 `C13`（底物 SMILES）与 `D13`（产物 SMILES）两个字符串。这属于
**工作簿证据文本中的 SMILES**，按 3.1 规定：只有 V1 已有关联的结构才能作为结构字段导入，这些字符串
「继续可见，等待显式审核提取」。因此迁移后：
- `reactants[].structure.state = "unresolved"`（不是 `reported`，因为 V1 未把它作为结构化字段关联）
- 证据 `quote` 保留 C13/D13 原文，审核员可据此手工确认
- `source_crops: []`（无 PDF，正确）

## 顺带核实 · `<10%` 限定产率的真实来源

工作簿第 11 行（entry 8）I 列为 `<10%`。该行**不在**公开的六条子集里，因此限定产率的黄金样例
（W0-A 的 `quantified-yields` fixture）应取自此处真实单元格，而不是凭空构造。已通知 Contract-Agent 可用此值。

## 复现命令

```powershell
$py='C:\Users\彭扬超\.dsh\dsh-runtimes\dsh-primary-runtime\dependencies\python\python.exe'
$env:PYTHONIOENCODING='utf-8'
& $py -c "import openpyxl,json,pathlib; ..."   # 见本文件表格推导过程
```
