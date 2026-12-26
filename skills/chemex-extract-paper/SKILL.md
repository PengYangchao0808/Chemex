---
name: chemex-extract-paper
description: 宿主亲读原文与 SI，经本地并行工具校验，提交逐篇化合物和反应草稿供 8765 复核。
---

# 宿主精读协议

从 Phobol 根目录仅用 .\.venv\Scripts\python.exe。严禁联网推理、自动签核和直接写库。多篇由宿主分发，每篇一个写者。工具值仅供导航、候选和计算。

1. python -m chemex tool prep-paper --input request.json 核对文件哈希与页缺口，用 work-queue 领表或 Scheme，evidence-search、table-bundle 定位。用 render-batch 看 4× 原图。宿主亲读图注、楔虚线、脚注和条件。vision-propose 与 chem-lookup 只给提示。先核母核 Ketcher 并排图，再展开 Scope。
2. python -m chemex skill-init --mode recursive --paper ID --state-root .cache/chemex/host-agent/skills。后续 skill-commit、skill-next、skill-audit-view 保持相同参数，提交增加 --payload patch.json。先建 compounds，再按 CID 装配。按篇内确切标号区分 cis/trans、exo/endo、ent、rac、(+)/(-)、撇号及盐型，不用 IK14 合并。禁止 via/skip。记录化合物和反应各自的 evidence 数组，每处含 doc_id、物理页 page 从 1 起、原文 quote 或 PDF 坐标 bbox。
3. 机器可校验字段如下。stereo_scope 的 null 表示无声明。首版 revision 为 0，以后只提交变更，保留旧版证据。
```json
{"stereo_scope":["absolute","relative","racemic","meso","epimeric_mixture",null],"required":["id","reactant_cids","product_cids","evidence"],"compound_required":["cid","label","evidence"]}
```
顶层含 paper_id、revision、compounds 和 items。化合物可填 smiles、salt_form、stereo_scope。每个反应按序拆产物槽，标 product_group、ratio 和 yield_scope，不平分总收率。条件原文放 conditions.conditions_raw。保留 not_formed、trace、complex_mixture 与不确定项。多步拆反应或填 substeps，跨步收率用 sequence，不可拆的单釜串联显式标 is_one_pot_tandem。HRMS 须有原文实测值和证据下标 ref。禁止将推测中间体写成已实做。
4. verify-batch 并行核验五层、中心、立体和质量。pass2_triggers 命中时只重看相关局部，逐次保存 pass2_round 和 notes。冲突保留双方版本并进入 RECONCILE_COMPOUND。返工至多 2 轮，未决标 UNRESOLVED。快照先 validate 后交 8765。每篇记录耗时、命中、覆盖、存疑处，宿主没提供 token 数时标未知。
5. Tier-A 全审和盲检，Tier-B 保留条件、拆槽、全审 flagged 与 ≥20% 分层抽检。仅人工可解冻后签字。只经 human_reviews → p6c_promote → litrxn freeze 发布。

旧 P6-C 兼容入口只用于原有台账，省略 --mode recursive。不要在两种模式间复用状态目录，旧扁平记录只作迁移投影。
