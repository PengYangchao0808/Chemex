---
name: chemex-extract-paper
description: 从单篇论文和 SI 提取 P6-C 逐步反应图，生成可供 8765 审核的证据和候选结构。
---

# 单篇 P6-C 提取

## Agent 主导的隔离草稿

用户指定 `--mode recursive`、自主提取或低上下文开销时，执行本节即可。后文的角色、轮次和任务规划仅适用于旧模式。两种模式不共用台账。

从论文和 SI 还原实际实验，保留失败、负例、总收率、脚注和缺口。可从任何线索开始，正向或逆向推理，自行选择 RDKit、OPSIN、查图或其他工具。索引、标签和模板仅供参考。区分原文、计算和推断。不要把推断路线写成已实施实验。不要代签、解冻、写生产库或自动修补无 HRMS 的结构。

多步与全合成反应硬约束（避免把多步合并进单条 `step: 1`）：
- 凡出现 `then`、`1) ... 2) ...`、`i) ... ii) ...`、`over two steps` / `2 steps` 的序列转化，必须拆成多条反应或填写 `substeps[]`（每步含 `step_index`、`reaction_type`、`intermediate_label` / `intermediate_smiles` / `intermediate_drawn`、`conditions`、`yield_raw`、`yield_scope`）。
- 中间体未画出但正文明确提到时，记 `intermediate_drawn: false`；总收率必须显式标 `yield_scope: "sequence"`，严禁把多步总收率标成 `single_step`。
- 确属单釜串联（one-pot tandem）且不可拆步时，显式置 `is_one_pot_tandem: true`，否则校验器会报 `MULTISTEP_COLLAPSED`。
- 低温负号统一使用 ASCII `-` 或交由后端归一化；`E:Z` / `Z:E` 选择性须原样保留在 `selectivity` 中。

首抽立体化学与条件式 Pass-2 递归门禁（严禁把画有楔/虚线的手性产物默写为平面 SMILES）：
- Pass 1 必须同时输出带 `@`/`@@`/`E/Z` 的产物 SMILES 与 `stereo_scope`（`absolute` / `relative` / `racemic`）。
- 每次提交后由确定性门禁自动检查 `stereo_completeness_check` 与 `pass2_triggers`；存在 `UNSPECIFIED_STEREO`（且非单中心外消旋）、`STEREO_FLIP`、`MULTI_PRODUCT_UNSPLIT`、`MULTISTEP_COLLAPSED`、`FORMULA_RULE_MISMATCH` 或 `HRMS_MISMATCH` 时，**自动进入 Pass-2 队列**（`requires_stereo_pass2: true`）。
- Scope 表（Group C）仅对母核做局部裁图 + Ketcher 并排复查，通过后再由 RDKit 扩表；单个条目最多返工 2 轮，仍未通过则诚实保持 `UNRESOLVED`。

保持主会话开头和工具定义稳定，按需追加原文片段、裁图或计算摘要。同图表可以批量提交。只提交变化，成功后按需查询，压缩上下文后可从草稿恢复。宿主报告真实 usage 时才计算 KV 命中率。

```powershell
$py = ".\.venv\Scripts\python.exe"
$draft = @("--paper", "W2968626954", "--mode", "recursive")
& $py -m chemex skill-init @draft
& $py -m chemex.tool_cli analyze-reaction --reaction "C=CC=C.C=C>>C1=CCCCC1"
& $py -m chemex skill-commit @draft --payload draft.json
& $py -m chemex skill-next @draft --since 0 --limit 10
& $py -m chemex skill-audit-view @draft
```

把示例 ID 换成目标论文。默认草稿在 `.cache/chemex/recursive/skills`。有自定义 `--state-root` 时，四个命令都指定同一目录。提交 JSON 使用 `paper_id`、当前 `revision` 和 `items`。每条给局部唯一 `id`、实验内容及 `evidence`。证据用初始化返回的 `doc_id`、PDF 物理页 `page`（从 1 开始）和 `quote` 或 `bbox`。用 `--focus` 指定实验、组或节点取详情。结束时列明覆盖范围、冲突与未核实项。完整字段和示例见 `code/chemex/README.md`。草稿只供核查，不能升为正式 P6-C 结论。

