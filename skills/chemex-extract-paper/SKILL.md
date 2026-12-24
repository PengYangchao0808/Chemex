---
name: chemex-extract-paper
description: ChemEx V2 P6-C 主控 Skill（Reaction Graph + 锚点传播 + 四级结构溯源 + RDKit 逐步核验；P5 基线保留）——支持 --p6c 严格模式、diff-endpoints/step-verify/stereo-audit、SI HRMS 自动绑定与中间体分子式反查、reaction_outcome 分流、禁 via/skipped 偷懒、三灯与 precheck、25+12 单页盲检；所有结构必须经 verify-chem/HRMS/Ketcher/bridge/step-verify 门禁，绝不手写未验证 SMILES；M4 人工复核冻结直到 95%/90%/90%/5% 硬门禁全过，人工确认只在本机 loopback 工作台，绝不写生产库。
---

# ChemEx P6 主控 Skill：Reaction Graph + 锚点传播 + 四级结构溯源（P5 基线保留）

## P6 模式（先读；P5 的 1-scheme-1-unit 流程只作为历史基线）

P6 把“一张 Scheme = 一条反应”升级为 **Reaction Graph**，并允许并要求基于锚点与箭头条件做化学推理。
P5 的 M4 人工复核已冻结，172-unit 的 cohort 只是归档基线；**在 4 条 P6 硬门禁全部通过前不要打开批量人工审核**。
P6 状态必须写在独立 root：`_scratch\chemex_v2_p6\skills\<PAPER>`（不要把 P5 baseline 当 P6 队列修改）。

```powershell
# P6 初始化（会归档旧标签，但不继承旧结构；只创建 agent1_graph_survey 任务）
.venv\Scripts\python.exe -m chemex skill-init --paper <PAPER> --p6 --no-legacy-structure-cache --force --state-root _scratch\chemex_v2_p6\skills
.venv\Scripts\python.exe -m chemex skill-next --paper <PAPER> --state-root _scratch\chemex_v2_p6\skills
.venv\Scripts\python.exe -m chemex skill-commit --paper <PAPER> --payload <payload.json> --state-root _scratch\chemex_v2_p6\skills
```

1. **Agent 1 反应图调查（`agent1_graph_survey`，payload kind `reaction_graph`）**：先做拓扑分型，再建 nodes/edges。
   - `not_applicable`：逆合成（⇐/空心箭头）、机理/过渡态/循环、概念图、TOC 卡通 → 记录 reason，`edges=[]`，**不建 unit、不算 gap**。
   - `single_step`：恰好 1 条 arrow edge → 1 个 unit。
   - `multi_step_route`：每条反应箭头 1 个 edge（`step_index` 递增）；跳画中间体用 `drawn=false` 节点、`via=[node_id]`、`skipped_steps>0` 表示，不能把整条路线压成 1 个 unit。
   - `scope_or_divergent`：公共箭头 + 多底物/产物 → 每个产物一行/一支 edge，共享反应物/条件。
   - 每个 unit 由 `graph_id + arrow_id + step_index` 定位；不带 SMILES。`not_applicable` 图仍会进入 graph 表，但不进入反应/缺口分母。
2. **四级结构溯源（units.provenance_tier，必须显式提交）**
   - `VERIFIED_DRAWN`：原文画出的产物；需 verify-chem + Ketcher compare_image + 独立/内联视觉 MATCH；有 HRMS target 时 HRMS 必须 MATCH（无 target 且 text prior 已提交时可走 `visual_only`，在 `verification_strength` 标明）。
   - `INFERRED_BRIDGED`：原文未画（drawn=false）但双锚点闭合；derivation 必须含 ≥2 个已解析的 `VERIFIED_DRAWN` `anchor_labels`、rationale/steps，以及 `bridge_terminal_smiles`+`bridge_target_smiles`（或 `bridge_target_smiles`/`bridge_target_label`）。commit 会重跑 `bridge-check`，**完整 isomeric canonical SMILES 必须 100% 一致**；立体化学不一致直接拒绝 `BRIDGE_NOT_CLOSED`。不需要 compare_image。
   - `INFERRED_SINGLE`：仅单侧锚点；derivation 必须含 ≥1 个 VERIFIED_DRAWN anchor + rationale；保留结构但进入 `needs_review: INFERRED_SINGLE_PENDING_SAMPLING`（黄色，不计入 90% 正确率）。
   - `UNRESOLVED_GAP`：无 product_smiles 的诚实 gap；不造结构。图拓扑错了就设置 `suggested_action='NOT_A_REACTION'/NEEDS_ARROW_LEVEL_SPLIT` 并让审计回退拓扑。
   - 允许“化学推理/猜反应”，禁止的是**未经确定性验证的手写 SMILES**：候选仍必须来自 verify-chem canonical_smiles，且推理链写入 `derivation`（anchors、steps、conditions、rationale、bridge_check）。
3. **确定性工具**
   - `python -m chemex.tool_cli formula-delta ...`（`--observed-formula`/`--candidate-formula` 或 `--smiles`，支持 `--batch`）：输出精确元素差如 `+C2 -H2 +O`、质量差与常见成因提示；`check-hrms` 不匹配时也会附 `formula_delta`。
   - `python -m chemex.tool_cli bridge-check --candidate <SMILES> --target <SMILES>`（或 `--batch`）：返回 `closed/canonical_match/connectivity_match/stereo_match/verdict`；立体差异不得算闭合。
   - `python -m chemex.tool_cli abbrev-library [--query TBS]`：常见保护基/缩写标准库（TBS/TIPS/TES/TBDPS、Boc/Cbz/Fmoc、PMB/PMP/MOM/SEM、Tf/Ts/Ms、Bpin/Bt…）。先查库再给 `--abbrev NAME=*FRAGMENT`，不要凭印象展开。
4. **底物补齐**：优先继承同一 graph 的共享反应物节点/已核验 anchor，再结合产物、箭头条件与图面逆推底物；所有 reactant 仍必须 verify-chem。不能因“缺 reactant”把整条反应留空；确实推不出时写 gap 并发送回审。
5. **验收硬门禁与 M4 冻结**：`chemex/scripts/p6_acceptance.py` 读取 P6 state/gold/盲检 sample，4 条全过且 blind sample n≥20 才可能解锁：
   - 可提取反应覆盖率 ≥95%（分母不含 `not_applicable`）；结构正确率 ≥90%（只计 `VERIFIED_DRAWN` + 闭合的 `INFERRED_BRIDGED`，旧 P3/P2 缓存不得计入，`INFERRED_SINGLE` 不计）；完整槽位率 ≥90%；抽检假通过率 ≤5%。
   - state 的 `phase` 在门禁通过前为 `frozen_m4`，`ready_for_human=false`；没有显式 gold/盲检数据时的结果是“未解锁”，绝不能虚报 >90%。`p6_gate.manual_review_unlocked=true` 之前禁止任何 loopback 批量人工复核/确认；Agent 永不代签 `human_confirmed`。\n   - 门禁报告写回 state 用 `chemex.skill_state.record_p6_gate(report)`（只接受四项 checks 全 pass 且 sample_size>=20 的报告才可能解锁；`human_confirmed` 仍被拒绝）；报告可另存 `_scratch/chemex_v2_p6/pilot/p6_acceptance_report.json`。

