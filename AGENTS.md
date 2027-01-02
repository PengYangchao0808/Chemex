# ChemEx 引擎约定

1. tools → state → engine → workbench 单向分层，只可引用本层与下层。路径从项目根与显式参数解析，不得硬编码外部路径。保留 dsh-plugin-chemdata 的只读资源。
2. 禁止模型 HTTP 客户端、提示词批跑和 --online 推理，禁止在 tools、engine、scripts 绑定论文 ID 或手拼 SMILES 补表。宿主看图后的 JSON 补丁只能经 skill-commit 入账。
3. Compound-First。保留 cis/trans/exo/endo/ent/rac/(+)/(-)、撇号及盐型，禁止 IK14 合并。reactant_cids / product_cids 逐槽引用。高证据候选优先展示。连接变化、立体反转、同号异物或产物数变化须保留双方证据和版本，标 RECONCILE_COMPOUND。Scope 先看母核 4× 原图与 Ketcher 对照再扩表。UNSPECIFIED_STEREO、STEREO_FLIP、MULTI_PRODUCT_UNSPLIT、MULTISTEP_COLLAPSED、FORMULA_RULE_MISMATCH、HRMS_MISMATCH 等触发 Pass-2，最多两轮，仍有疑点标 UNRESOLVED。Tier-A 原十篇、全合成、机理锚点走严格 P6-C 全审与盲检。Tier-B 免背景全图和无 HRMS 文献的 90% 门禁，保留条件原文、负例、痕量和产物拆槽，分层抽检 ≥20% 且全审 flagged。
4. 复用 mcs_cache、mcs_solver、mcs_batch、reaction_center、stereo_mapping、unified 索引与快照。只暴露批量 JSON 或句柄，工具结果为 navigation / proposal / calculated，禁止旁路写库。
5. HTML 仅只读。仅人类在 8765 签字形成 human_reviews，经 p6c_promote 和 litrxn freeze 发布 verified_reaction_bundle.v2。机器无 human_confirmed 权限。
6. 提交前运行 tests/test_architecture_guards.py、契约与全量测试。涉及中心、立体或 HRMS 时实跑原十篇 373 行，要求 lost_center == lost_mass == 0，41 组双产物完整。
7. 进度更新 Phobol/docs/status.md。禁止在代码树堆日期报告或擅改旧报告、历史脚本。开工顺序与保护目录见根 AGENTS.md。
8. Avoid unnecessary secondary labels and descriptions. Let the layout do the explaining.