## 旧模式

只在 Phobol 根目录使用现有解释器。
从 LitScout 取得 paper_id、原文与 SI，核对文献身份。
下面用 W2023729038 示范续跑。新论文须改为对应 ID。

```powershell
$py = ".\.venv\Scripts\python.exe"
$paper = "W2023729038"
& $py -m chemex skill-init --paper $paper --p6c
& $py -m chemex skill-next --paper $paper
```

## 路径与权限

- 默认根目录为 data/reactions/p6c_state，环境变量 CHEMEX_P6C_STATE_DIR 可覆盖。
- 每篇使用 skills/<paper_id>/state.sqlite3，state.json 是镜像。
- 裁图和比对图保存在同篇目录中，保持路径可解析。
- 工具缓存与临时候选库单独放在 .cache/chemex。
- 生产库由 CHEMEX_PROD_DB 指定，默认 data/reactions/chemex.sqlite3。
- 抽取过程不得修改生产库、手填审核记录或解除 M4。
- 不改动或移动 dsh-plugin-chemdata。
- 已有进度直接续跑。不要在正式目录使用 --force。
- 缺 PDF、缺页或 SI 不全都要明确记录。不要用另一篇的图补缺。

## 状态机循环

1. 检查 skill-init 返回的 documents、agent1_page_images、si_index 和 warnings。
2. 读取 skill-next 返回的 tasks、task_id、图像、提示与模板。
3. 根据当前任务读取原文，输出一个 UTF-8 JSON 对象。
4. 使用任务指定的 payload_path。保留 paper_id、task_id、kind、label 与 round_id。
5. 主控串行提交，同一论文只允许一个写入者。
6. 检查 ok、accepted、warnings 与 next。失败时保留 error_code 和证据。
7. 只重试失败条目。相同任务已提交时不能换内容强行覆盖。
8. 没有可执行任务时读取 audit-view，报告冻结、缺口与待审情况。

```powershell
# $payload 为当前任务返回的 JSON 文件路径
& $py -m chemex skill-commit --paper $paper --payload $payload
& $py -m chemex skill-next --paper $paper
& $py -m chemex skill-audit-view --paper $paper
```

## 反应图

agent1_graph_survey 提交 kind=reaction_graph 的 graphs 数组。
先逐页看 Scheme、Figure、Table 与脚注，再看局部图。
图内 graph_id 唯一，边内 arrow_id 唯一。
跨图复用物种必须核对标签、角色和证据。

| topology | 建图规则 |
|---|---|
| single_step | 一个化学步骤，一条边 |
| multi_step_route | 按 step_index 记录逐步转化 |
| scope_or_divergent | 每个产物或表格行单独建边，共享节点需有依据 |
| not_applicable | 逆合成示意、机理循环、TOC 等写明 reason，edges 为空 |

- 节点保留 node_id、印刷标签、drawn 和 roles。
- 中间体未画出时建 drawn=false 节点，为每个可区分步骤建边。
- 禁止 via、via_node_ids 和 skipped_steps 捷径。
- from 和 to 均为 node_id 数组。保留多底物、多产物。
- 每条边都要有 reaction_outcome，取 formed、not_formed、trace 或 complex_mixture。
- 产率文本保存在 yield_raw。痕量、未反应和混合物不能转成数字零。
- 多步总收率只绑定原报道范围。不得等分或复制到各步骤。
- 条件逐项保留试剂、溶剂、温度、时间、气氛、比例和脚注。
- 每条引用包含 doc_id、物理页、原文 quote，可用时附 PDF 坐标 bbox。
- 不把 NMR 位移、熔点、谱图编号或 HRMS 数值当成反应条件。
- 建图阶段只记录可见结构与锚点线索，暂不提交猜测的 SMILES。

## 文本与表格

