---
type: reaction
reaction_id: "RXN-068133"
paper_id: "W2012220063"
base_revision: 1
review_status: "human_confirmed"
structure_status: "valid"
reaction_smiles: "C=C[C@@H]1OC(C)(C)O[C@@H]1C(COC(c1ccccc1)(c1ccccc1)c1ccccc1)=[N+](C)[O-]>>CN1O[C@H]2C[C@@]1(COC(c1ccccc1)(c1ccccc1)c1ccccc1)[C@H]1OC(C)(C)O[C@@H]21"
outcome: "product"
yield_raw: "75%"
yield_value: 75
yield_type: "crude"
yield_scope: "single_step"
yield_lower: 75
yield_upper: 75
solvent: null
temperature_c: null
time_h: 24
dr: null
ee: null
notes: "legacy-auto: proc-10 p.6; OPSIN product name; RDKit retro-[3+2] when matched; auto draft, requires human review."
---

# RXN-068133 · (1R,2R,6R,7S)-4,4,9-Trimethyl-1-trityloxymethyl-3,5,8- trioxa-9-aza-tricyclo [5.2.1.02,6]decane

> 只读展示卡：本页不接受编辑。人工修改一律在右侧「审核工作台」提交，保存成功后本卡与结构图自动重绘。

- 文献：**W2012220063** · 层级：Tier-1 · 角色：cycloaddition_candidate
- 定位：MAIN p.6 · proc-10 · 40 · 75% · 结构状态：**valid**
- 审核状态：**human_confirmed** · revision：`1`
- 打开审核工作台：<http://127.0.0.1:8765/?rxn=RXN-068133>（先在本机运行 `start_review.bat` 或 `python -m chemex editor`）

## 原文证据

#### MAIN p.6 · legacy_docindex_procedure · `structure` · [原文跳转](<../../../../30_literature/pipeline/archive/2005_Unknown_Unknown_W2012220063/paper.pdf#page=6>)

![[90_Assets/Reactions/RXN-068133/evidence-01.png|520]]

> (1R,2R,6R,7S)-4,4,9-Trimethyl-1-trityloxymethyl-3,5,8- trioxa-9-aza-tricyclo [5.2.1.02,6]decane (40). Ketone 38 (2.4 g, 5.6 mmol) was dissolved in dry pyridine (60 mL) and MeNHOH‚HCl (1.64 g, 19.6 mmol) was added at RT. The resulting solution was stirred under an inert atmosphere for 24 h until complete consumption of the starting material. Then, the solvent


## RDKit 反应结构图（矢量 SVG）

![[90_Assets/Reactions/RXN-068133/structure-0a604c98822c.svg|520]]

## 当前字段（只读）

| 字段 | 当前值 |
|---|---|
| 产率原文 | 75% |
| outcome | product |
| 产率数值 | 75 |
| yield_type | crude |
| yield_scope | single_step |
| 产率下限 | 75 |
| 产率上限 | 75 |
| 溶剂 | — |
| 温度 °C | — |
| 时间 h | 24 |
| dr | — |
| ee | — |
| notes | legacy-auto: proc-10 p.6; OPSIN product name; RDKit retro-[3+2] when matched; auto draft, requires human review. |
| reaction SMILES | C=C[C@@H]1OC(C)(C)O[C@@H]1C(COC(c1ccccc1)(c1ccccc1)c1ccccc1)=[N+](C)[O-]>>CN1O[C@H]2C[C@@]1(COC(c1ccccc1)(c1ccccc1)c1ccccc1)[C@H]1OC(C)(C)O[C@@H]21 |

## 化学校验与边界

- flags: `["AWAITING_CHEMDRAW_PASTE", "RING_ASSIGNMENT_AUTO_DERIVED"]`
- 作者环描述：Not extracted; ring fields are computed by RDKit retro-template graph analysis.
- ring_assignment：RDKit retro-[3+2] graph mapping (nitrone + alkene): formed bonds=2, broken/order-changed bonds=2, formed rings=[5], new carbocycles=[5]. Auto-derived; requires human review.
- formed_ring_sizes / target_carbocycle_sizes：[5] / [5]

## 版本与哈希

- structure_hash: `0a604c98822c85a3caaf3ff3cd8392b953d45969b3f1c122eb9cc1705915a224`
- machine / reviewed payload SHA-256: `3f57fbd935e6f021…` / `5b8546f513b86573…`