## P6-C 严格模式（`--p6c`；优先于上面的 P6/P5 说明）

P6-C 用于 10 篇无旧缓存全量重跑与逐步 RDKit 核验。状态 root 是 `02_reactions\p6c_state\skills\<PAPER>`。

```powershell
.venv\Scripts\python.exe -m chemex skill-init --paper <PAPER> --p6c --no-legacy-structure-cache --force --state-root 02_reactions\p6c_state\skills
.venv\Scripts\python.exe -m chemex.scripts.p6_acceptance --precheck --state-root 02_reactions\p6c_state\skills --out ...json
.venv\Scripts\python.exe -m chemex.scripts.p6c_blind_review --build     # 仅 precheck 全过后才发布给用户盲检
.venv\Scripts\python.exe -m chemex.scripts.p6c_blind_review --serve --port 8770
```

1. **Reaction Graph 硬规则**：每个 applicable edge 必须显式 `reaction_outcome`（formed | not_formed | trace | complex_mixture）；**禁止 `via/skipped_steps` 压备注**：`--p6c` 下 `via_node_ids` 非空或 `skipped_steps>0` 直接 `VIA_SHORTCUT_FORBIDDEN`；跳步必须建 `drawn=false` 的中间体节点和独立 step edges。not_formed 仍在账本保留为负例，但永不计正向、永不 GREEN。
2. **P6-C structure payload 额外必填**：`reaction_outcome` + `step_verify`（`passed=true`，含 layers；建议直接嵌入 `step-verify` 完整输出）+ `stereo_audit`（可由 step-verify 的 `layers.stereo_audit` 提供，code 自动提取）。
   - `VERIFIED_DRAWN` 额外要求：`crop_path` 指向隔离区高清原图裁切 + Ketcher `compare_image`（文件名含 ketcher 或 `compare_renderer=ketcher`）+ 同次提交的 visual_review MATCH；否则 `CROP_PATH_REQUIRED/KETCHER_COMPARE_REQUIRED/VISUAL_PASS_REQUIRED`。
   - `INFERRED_BRIDGED`：≥2 VERIFIED_DRAWN anchors + 逐步 step_verify + bridge_check 闭合；单侧 → `INFERRED_SINGLE`（黄灯）。
3. **新工具**：
   - `python -m chemex.tool_cli diff-endpoints --start-smiles A --end-smiles B`（batch 同）：RDKit MCS（ringMatchesRingOnly/completeRingsOnly）锁定母核，输出 `mcs_atom_map`、`locked_chiral_centers`、`formula_delta`、官能团增减、`stereo_flips`；跳步先差分划定改动范围。
   - `python -m chemex.tool_cli step-verify --batch steps.json`：每步 5 层（valence、非反应位点手性/双键锁定、reaction type + formula delta 规则、stereo-audit、可选 endpoint closure）；任一 false 即打回；未知反应类型会明确 `allowed_unchecked` 警告，不能伪称已验证。
   - `python -m chemex.tool_cli stereo-audit --smiles X [--text "ee/dr..."]`：未定手性/双键与文本立体提示 → `stereo_flag`。
4. **SI HRMS 绑定**：`--p6c` 自动构建 `si_hrms_index.json`（从 main/SI 文本抽取 label → calcd/found/adduct/formula，支持 Table entry 与 W309 编号标题），graph commit/structure commit 自动 `bind_hrms_targets_to_units`；W2023 16/16 自动命中，W228 main 文本 HRMS 9 条可结构反查；未绑定/歧义不会造数。未画中间体结构提交后按精确分子式 `lookup_by_formula` 记入 `intermediate_hrms_backing`。
5. **三灯与 precheck**：`p6c_triage.classify_unit` 给出 GREEN/YELLOW/RED（写死；RED>YELLOW>GREEN；non-formed 恒黄）；`p6_acceptance --precheck` 五项：
   1 legacy_cache_reused==0；2 正向 complete_slot_rate≥95% 且 via_shortcut_units/skipped_steps_remaining==0；3 GREEN step-verify 100%；4 有 SI 论文 SI HRMS 绑定率≥90%；5 stereo-audit 完成且 stereo_flag 不入 GREEN。precheck 通过只代表 `blind_review_ready=true`，**不解锁 M4**；M4 解锁仍需显式 gold + 盲检 sample（随机层 ≥20、假通过 ≤5%）通过完整 p6_acceptance，且由用户明确同意。
6. **盲检工具**：`p6c_blind_review --build/--serve` 生成 25 条随机 GREEN + 12 条高危（stereo/INFERRED/multi-step/W2023 T1-03/07/08、W309 30e/30f/39/40/1）单页；键 1=全对 2=骨架错 3=立体错 4=跳步错 5=条件产率错；只写 blind_review 目录的 answers/gold/sample，绝不写 state/生产、不签 human_confirmed。**precheck 未全过时不得把它当正式盲检包发给用户**。

---

---

本 Skill 是单篇论文抽取的 **主控协议**（DSH main agent 执行）。P5 把“看”和“判断”交还给 DSH 原生
agent；ChemEx Python 只保留确定性能力：PDF/页面预处理、RDKit/OPSIN/OCSR/HRMS/Ketcher 工具、
SQLite 账本状态机（task/commit/限额/证据）和审核视图。**默认不调用任何独立 HTTP VLM 客户端**
（chemex/agent/vlm.py、chemex/scripts/run_vlm_agent_pilot.py、agent/vlm_loop.py 的 P4 网关只是
历史基线，不是 P5 默认路径）。

源码位置：chemex/skills/chemex-extract-paper/SKILL.md（仓库内，受 git 管理）；工作区
.agents/skills/chemex-extract-paper/SKILL.md 由 python -m chemex.scripts.sync_skills 从仓库同步
（--check 只校验不改写；不动其他 skill）。

## 两层边界（谁做什么）

