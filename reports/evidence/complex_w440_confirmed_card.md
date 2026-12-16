---
type: reaction
reaction_id: "RXN-933201"
paper_id: "W4401793206"
base_revision: 2
review_status: "human_confirmed"
structure_status: "valid"
reaction_smiles: "CCC=[N+]([O-])Cc1ccccc1.O=C(C#Cc1ccccc1)N1CCOC1=O>>CC[C@H]1C(C(=O)N2CCOC2=O)=C(c2ccccc2)ON1Cc1ccccc1"
outcome: "product"
yield_raw: "82%"
yield_value: 82
yield_type: "isolated"
yield_scope: "single_step"
yield_lower: 82
yield_upper: 82
solvent: "CH2Cl2"
temperature_c: null
time_h: null
dr: null
ee: 90
notes: "Tier-2 scope row from SI characterization; yield is isolated; ee via HPLC as reported. Product SMILES resolved from the SI systematic product heading using legacy OPSIN 2.10.0 and canonicalized with RDKit; reactants/reaction connectivity were NOT auto-assigned. General-procedure conditions are inherited, not silently promoted to entry-specific conditions. Reactant structures completed by RDKit retro-[3+2] template (nitrone + alkyne); bond/ring fields are auto-derived and await human review."
---

# RXN-933201 · Asymmetric [3+2] cycloaddition to 4-isoxazoline 3ab

> 只读展示卡：本页不接受编辑。人工修改一律在右侧「审核工作台」提交，保存成功后本卡与结构图自动重绘。

- 文献：**W4401793206** · 层级：Tier-2 · 角色：scope
- 定位：SI p.3 · 3ab isolated product · 结构状态：**valid**
- 审核状态：**human_confirmed** · revision：`2`
- 打开审核工作台：<http://127.0.0.1:8765/?rxn=RXN-933201>（先在本机运行 `start_review.bat` 或 `python -m chemex editor`）

## 原文证据

#### SI p.3 · si_characterization · `yield_raw,selectivity.ee`

![[90_Assets/Reactions/RXN-933201/evidence-01.png|520]]

> Thick pale yellow liquid, Rf = 0.19 (PE:EA = 4:1), 82% isolated yield, [α]D16 = 89.5 (c = 0.3 in CH2Cl2); 90% ee

#### SI p.2 · general_procedure · `conditions`

![[90_Assets/Reactions/RXN-933201/evidence-02.png|520]]

> General procedure for the asymmetric 1,3-dipolar cycloaddition The mixture of Fe(OTf)2 (10 mol%), (R,R)-DBFOX-Ph (11 mol%), activated 4 Å MS (25 mg) and alkyne 1 (0.1 mmol, 1.0 equiv) in CH2Cl2 (0.3 mL) was stirred at room temperature for 2 h. Then nitrone 2 (0.12 mmol, 1.2 equiv) and CH2Cl2 (0.2 mL) were added successively. The reaction mixture was stirred at the temperature and for the time indicated in the main text. After the complete consumption of 1 monitored by TLC analysis, the reaction mixture was purified by preparative thin-layer chromatography on silica gel to afford the desired product 3.


## RDKit 反应结构图（矢量 SVG）

![[90_Assets/Reactions/RXN-933201/structure-4e1e9775eea6.svg|520]]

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
| 溶剂 | CH2Cl2 |
| 温度 °C | — |
| 时间 h | — |
| dr | — |
| ee | 90 |
| notes | Tier-2 scope row from SI characterization; yield is isolated; ee via HPLC as reported. Product SMILES resolved from the SI systematic product heading using legacy OPSIN 2.10.0 and canonicalized with RDKit; reactants/reaction connectivity were NOT auto-assigned. General-procedure conditions are inherited, not silently promoted to entry-specific conditions. Reactant structures completed by RDKit retro-[3+2] template (nitrone + alkyne); bond/ring fields are auto-derived and await human review. |
| reaction SMILES | CCC=[N+]([O-])Cc1ccccc1.O=C(C#Cc1ccccc1)N1CCOC1=O>>CC[C@H]1C(C(=O)N2CCOC2=O)=C(c2ccccc2)ON1Cc1ccccc1 |

## 化学校验与边界

- flags: `["ENTRY_TEMP_TIME_NOT_RESOLVED", "PRODUCT_NAME_TO_SMILES_OPSIN", "RING_ASSIGNMENT_AUTO_DERIVED"]`
- 作者环描述：4-isoxazoline products from asymmetric 1,3-dipolar cycloaddition.
- ring_assignment：RDKit retro-[3+2] graph mapping (nitrone + alkyne): formed bonds=2, broken/order-changed bonds=2, formed rings=[5], new carbocycles=[]. Auto-derived; requires human review.
- formed_ring_sizes / target_carbocycle_sizes：[5] / []

## 版本与哈希

- structure_hash: `4e1e9775eea6473e374e639356df3838482b497c354d4991312ca524a4276965`
- machine / reviewed payload SHA-256: `0af9d9ccd1d16614…` / `8804d7b78b5e1a1f…`