agent3_text_prior 只提取逐字可定位的缩写定义、IUPAC 和 HRMS。
名称、离子、分子式、数值与标签须来自同一条化合物记录。
只允许规范化空白。不得补造缺字或跨条目拼接。
agent2_table_read 核对 entry、labels、yield_raw、conditions、evidence_refs。
继承通用条件前核对例外和脚注，保留行级覆盖。

## 结构与来源

agent2_structure_plan 返回 kind=agent2_structure_result。
保留原始标签，提交 reactant_smiles 数组和 product_smiles。
每个可提交结构须有 evidence_refs、provenance_tier 和 reaction_outcome。
先核验底物与产物，再做本步验证，记录完整的 step_verify 对象。

| provenance_tier | 最低证据 |
|---|---|
| VERIFIED_DRAWN | 原图 crop_path、Ketcher compare_image、compare_renderer=ketcher、通过的 visual_review |
| INFERRED_BRIDGED | 两个已核验锚点、推导步骤、终点立体化学一致的 bridge-check |
| INFERRED_SINGLE | 一个已核验锚点与推导依据，保持待核验 |
| UNRESOLVED_GAP | gap_codes 与缺口原因，禁止编造结构 |

- 比图逐项看连接位置、环大小、双键几何、楔线、盐型与保护基。
- 缺图时请求 recrop_result。不要把 RDKit 候选图标成 Ketcher 回画。
- 桥接记录 derivation.anchor_labels、rationale、steps 及终点与目标。
- 处理异构体时不要以相同分子式代替立体一致。
- 图像或标签不足时保留缺口。按任务返回的 limits 控制修复轮数。
- 不得用新任务 ID 绕过重试上限。

## 确定性工具

所有命令都通过根解释器运行。先用具体子命令的 --help 核对参数。
批输入为 JSON 数组或含 items 数组的对象。每项可带 id。
检查 succeeded、failed 及各项结果，进程退出成功不代表逐项成功。

```powershell
& $py -m chemex.tool_cli --help
& $py -m chemex.tool_cli step-verify --batch $batch
```

| 子命令 | 主要输入和用途 |
|---|---|
| inspect-pdf | pdf、si_pdf，检查版面、图表及文本可用性 |
| render-crop | pdf、page、bbox、out，保存原图 |
| ocsr | image，MolParser 输出候选 |
| verify-chem | smiles、abbrev，检查分子有效性 |
| opsin | name，核验系统命名 |
| check-hrms | smiles、observed_mz、adduct、observed_formula |
| render-mol | smiles、out、compare_crop、renderer，生成比对图 |
| save-candidate | 用 --db 指向临时库，保存候选和证据 |
| formula-delta | observed_formula、candidate_formula，核对元素差 |
| bridge-check | candidate、target，比较立体规范结构 |
| abbrev-library | query，确认缩写及适用上下文 |
| diff-endpoints | start_smiles、end_smiles，检查端点变化 |
| stereo-audit | smiles、text，查未指派中心与双键 |
| step-verify | prev_smiles、next_smiles、reaction_type、reagents |

step-verify 五层依次检查 valence、stereo_lock、formula_rule、stereo_audit、closure。
需要闭合时传 is_terminal 和 target_smiles。
已内置规则覆盖 `[3+2]` / `cycloaddition`（主 Δ=0，显式兼容 `-N2` / `-CO2` / `-H2O` / `-H2` 子标签）、`INOC`、`N-O reduction`、`Sonogashira` 与 `COMPOSITE_STEP`（`"A then B"` 复合步骤不再误报 `REACTION_TYPE_RULE_NOT_FOUND`）。
逐项保留 status、失败项与 warnings，not_requested 不表示已闭合。
未知转化类型如有警告必须留给审核人。

## HRMS 质谱解析与分级规则