| 层 | 角色 | 做什么 | 不做什么 |
| --- | --- | --- | --- |
| Layer A | DSH 主控 + 原生子 agent（chemex-text-reader / chemex-table-reader / chemex-structure-reader / chemex-visual-reviewer / chemex-crop-reviewer / chemex-auditor） | 看 90-DPI 页面图/裁图/表格图、读页面文本、提出条件/产率/名称/结构候选、做 Ketcher 并排视觉核对、产出结构化 JSON | 不手写/改写 SMILES；不直接改 SQLite 状态；不做 human confirm；不写生产库 |
| Layer B | ChemEx Python（本 Skill 的 4 个命令 + chemex.tool_cli） | Layer 0 建账（PDF 定位、种子、页面缩略图、文本/SI 索引、初始任务）；skill-next 输出确定性任务；skill-commit 做确定性校验并落账；skill-audit-view 出审核摘要；工具负责 OPSIN/OCSR/verify-chem/check-hrms/render-mol | 不调用 HTTP VLM；不替主控“自动跑完”；不确认人工审核；不写生产 02_reactions\chemex.sqlite3 |

**状态只写**：_scratch\chemex_v2_p5\skills\<PAPER>\（SQLite 账本 state.sqlite3 + JSON 工件 +
payloads/ + crops/ + texts/ + agent1_pages/）。不写 02_reactions/、生产库、editor.py、static/、
reports/，也不写由其他模块负责的 chemex/agent/**、chemex/hrms.py、chemex/tool_cli.py、
chemex/cache.py。

## 硬限制与全局红线（任何步骤都不得违反）

**硬限制（持久化在账本，超出即拒）**

1. **单分子 max_repair = 2**：初始尝试 + 最多 2 轮补救（repair_count <= 2，round_id <= 3）。
   结构校验失败/HRMS 冲突/视觉 MISMATCH 消耗一轮；预算耗尽自动转 needs_review 并生成
   review_packet，不再派发新任务。
2. **整篇 max_macro_rounds = 3**：每个 unit 的 round_id 只能 1→2→3；超过 3 的 round_id 或旧
   round 的 payload 被 ROUND_LIMIT_EXCEEDED / ROUND_MISMATCH 拒绝。
3. **reactant_smiles 必填**：agent2_structure_result 必须给出该反应的全部反应物（共享反应物 +
   逐行底物/亲偶极体/烯丙醇等）的 canonical SMILES；缺失或任一非法 →
   REACTANT_SMILES_REQUIRED / INVALID_SMILES 拒绝（状态不变，任务保持开放由主控重派）。
   绝不由主控或工具代写反应物；**P6 模式**允许子 agent 基于 anchor/条件/产物逆推反应物，但必须写入 derivation 并经 verify-chem。
4. **--no-legacy-structure-cache**：P4/P3/P2 种子里的结构只作为 provenance（stale_structure）
   保留；所有带缓存结构的 unit 重置为 pending 并派发**新鲜结构任务**，不标记 converged。
   默认（不加该 flag）才把 P4 种子按原状态继承（W200 7、W2023 16、W440 2）。
5. **人工确认只在 loopback 工作台**（本机 chemex editor 浏览器会话）。skill-commit 拒绝任何
   human_confirmed / confirm / decision=confirm / review_status=human_confirmed 载荷
   （HUMAN_CONFIRMATION_FORBIDDEN）；audit 的 dispatch 也不得含 confirm/approve/freeze。
   任何提交不得带生产写入目标（PRODUCTION_WRITE_FORBIDDEN）；状态目录落在 02_reactions 树下
   会被 PRODUCTION_DIR_FORBIDDEN 拒绝。

**化学与证据红线（沿用 P3/P4，不得放松）**

6. **绝不手写、修补、拼接或改写 SMILES**。最终 product_smiles / reactant_smiles 只能是
   verify-chem 返回的 canonical_smiles（valid=true、has_dummy=false）；abbrev 的 [*:N] 模板与
   NAME=*FRAGMENT 只是确定性拼装输入，完整分子必须由 verify-chem 返回。skill-commit 会用
   tool_cli._verify_one 重新校验产物与每个反应物，非法/带 dummy 直接拒绝。
   **P6 解释**：允许先基于锚点/条件做化学推演生成候选，再走 verify-chem + HRMS/Ketcher/bridge-check 门禁；禁止的是未验证的手写 SMILES 直接入账。
7. **绝不覆盖未验证冲突**。HRMS MISMATCH（含 formula_relation=mismatch 的分子式冲突，即使 m/z
   看似吻合）、视觉 MISMATCH、OCR/名称冲突都必须保留双假设与冲突说明；预算耗尽标
   needs_review，不得静默择一或改数为“一致”。hypotheses[] 保留历次候选。
8. **每条候选必须带原文定位与引用片段**：evidence_refs 至少一条含 doc_id + 正整数 page + 非空
   quote；文本类（agent3_text_prior）的 quote 必须是索引页面文本的**逐字子串**（忽略空白/大小写，
   NFKC 后比对）；错页/找不到分别报 QUOTE_PAGE_MISMATCH / QUOTE_NOT_GROUNDED，整包拒绝、状态
   不变。不得编造页码、引文、结构或实验段。
9. **不伪造成功**：valid=false、has_dummy=true、OCSR 空结果、OPSIN NOT_FOUND/TIMEOUT、HRMS
   MISMATCH/ERROR 都按真实结果记录；不得把未解析缩写/结构晋升为 verified；找不到就标缺口/
   needs_review。
10. **批量优先（硬纪律）**：同一篇论文凡有 ≥2 条待裁图/OCSR/OPSIN/校验/HRMS/Ketcher 渲染必须
    打包为单个 JSON 调 chemex.tool_cli ... --batch（数组或 {"items":[...]}），禁止循环逐条调用；
    整篇正常路径 ≤10 次 CLI 调用。批量返回 {"batch":true,"total":N,"succeeded":S,"failed":F,
    "results":[{"index":i,"id":...,"ok":true/false,"data":{...}}]}（失败项带 error_code/message；
    单条失败不中断整批）。
11. **HRMS 电子质量与碎片口径**：check-hrms 默认按离子电荷扣/加电子质量
    （m_e=0.000548579909；[M+H]+/[M+Na]+/[M]+ 扣 z·m_e，[M-H]- 加 |z|·m_e），返回 calc_mz、
    calc_mz_uncorrected、electron_correction、charge；--no-electron-correction 仅供旧口径对照。
    observed_formula 可抄原文离子式（formula_relation=ion）或中性式（neutral）；
    formula_relation=mismatch 时必须 MISMATCH 并保留两假设（如 W440 3oi：m/z 359.1964 对候选
    离子式 C20H27N2O4 质量吻合，但原文 formula 为 C22H27O4N2）。非标准中性丢失离子
    （M+ - Bn/OMe/MOM 等）保留原文并标 HRMS_NOT_APPLICABLE_LOSS。
12. **命名缺失 / opsin NOT_FOUND 自动回退 ocsr**：实验段无系统命名或 OPSIN 不识别时，若
    Scheme/表格清晰画出单分子，必须用干净单分子裁图走 ocsr --batch → verify-chem --batch，并做
    Ketcher 并排视觉核对与 HRMS 门禁；只有原图模糊/未画/明显错读才留空送审。
13. **结构提取四级闭环（P5 仍强制）**：Level 1 常规直通；Level 2 同系模板嫁接（只限图面可读的
    简单取代基/环系片段，母核须 HRMS 验真）；Level 3 看图认名 → OPSIN；所有 Level 2/3 及存疑
    Level 1 必须通过 Level 4：**Ketcher 统一视角并排回画（render-mol --renderer ketcher，
    compare_crop = 原图裁图）+ check-hrms 物理门禁 + 独立视觉复核**。--renderer ketcher 失败
    返回 KETCHER_RENDER_UNAVAILABLE，严禁静默降级 RDKit；--renderer rdkit 只能显式指定。
    TEMPLATE_MISMATCH / 未 compared 不得当成功。补救上限 2 轮，仍失败转 needs_review 并保留
    并排图与 recrop/repair 历史。
14. **只写隔离区**：所有 crop、cache、计划、payload、账本、审核摘要均在
    _scratch\chemex_v2_p5\skills\<PAPER>\（inspect-pdf 工具自身的解析缓存另在 _scratch 下）。
    不写生产 02_reactions\chemex.sqlite3；如需要隔离候选库（可选、非本状态机必需），--db 只能
    是隔离库且 save-candidate 会以 PRODUCTION_DB_FORBIDDEN 拒绝生产路径。

## 四个命令（stdout 只输出一个 JSON 对象；错误时 ok=false + error_code 且退出码 1）

从工作区根目录（仓库父目录，.venv 所在处）执行：

``powershell
# Layer 0：定位 PDF、种子账本、90-DPI 页面图、文本/SI 索引、初始任务；幂等，--force 重建
.venv\Scripts\python.exe -m chemex skill-init --paper W2007448868
.venv\Scripts\python.exe -m chemex skill-init --paper W2007448868 --no-legacy-structure-cache --force

# 下一步：读取账本，输出确定性任务批次（不花 VLM 调用；重复调用同结果）
.venv\Scripts\python.exe -m chemex skill-next --paper W2007448868

# 提交子 agent/主控写好的结构化 JSON；返回 result + next
.venv\Scripts\python.exe -m chemex skill-commit --paper W2007448868 --payload _scratch\chemex_v2_p5\skills\W2007448868\payloads\<task_id>.json

# 审核摘要（只读账本；写 audit_summary.json/.md、review_packets.json，并追加 audit_history.jsonl）
.venv\Scripts\python.exe -m chemex skill-audit-view --paper W2007448868

# 同步本 Skill 到工作区 .agents/skills/（--check 只校验）
.venv\Scripts\python.exe -m chemex.scripts.sync_skills --check
``

（在仓库 chemex/ 目录内跑测试时用 ..\.venv\Scripts\python.exe；日常从仓库父目录用
.venv\Scripts\python.exe。--paper 只接受 [A-Za-z0-9][A-Za-z0-9_-]{2,40}。）

### skill-init（Layer 0：建账 / 续跑）

- 论文定位顺序：P4 种子 documents[] → 生产库 documents 表（**只读** mode=ro）→
  30_literature\pipeline\archive\*_<PAPER>\paper.pdf 与 si\*.pdf。
- 种子来源：
  - _scratch\chemex_v2_p4_vlm\out\<PAPER>\ledger_final.json（W200 7 units、W2023 16 units）；
  - _scratch\chemex_v2_p4_vlm\out\<PAPER>\final_summary.json（W440：带 P2 缓存 ledger 的
    reactant_structure、conditions、yield、evidence 富化；2 units）；
  - 无 P4 工件的新论文：定位 PDF 后调用/适配 tool_cli inspect-pdf（Docling 缓存落在
    <state>\docling_cache；Docling 不可用时回退 PyMuPDF 骨架并记 INSPECT_FAILED 警告），
    按表/Scheme 建 pending 家族与占位 units，绝不预填化学值。
- 生成：agent1_pages/<doc_id>__pNN.png（主文全部页面 90 DPI=zoom 1.25；P4 已有 agent1_pages
  直接复用，其余 PyMuPDF 渲染）、texts/<doc_id>__pNN.txt（PyMuPDF 文本并合并 P4 导出文本用于
  grounding）、text_index.json、si_index.json（SI 每页文本路径 + m/z 小数等数字索引）、
  state.sqlite3、state.json、next_batch.json。
- 输出含 agent1_page_images[]、documents[]、si_index、units（计数）、tasks（open/created）、
  phase、limits、seed。重复 skill-init 命中已有状态返回 idempotent_hit=true 且不改账本；
  --force 清理并重建该 paper 的状态文件（保留/复用页面图与文本缓存）。
- 默认种子保留 P4 状态（converged/needs_review）并把 legacy_audit_counts 仅记为 provenance；
  P5 的 audit 任务仍需独立提交。--no-legacy-structure-cache 时带缓存结构的 units 变成 pending
  + refresh_required=true + provenance.stale_structure，等待新鲜结构任务。
- skill-init 本身不跑任何 VLM；它只做确定性预处理和任务规划。

### skill-next（确定性任务批次）

返回示例：

``json
{
  "ok": true, "schema": "chemex.skill-state.v1", "command": "skill-next", "paper": "W4401793206",
  "phase": "ready_for_human",
  "ready_for_human": true, "audit_status": "pending",
  "batch_id": "b-...", "task_count": 1,
  "tasks": [{
    "task_id": "W4401793206.audit.paper.r1", "kind": "audit", "paper": "W4401793206",
    "subagent": "chemex-auditor", "expected_payload_kind": "audit",
    "label": null, "doc_id": null, "page": null, "round_id": 1,
    "image_paths": [],
    "payload_path": "E:\\...\\_scratch\\chemex_v2_p5\\skills\\W4401793206\\payloads\\W4401793206.audit.paper.r1.json",
    "prompt": "You are chemex-auditor ...",
    "dispatch": "Dispatch DSH native subagent role 'chemex-auditor' ... Do NOT call any HTTP VLM endpoint."
  }],
  "progress": {"units_total": 2, "passed": 1, "needs_review": 1, "pending_tasks": 1, "...": "..."},
  "limits": {"max_repair": 2, "max_macro_rounds": 3},
  "no_legacy_structure_cache": false,
  "next": "All units are terminal: dispatch the audit subagent, commit its JSON, then hand off to the loopback human review workbench."
}
``

- phase：work（还有待派发/待收敛）→ ready_for_human（所有 units 终态；audit_status=pending 时给
  audit 任务，committed 时 tasks=[]）。**重复调用输出相同**（同一 batch_id/task_id/payload_path/
  prompt），不花 VLM，不重复建任务；commit 后才推进到下一批。
- 任务字段：kind、subagent、expected_payload_kind、labels/aliases、doc_id、page、round_id、
  image_paths（主控需交给对应原生子 agent 的图片绝对路径）、payload_path（子 agent 写 JSON 的
  路径）、prompt（完整指令+输出 schema+提交命令）、dispatch。文本任务另有 text_paths；表格
  任务有 table_id/caption/expected_rows；视觉任务有 compare_image。
- 主控**按任务逐个/并行派发对应的原生子 agent**，把 image_paths 交给它（多模态）或 text_paths
  （文本），让它把 JSON 写到 payload_path。不要自己读图替代子 agent，也不要调用任何 HTTP VLM
  endpoint。

| task kind | 派发角色 | 输入 | 期望 payload kind |
| --- | --- | --- | --- |
| agent3_text_prior | chemex-text-reader（原生文本） | text_paths（主文+SI 文本页） | agent3_text_prior |
| agent2_table_read | chemex-table-reader（原生多模态） | 表格裁图/页图 | agent2_table_read |
| agent2_structure_plan | chemex-structure-reader（原生多模态） | 产物裁图/高分辨率页图 + 已知名称 | agent2_structure_result |
| agent2_visual_review | chemex-visual-reviewer（原生多模态） | Ketcher 并排图 compare_image | agent2_visual_review |
| recrop | chemex-crop-reviewer（原生多模态） | 旧裁图 + 页图 + bbox 提示 | recrop_result |
| audit | chemex-auditor（原生推理） | 摘要 + review packets（无图） | audit |

### skill-commit（唯一入账入口）

--payload 是一个 JSON 对象文件（UTF-8，无 markdown 围栏）。kind 可取：agent3_text_prior、
agent2_table_read、agent2_structure_result、agent2_visual_review、recrop_result、audit（别名
text_prior/table_read/structure_result/visual_review/recrop/agent1_audit 亦接受）。必须带
paper_id（= --paper）与 task_id（或可由 label/table_id 唯一匹配当前开放任务）。**同一任务同一
payload 重复提交幂等**（idempotent=true 返回存储结果）；同一任务不同 payload 报
TASK_ALREADY_COMMITTED；过期 round 报 ROUND_MISMATCH。校验失败（quote 不落地、SMILES 非法、缺
reactant、缺 compare_image、越限、人工确认字段等）整包拒绝：**units/tasks 不变**，只写一条
rejected commit 日志；修正后重交同一个开放任务即可。

返回 {ok, command:"skill-commit", paper, kind, task_id, accepted, result, warnings, next}；
next 是提交后的下一个任务批次（等同再调 skill-next）。

#### 1) agent3_text_prior

``json
{
  "kind": "agent3_text_prior", "paper_id": "W4401793206", "task_id": "W4401793206.agent3_text_prior.paper.r1",
  "abbreviations": {"Bt": {"expansion": "Benzotriazol-1-yl", "doc_id": "W2007448868-main", "page": 3, "quote": "Bt = Benzotriazol-1-yl"}},
  "iupac": [{"label": "3ae", "name": "(S)-3-(2-benzyl-3-pentyl-5-phenyl-2,3-dihydroisoxazole-4-carbonyl)oxazolidin-2-one",
             "doc_id": "W4401793206-si", "page": 4, "quote": "(S)-3-(2-benzyl-3-pentyl-5-phenyl-2,3-dihydroisoxazole-4-carbonyl)oxazolidin-2-one (3ae)"}],
  "hrms": [{"label": "3ae", "observed_mz": 421.2118, "adduct": "[M+H]+", "observed_formula": "C25H29O4N2",
            "ppm_tol": 5.0, "doc_id": "W4401793206-si", "page": 4,
            "quote": "HRMS (ESI) m/z: [M + H] + calcd for C25H29O4N2 421.2122; found: 421.2118."}]
}
``

- 校验：每条 quote 必须逐字出现在所引 (doc_id,page) 的索引文本中；abbrev 必须是带 quote 的对象
  （纯字符串会被 ABBREVIATION_QUOTE_REQUIRED 拒绝）；observed_mz>0、adduct 必填、
  observed_formula 可解析、ppm_tol>0。任一不满足 → 整包拒绝（QUOTE_NOT_GROUNDED /
  QUOTE_PAGE_MISMATCH / INVALID_HRMS_TARGET），**不写入任何 target**。
- 落地：abbrev 广播到本篇所有 units；IUPAC/HRMS 按 label 挂到匹配 units（label 尚未出现则
  *_LABEL_PENDING 保留在 paper 级，等表格读取建 unit 时自动套用）；对已有结构但未做 HRMS 的
  unit 立即跑确定性 check-hrms；文本先验对已具备结构的 units 会触发 HRMS 门禁。
- iupac / hrms 的 label 必须对应 unit 的 label/alias（如产品编号 12a、T1-01、3ae）。

#### 2) agent2_table_read

``json
{
  "kind": "agent2_table_read", "paper_id": "W2007448868", "task_id": "W2007448868.agent2_table_read.table-001.r1",
  "table_id": "table-001", "doc_id": "W2007448868-main", "page": 3,
  "rows": [{
    "entry": "a", "labels": ["12a", "11a"], "product_label": "12a", "substrate_label": "11a",
    "yield_raw": "92%", "yield_percent": 92,
    "conditions": {"solvent": "EtOAc", "reagents": ["..."], "temperature": "rt", "time": "12 h", "atmosphere": "N2"},
    "footnotes": ["..."], "row_text": "a | ... | 92",
    "bbox_pdf_points": [168.177, 140.796, 260.949, 177.522],
    "evidence_refs": [{"doc_id": "W2007448868-main", "page": 3, "quote": "a | ... | 92", "bbox": [168.177, 140.796, 260.949, 177.522]}]
  }],
  "evidence_refs": [{"doc_id": "W2007448868-main", "page": 3, "quote": "Table 1. ..."}]
}
``

- 逐行忠实转录：yield_raw 保留原文（%、~、>、<、NR），labels 只抄印刷编号，表无印刷编号用
  entry/行序并在 entry_note 说明；不得伪造 label 或结构。
- 每行必须带 evidence_refs（doc_id + 正整数 page；可继承顶层表级 evidence）。可选
  bbox_pdf_points（单分子格 bbox）或已有 crop_path：状态机据此从 PDF 渲染单分子裁图到
  <state>\crops\<label>.png（zoom 4.5），供结构任务使用。
- 落地：按行建 pending units（family_id/table_id/entry/yield/conditions 入账），family 标
  read；行数与 expected_rows 不符记 ROW_COUNT_MISMATCH 警告。重复/已存在 label 拒绝。新 units
  会自动套用 paper 级 IUPAC/HRMS targets；下一步 skill-next 为它们创建文本先验（若未做）与
  结构任务。

#### 3) agent2_structure_result（核心化学门禁）

``json
{
  "kind": "agent2_structure_result", "paper_id": "W4401793206",
  "task_id": "W4401793206.agent2_structure_plan.3ae.r1", "label": "3ae", "round_id": 1,
  "product_smiles": "CCCCC[C@H]1C(C(=O)N2CCOC2=O)=C(c2ccccc2)ON1Cc1ccccc1",
  "reactant_smiles": ["CCCCCC=[N+]([O-])Cc1ccccc1", "O=C(C#Cc1ccccc1)N1CCOC1=O"],
  "abbrev": ["Bt=*n1nnc2ccccc32"],
  "route_used": "opsin",
  "compare_image": "_scratch/chemex_v2_p5/skills/W4401793206/compare/3ae_r1_ketcher.png",
  "evidence_refs": [{"doc_id": "W4401793206-si", "page": 4,
                     "quote": "(S)-3-(2-benzyl-3-pentyl-5-phenyl-2,3-dihydroisoxazole-4-carbonyl)oxazolidin-2-one (3ae)",
                     "bbox": [90.0, 137.233, 451.557, 147.727]}],
  "visual_review": {"verdict": "MATCH", "issues": [], "notes": "optional inline review; canonical flow uses a separate agent2_visual_review task"}
}
``

校验（全部在落账前完成，任一失败整包拒绝、状态不变、任务保持开放）：

- product_smiles 必填；经 tool_cli._verify_one（RDKit + abbrev 展开）校验：valid=true 且
  has_dummy=false，取 canonical_smiles 入账；非法/带 dummy → INVALID_SMILES。
- reactant_smiles 必填（非空数组；字符串按 . 拆为多个反应物）；每个反应物同样经 verify-chem 取
  canonical，非法/dummy → INVALID_SMILES；空 → REACTANT_SMILES_REQUIRED。可附 abbrev
  （NAME=*FRAGMENT 或 {"Bt":"*n1nnc2ccccc12"}；编号位点 1=...、1,2=... 同 verify-chem 规则），
  产物与反应物共用展开定义。
- evidence_refs：至少一条 doc_id + 正整数 page + 非空 quote（图内/原文片段或明确说明
  “figure crop: ...”）；缺失 → EVIDENCE_REQUIRED。结构证据不做文本逐字强校验（图内结构是合法
  证据），但文本类先验必须逐字 grounding。
- compare_image：必须存在且为图片文件（Ketcher 并排图，左原图裁图/右回画；用
  tool_cli render-mol --batch 的 compare_crop 生成）；缺失 → COMPARE_IMAGE_REQUIRED，路径不
  存在 → COMPARE_IMAGE_NOT_FOUND。视觉门禁不可跳过。
- 确定性 HRMS：若 unit 有 hrms_target（文本先验或种子提供），立即用 check-hrms（电子质量校正，
  默认 ppm_tol=5）计算 status/calc_mz/delta_ppm/formula_relation/...。MATCH 才可继续；MISMATCH
  保留冲突（hrms_state=conflict、hypotheses[] 双记录、compare_image 保留）并进入补救/终审流程。
  目标缺失时结构可先验证，随后由文本先验补齐目标并自动重跑 HRMS。
- 成功后：structure_state=verified、refresh_required=false、compare_image 与 repair/recrop
  历史入账；常规路径下（未内联 visual_review）状态转 awaiting_visual_review，skill-next 生成
  独立 agent2_visual_review 任务。若内联 visual_review 且为 MATCH 且 HRMS verified 且 reactants
  齐全 → 直接 converged；内联 MISMATCH 按视觉失败处理。
- 每次成功/失败尝试都记入 hypotheses[] 与 repair_history[]；round_id 必须等于当前任务/unit 的
  round（旧 round 被拒）。
- 备注：tool_cli 的 opsin/ocsr/render-mol 等由子 agent 或主控在写 payload 前调用；主控在提交前
  应核对 canonical 与 compare_image，但**最终以 skill-commit 的确定性重验为准**。

#### 4) agent2_visual_review

``json
{
  "kind": "agent2_visual_review", "paper_id": "W2007448868",
  "task_id": "W2007448868.agent2_visual_review.12f.r2", "label": "12f", "round_id": 2,
  "verdict": "MISMATCH", "issues": ["right ring appears six-membered; left is spiro five-membered"],
  "suggested_action": "RECROP", "recrop_bbox_pdf_points": [176.0, 381.0, 228.0, 425.0],
  "notes": "crop cuts the lower substituent"
}
``

- verdict 只能是 MATCH/MISMATCH（接受 PASS/OK/FAIL 等别名）。MATCH：visual_state=verified，若
  HRMS verified 且 reactants 齐全 → converged；若 HRMS 目标仍缺失则等待文本先验（awaiting_hrms）。
- MISMATCH：visual_state=conflict、visual_conflicts+1；消耗一轮补救（repair_count+1、
  round_id+1）。suggested_action=RECROP（建议附 bbox）→ 下一步生成 recrop 任务；否则生成新一轮
  agent2_structure_plan。预算（2 次补救/3 轮）耗尽 → needs_review + review_packet，保留并排图与
  问题列表。

#### 5) recrop_result

``json
{
  "kind": "recrop_result", "paper_id": "W2007448868",
  "task_id": "W2007448868.recrop.12f.r2", "label": "12f", "round_id": 2,
  "bbox_pdf_points": [176.0, 381.0, 228.0, 425.0], "zoom": 4.5, "reason": "include full spiro ring"
}
``

- 给 bbox_pdf_points（PDF points，左上原点）时，状态机确定性渲染到
  <state>\crops\<label>_recrop_r<round>.png（默认 zoom 4.5）；也可给已存在的 crop_path（须在
  隔离区，如主控用 render-crop 生成的图）。两者皆无 → RECROP_BBOX_REQUIRED；渲染失败 →
  RECROP_RENDER_FAILED。
- 更新 crop_path、crop_bbox_pdf_points，追加 recrop_history（bbox/新旧路径/评分/任务/时间）；
  释放同一轮的 agent2_structure_plan（重读新裁图）。本轮补救计数已在视觉 MISMATCH 时计入，不
  重复扣。skill-init --no-legacy-structure-cache 的种子重解也可从干净裁图重来。

#### 6) audit

``json
{
  "kind": "audit", "paper_id": "W4401793206", "task_id": "W4401793206.audit.paper.r1",
  "findings": [
    {"label": "3ae", "kind": "ok", "detail": "HRMS MATCH (-0.911 ppm, formula ion C25H29N2O4); structure verified; reactant_smiles present"},
    {"label": "3oi", "kind": "conflict", "detail": "HRMS formula mismatch: candidate C20H27N2O4 vs printed C22H27O4N2; needs human review"}
  ],
  "dispatch": [
    {"label": "3ae", "action": "none", "reason": "converged"},
    {"label": "3oi", "action": "flag", "reason": "formula conflict retained; human decides in loopback workbench"}
  ],
  "notes": "No auto-confirm; human review only."
}
``

- 只允许在全部 units 终态后提交；findings[]（label/kind/detail）与 dispatch[]（label/action:
  none|reread_text|read_table|repair_structure|recrop|flag; reason）。未知 label 记
  AUDIT_DISPATCH_UNKNOWN_LABEL 警告；action 含 confirm/approve/freeze →
  HUMAN_CONFIRMATION_FORBIDDEN。提交后 phase=ready_for_human、audit_status=committed、无待办
  任务；本 Skill 到此结束，**不写生产库、不确认人工审核**。

## 主控标准循环（DSH main agent 照做）

1. skill-init --paper <ID>：检查 phase、units 计数、documents/agent1_page_images/si_index、
   tasks.open_kinds 与 warnings；记录 seed.source 与 refresh_policy。
2. 循环：
   - skill-next --paper <ID> 读取 phase/tasks/progress/next。
   - 若 phase == "ready_for_human" 且 tasks == []：进入步骤 4。
   - 对 tasks[] 按 subagent 派发 DSH 原生子 agent：把 prompt、image_paths（或 text_paths）与
     payload_path 交给它；多个任务可并行（同一 unit 的轮次由 round_id 串行：先 commit 再取下一
     轮）。**禁止**调用 HTTP VLM；**禁止**手写 SMILES；结构任务如缺 compare 图，先按 prompt 用
     chemex.tool_cli render-mol --batch --renderer ketcher 生成并更新 payload 的 compare_image。
   - 子 agent 写 JSON 后，主控调用 skill-commit --paper <ID> --payload <payload_path>；检查
     ok/accepted/warnings 与 next。若 ok=false，按 error_code 修正子 agent 输出（quote 错 →
     重读对应页；SMILES 非法 → 回工具重取 canonical；缺 reactant/compare → 补读/补渲染），再提交
     同一开放任务；不要伪造字段绕过。
   - 以 next 或下一次 skill-next 继续，直到 phase == "ready_for_human"。
3. skill-audit-view --paper <ID>：查看 counts（passed/missing_slots/hrms_conflicts/
   visual_conflicts/review_packets/pending_tasks/audit_committed）、delta_from_previous、
   per_paper_counts、review_packets、pending_tasks；把 review_packets.json、
   audit_summary.json/.md、state.json 交给 loopback 审核工作台。
4. **人工审核**：只在本机 chemex editor（127.0.0.1 loopback）中由用户完成确认；本 Skill 与
   skill-commit 永远不写 human_confirmed、不写生产 02_reactions\chemex.sqlite3。人工可将冲突/
   缺口退回重跑（skill-init --force [--no-legacy-structure-cache] 重建后按新轮次继续）。

## 状态与工件（_scratch\chemex_v2_p5\skills\<PAPER>\）

- state.sqlite3：权威 SQLite 账本（papers / units / tasks / commits），WAL；含 limits、
  no_legacy_structure_cache、seed、每 unit 证据/假设/repair/recrop 历史、每 task 状态与 payload
  sha（幂等）。
- state.json：当前快照（phase、counts、units、open_tasks、meta 摘要）。
- next_batch.json：最近一次 skill-next/skill-commit 输出的任务批次。
- payloads/<task_id>.json：子 agent/主控写入的结构化结果（提交时读取）。
- agent1_pages/（主文 90-DPI 页面图）、texts/（逐页文本）、text_index.json、si_index.json、
  table_crops/、scheme_crops/、crops/（单分子/重裁）、compare/（Ketcher 并排图，路径由 payload
  指定；建议放 <state>\compare\）、ref_pages/（按需高分辨率页图）。
- review_packets.json：needs_review/冲突 units 的只读审核包（candidate、reactants、HRMS
  target/result、compare_image、crop、repair/recrop 历史、evidence、问题清单）。
- audit_summary.json / audit_summary.md / audit_history.jsonl：skill-audit-view 生成的精简增量
  摘要（passed、缺失槽位、HRMS 冲突、视觉冲突、review packets、待办任务、跨 paper 计数、与上次
  视图的 delta）。
- commits 表保留 accepted/rejected 尝试（payload sha、error_code、result），用于审计与幂等，
  **rejected 不改 units/tasks**。

### 限额与失败语义（账本持久化）

| 事件 | 处理 | repair_count / round_id |
| --- | --- | --- |
| 无效 payload（未 grounding、非法 SMILES、缺 reactant/compare/evidence、旧 round、人工确认字段） | 整包拒绝，ok=false + error_code；状态不变，任务仍开放可重交 | 不变 |
| agent2_structure_result HRMS MISMATCH / ERROR | 保留结构+冲突+compare 图；hrms_state=conflict；repair_history+1；未超限→下一轮 agent2_structure_plan；超限→needs_review+review_packet | 未超限：+1 / round+1；超限：保持 2 / 3，终态 |
| agent2_visual_review MISMATCH | visual_state=conflict；RECROP→下一轮 recrop 任务；否则下一轮结构任务；超限→needs_review+review_packet（保留并排图/issues） | 同上 |
| recrop_result | 渲染/登记新裁图、recrop_history+1；释放同轮结构任务（不重复扣限额） | 不变（已由视觉失败计入） |
| HRMS_TARGET_MISSING（文本先验已完成仍无 target） | 走补救/终审；最终 needs_review+review_packet | 同上 |
| audit 提交发现仍有非终态 unit | 接受并记 AUDIT_WITH_NON_TERMINAL_UNITS 警告；不伪造收敛 | 不变 |

- 所有终态 unit：converged（结构 verified + 视觉 verified/seeded + HRMS MATCH + reactant_smiles
  非空）或 needs_review（冲突/缺口/预算耗尽，带 review_packet）。默认 P4 种子继承
  converged/needs_review；--no-legacy-structure-cache 下不继承结构收敛，必须重跑。
- 缺失槽位口径：product_structure（structure_state 非 verified）、hrms（hrms_state 非
  verified）、reactant_structure（reactant_smiles 为空）、visual_review（结构 verified 但视觉
  既非 verified 也非 seeded）。seeded 的历史结构不伪造视觉复核；legacy_audit_counts 仅作
  provenance，不冒充 P5 audit。

## 化学工具速查（确定性；批量优先）

所有工具：.venv\Scripts\python.exe -m chemex.tool_cli <cmd> [--batch <file>]；单条/批量均只输出
一个 JSON；批量每项 {"id":...,...}，结果在 results[].data。缓存 --cache-db/--cache-dir 必须在
_scratch 下（生产树被拒）。

- inspect-pdf --pdf <PDF> [--si-pdf <SI>] --cache-dir <dir> → 骨架/表/Scheme/SI 文本摘要；
  kept=false 谱图/图表跳过；废表（DFT/NMR/IR/HRMS/晶体/条件筛选等）不进队列。
- render-crop --pdf <PDF> --page <p> --bbox x0,y0,x1,y1 --zoom 2.5..4.5 --out <crop.png>
  （≥2 张走 --batch；脚注在 bbox 外须扩 bbox 重裁）。
- opsin --batch <json>（id,name）→ status=OK 的 smiles 交 verify-chem；NOT_FOUND/TIMEOUT 如实
  记录并回退 OCSR。
- ocsr --batch <json>（id,image；单张 --image）→ objects[{smiles,esmiles,abbreviations,bbox,
  confidence}]；空结果不猜结构。
- verify-chem --batch <json>（id,smiles,abbrev,reactants；单条 --smiles/--abbrev/--reactants）→
  valid/canonical_smiles/formula/exact_mass/has_dummy/abbreviations_applied；命名缩写
  Bt=*n1nnc2ccccc12、编号位点 1=*c1ccccc1、双位点 1,2=*CCCCC*、同号双位点螺环 1=*CCCCC*。
  valid=true & has_dummy=false 的 canonical_smiles 是唯一入账形式。
- check-hrms --batch <json>（id,smiles,observed_mz,adduct,observed_formula,ppm_tol；单条
  --smiles --observed-mz ...）→ status/calc_formula/calc_mz/delta_da/delta_ppm/mass_match/
  formula_match/formula_relation/charge/electron_correction。formula mismatch 即 MISMATCH。
- render-mol --batch <json>（smiles,out,compare_crop,align_template,rotate,flip_x,flip_y,label,
  renderer:"ketcher",ketcher_dir；单条 --smiles --out ...）→ out_path,renderer,aligned,compared,
  width,height,sha256,canonical_smiles。compare_crop 为原 PDF 裁图 → 生成左原图/右回画并排图；
  同系表传同一 align_template；renderer=ketcher 不可用返回 KETCHER_RENDER_UNAVAILABLE（不得静默
  降级）。
- 可选隔离候选落库（非本状态机必需，绝不写生产）：save-candidate --db <isolated.sqlite3>
  --batch <json>（reaction_id,product_smiles,reactant_smiles,evidence_refs,status,mapping,
  objects；--db/--cache-db 指向生产树或 02_reactions 被 PRODUCTION_DB_FORBIDDEN 拒绝；非法
  SMILES → INVALID_SMILES；缺 doc_id+正 page → EVIDENCE_REQUIRED；hrms_status=MISMATCH 强制
  needs_review）。

## 提交前自检 / 交付给人工的清单

- 每个 converged：product_smiles 是 verify-chem 的 canonical（无 dummy）、reactant_smiles 非空
  且均经 verify-chem、HRMS MATCH（或文本先验确认无 HRMS target 时的明确处理）、Ketcher
  compare_image 存在且视觉复核 MATCH/seeded、evidence_refs 有 doc_id+正 page+非空 quote。
- 每个 needs_review：review_packets.json 有包（reason、candidate、reactants、HRMS target/
  result、compare_image、repair/recrop 历史、questions、evidence）；冲突保留双假设；不静默改值。
- skill-audit-view：counts.missing_slots、missing_reactant_smiles、hrms_conflicts、
  visual_conflicts、review_packets、pending_tasks、audit_committed 与 per_paper_counts 一致；
  review_packets.json、audit_summary.json/.md、state.json 已更新且均在
  _scratch\chemex_v2_p5\skills\<PAPER>\ 下。
- 无任何手写/改写 SMILES；无未 grounding 的文本 quote；无越限的 round/repair；无
  human_confirmed；无生产写入；.agents/skills/chemex-extract-paper/SKILL.md 与仓库
  chemex/skills/chemex-extract-paper/SKILL.md 一致（sync_skills --check 通过）。

## 最小闭环示例（W200 12f 的 P4 结果 → P5 新鲜重解思路）

1. skill-init --paper W2007448868 --no-legacy-structure-cache --force：7 units 全部 pending
   （stale_structure 保留 P4 的 canonical/compare 历史作 provenance），文本先验用 P4 种子
   （P5 audit 仍需独立提交）。
2. skill-next --paper W2007448868：7 个 agent2_structure_plan 任务，每个带裁图 + 页图、labels
   （如 12f/11f）与 round_id=1。派发 7 个 chemex-structure-reader 并行读取。
3. 12f 子 agent：对裁图做 render-crop（必要时）→ opsin/ocsr（如 P4 的 12f 需 template-graft +
   Bt=*n1nnc2ccccc12 / 1=... 编号位点）→ verify-chem --batch 取 canonical → render-mol --batch
   --renderer ketcher --compare-crop <12f.png> 生成并排图 → 写
   payloads/W2007448868.agent2_structure_plan.12f.r1.json（含 reactant_smiles、compare_image、
   evidence_refs、route_used）。skill-commit 重验 verify-chem + check-hrms（12f 为 [M+Na]+
   410.170），通过后 awaiting_visual_review，skill-next 给 agent2_visual_review 任务。
4. 视觉子 agent 若认为裁图不全（如 P4 的 round1 12f），返回 MISMATCH + suggested_action=RECROP
   + recrop_bbox_pdf_points → repair_count=1, round_id=2 → skill-next 给 recrop 任务 →
   recrop_result 渲染新裁图并登记 recrop_history → 下一轮结构任务（round 2）；新一轮视觉 MATCH
   → converged。若仍失败，最多到 repair_count=2, round_id=3；再失败则 needs_review +
   review_packet。
5. 全部 7 units 终态 → skill-next 给 audit 任务（phase=ready_for_human, audit_status=pending）
   → chemex-auditor 提交 audit → phase=ready_for_human, audit_status=committed, tasks=[]。
6. skill-audit-view --paper W2007448868 输出计数并写审核工件；人工只在本机 loopback 工作台确认
   （本 Skill 不确认、不写生产库）。

## 备注：与 P3/P4 旧脚本的关系

- 旧 chemex/scripts/run_vlm_agent_pilot.py、chemex/agent/vlm_loop.py、run_agent_pilot.py 为
  P3/P4 历史基线与回归对照（vlm_loop 旧放飞机制仍可复用于离线回归），但 **P5 默认主控不调用
  它们、不调用 HTTP VLM**；P5 的新鲜结构重解由 --no-legacy-structure-cache 重新排任务，经 DSH
  原生子 agent + 同一套 verify-chem/check-hrms/render-mol 确定性门禁完成。
- 本 Skill 的机器状态与审核工件是 _scratch\chemex_v2_p5\skills\<PAPER>\ 下的 SQLite + JSON；
  不修改 editor.py、static/、README.md、reports/、chemex/agent/**、chemex/hrms.py、
  chemex/tool_cli.py、chemex/cache.py 或生产库。
