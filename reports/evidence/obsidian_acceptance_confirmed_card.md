---
type: reaction
reaction_id: "RXN-644037"
paper_id: "p1"
base_revision: 1
review_status: "human_confirmed"
structure_status: "valid"
reaction_smiles: "C=C>>CC"
outcome: "product"
yield_raw: "82%"
yield_value: 82
yield_type: "isolated"
yield_scope: "single_step"
yield_lower: 82
yield_upper: 82
solvent: "THF"
temperature_c: 25
time_h: 2
dr: null
ee: 91
notes: "Obsidian 分屏验收：字段+SMILES 人工复核（可丢弃副本）"
---

# RXN-644037 · Test nitrone cycloaddition

> 只读展示卡：本页不接受编辑。人工修改一律在右侧「审核工作台」提交，保存成功后本卡与结构图自动重绘。

- 文献：**p1** · 层级：Tier-1 · 角色：key_step
- 定位：test key step · 结构状态：**valid**
- 审核状态：**human_confirmed** · revision：`1`
- 打开审核工作台：<http://127.0.0.1:8765/?rxn=RXN-644037>（先在本机运行 `start_review.bat` 或 `python -m chemex editor`）

## 原文证据

#### MAIN p.1 · text · `yield_raw` · [原文跳转](<../../acceptance_papers/p1/paper.pdf#page=1>)

![[90_Assets/Reactions/RXN-644037/evidence-01.png|520]]

> Intramolecular nitrone cycloaddition gave product in 78% yield.


## RDKit 反应结构图（矢量 SVG）

![[90_Assets/Reactions/RXN-644037/structure-89acfa9fb87c.svg|520]]

## 当前字段（只读）

| 字段 | 当前值 |
|---|---|
| 产率原文 | 82% |
| outcome | product |
| 产率数值 | 82 |
| yield_type | isolated |
| yield_scope | single_step |
| 产率下限 | 82 |
| 产率上限 | 82 |
| 溶剂 | THF |
| 温度 °C | 25 |
| 时间 h | 2 |
| dr | — |
| ee | 91 |
| notes | Obsidian 分屏验收：字段+SMILES 人工复核（可丢弃副本） |
| reaction SMILES | C=C>>CC |

## 化学校验与边界

- flags: `["CALCULATION_INPUT_INVALIDATED"]`
- 作者环描述：test only
- ring_assignment：test only
- formed_ring_sizes / target_carbocycle_sizes：[] / []

## 版本与哈希

- structure_hash: `89acfa9fb87c58c1c8ee29131c9371437b951d3a3a3d5ef7ab4ba035db8dc44a`
- machine / reviewed payload SHA-256: `0784e49dc3aa1212…` / `804be29d91f7d7b3…`