- 默认开启电子质量校正（`electron_correction=True`）。
- 自动覆盖常见正负离子加合与脱溶剂峰（`[M+H]+`、`[M+Na]+`、`[M+K]+`、`[M+NH4]+`、`[M]+`、`[M-H]-`、`[M+Cl]-`、`[M+HCOO]-`、`[2M+H]+`、`[2M+Na]+`、`[M+H-H2O]+` 等）。
- 支持高丰度同位素峰族匹配：首期覆盖 `81Br` / `37Cl`（M+2 / M+4，含混合 `81Br+37Cl`）与 `10B`（M-1），预留 `29Si`/`30Si`、`65Cu`、`105Pd`/`108Pd` 扩展表；命中时显式写入 `isotope_peak`。
- 误差三级分流：
  - `|delta_ppm| <= 5` → `MATCH`（含同位素峰命中标注）；
  - `5 < |delta_ppm| <= 10` → `MARGINAL_MASS`（标黄待核查，不混同骨架错误）；
  - 候选同时与原文 `calcd` 与 `found` 误差 ≤ 5 ppm，但原文 `observed_formula` 自身与 `calcd` 不自洽 → `AUTHOR_SI_FORMULA_TYPO`（自动归因作者 SI 笔误，保留双方原文证据）；
  - 其余偏差或公式矛盾 → `MISMATCH`（强制 RED）。

## SI-HRMS 门禁

只在对应文献存在 SI 的范围内统计报道绑定率。

- HRMS_MATCH 表示有报道、成功绑定且质量相符。
- HRMS_MISMATCH 表示已报道但质量不符，强制 RED。
- HRMS_UNBOUND 表示未能可靠绑定，计入分母。
- HRMS_NOT_REPORTED 必须保留明确的原文或 SI 证据和排除理由。
- 找不到目标、解析失败和 SI 缺页不能自动转成未报道。
- reported_hrms_bind_rate = MATCH / (MATCH + MISMATCH + UNBOUND)，要求至少 90%。
- global_hrms_coverage = 全部 MATCH / 全部单元，仅作观察。
- 禁止按阈值反向重分类。空分母不能宣称通过。

## 交付

audit 提交逐项 findings、dispatch 与理由。
复查遗漏的反应箭头、异常脚注、未支持的中间体和立体风险。
输出论文 ID、步骤数、三灯数量、缺口及其物理页。
全批机器预检使用下列命令。

```powershell
& $py code\chemex\scripts\p6_acceptance.py --precheck --strict
```

预检通过只表示可进入盲检。M4 保持冻结。
人工盲检和正式审核都在 8765，交接给 chemex-review。
不要代填盲检答案，不得自动签字。


## Compound-First SSoT 抽取契约（v2.5）

抽取任何新论文或 SI 时，**禁止**在每条反应里重复抄写扁平 `reactant_smiles` / `product_smiles` 副本，必须遵循两段式：

1. **Step A · 先建本篇化合物主表（Compound First）**：
   - 每个唯一化合物只定构型 **1 次**，主键 `canonical_cid = <paper_id>:<norm_label>`；
   - 仅剥离成盐/水合物后缀（`•HCl`、`•TFA` 等存 `salt_form`），**严格保留** `cis-`/`trans-`/`exo-`/`endo-`/`(+)-`/`(-)-`/`ent-`/`rac-` 立体前缀；
   - 使用 `Chem.FindPotentialStereo(mol, cleanIt=True, flagPossible=True)` 同时校验四面体手性中心与双键 `E/Z`（包含未指定 `STEREONONE` 烯烃/硝酮），并显式标注 `stereo_scope`（`absolute` / `relative` / `racemic` / `meso` / `epimeric_mixture`）。
   - 商业通用原料与手性配体优先查 `global_compounds.json` 复用权威构型。
2. **Step B · 反应只填引用 ID（Reaction Reference Only）**：
   - 每个反应条目的底物与产物优先写 `reactant_cids` / `product_cids` 指向主表节点；
   - 若后续 Scheme / Table / SI 出现同名化合物但 `InChIKey-14` 或手性与主表不一致，**严禁另画扁平副本**，必须触发 `RECONCILE_COMPOUND` 回看原图；高证据节点（`human_confirmed` / `pdf_verified_ssot` / `verified_hrms` / `stereo_pass2`）自动覆盖低证据旧草稿并记录 `superseded_candidates`。
