# ChemEx V1.1 — 复用计划与执行结果

> ⚠️ **历史快照（已被最新收口报告取代）**：本文件描述的是其标注日期的状态（数字/行为/口令等可能已过期）。当前真值、本轮修复与验收证据见 [FINAL_CLOSURE_ACCEPTANCE_20261216.md](../../60_reports/FINAL_CLOSURE_ACCEPTANCE_20261216.md)。

> 目标：先用旧资产，避免重复实现；无法复用的时候，说清为何不用、当前用什么最小实现补上。
> 资产明细与测试数字见 [legacy_inventory.md](legacy_inventory.md)、[baseline_tests.md](baseline_tests.md)。

## 1. 复用结论表（对照 C0 清单）

| 旧资产 | 检查到的实际状态 | 处置（已执行） | 残余缺口 |
|---|---|---|---|
| MinerU 调用器 | 旧仓库 `.py/.md/.json` 中无 `mineru/MinerU` 命中，环境无 mineru/magic-pdf 命令 | **无可复用调用器**。没有伪装 MinerU；`cache.parse_document` 是 parser 可插的，默认 PyMuPDF 块解析，parse_key 含 parser_version/config_hash | 以后装外部 MinerU 时需按同一 parser 输出契约接一个薄适配器，不重写缓存引擎 |
| PDF 页码定位 / 裁图 | `apps/local/chemex_local/document/pdf.py` 入口 `render_page_image,page_bbox,crop_png…`，核心 import pypdfium2；`test_document.py` 8 个用例因缺该包失败 | **不复用失败入口**；`chemex.cache` 用已装的 PyMuPDF 直接做物理页文本/块、逐字引文定位、bbox 合并、原子 PNG 裁图。旧契约思想（物理页、bbox）保留 | 旧 pypdfium2 适配器不在新运行链；没复制旧代码 |
| PDF 表格裁剪 / Scheme 图片提取 | 旧 `depiction/align/molblocks/pose` 与 R 基团/布局工具能处理结构几何，但不做“自动找反应表”；旧 document 可裁框 | 不迁几何框架；V1.1 从真实命中引文的块 bbox 生成**原文证据裁图**，按页/字段保存，可作为 Scheme/表格/实验段缩略图用；不自动识别表格列或 Scheme 区域 | 自动表格解析/Scheme 结构 region 切分未实现，pilot 报告明确未声称做过 |
| RDKit 结构绘制 | 旧 `skills/chemdata/scripts/render.py` 是 24,040 B 的 RDKit SVG 渲染器；旧 `depiction/render.py` 通过注入加载它 | 独立包不 import 旧 skill（依赖旧 `_common`/路径）；用已装的 RDKit 写 ~50 行 `validate.render_structure`：完整 reaction 画 `ReactionToImage`，只有产物画 `MolsToGridImage` 并标 partial。不重复造绘图引擎 | 旧 SVG 主题/电子转移标注不迁；新图为 PNG |
| SMILES 校验 / canonicalize | 旧 `chemistry.py` 41,585 B、`normalize.py` 47,775 B，入口 `canonicalize,validate,reaction_check` 与 measure 解析；规则有可取处，但绑定旧 schema/错误协议 | 用 RDKit 写最小 `_canonical_smiles`、`validate_structure`，保留八个必须字段、canonical 与结构哈希；产率账本按 V1.1 新契约（范围/上限/0 与 NR 分开） | 未迁旧 rgroup/reaction_check 框架；结构完全无效会被 flag，不试图修复 |
| ChemDraw 粘贴 | 旧 `clipboard/` 9 文件约 2,050 行，依赖 Indigo/win32 剪贴板/fastapi 路由；本轮未跑旧剪贴板套件 | **未接入 V1.1 页面**。没有重写剪贴板解析器，旧实现原样保留 | 用户目前不能从 ChemDraw 粘贴进 V1.1 编辑器；是未满足的兼容项，不冒称通过 |
| 旧结构编辑器（Ketcher React/WASM） | 旧 `apps/web/dist/assets/ketcherCanvas-BAvUoKVO.js` + CSS + `dist/ketcher/*`，旧 E2E 两条真实编辑器测试状态为 fixme | **实际复用**。原样拷贝 14 个非 sourcemap 静态资产（6 js、4 css、3 wasm、1 manifest，41,512,169 B）到 `chemex/vendor/legacy_ketcher`；薄 iframe 宿主（45 行）postMessage 桥接；服务本地提供 `/legacy/` 及 Vite 根别名的只读静态资产 | 编辑器自身有新构建才能升级；本版只用旧构建。真实 Chrome 加载到“Ketcher 就绪”验证（未自动点击确认）；不得不写第二套编辑器 |
| 左右刷卡审核 | 旧 deck 的命令是 `verify/flag/reject/undo`，React 卡片写旧 API；本轮未迁旧 deck | 保留审核语义：确认/需修正/排除/重提取都进同一写入口；V1.1 卡是左右两栏原文证据 + RDKit 图，Meta Bind 按钮/输入，不迁旧 React deck/cloud claim | 没有实现左右滑动手势；没有旧 undo/claim 租赁框架。V1.1 通过追加 `reviews` + 版本冲突保证可追溯，不提供隐式回滚 |
| HTML 协作导出 | 旧 `publication/` SDF/导出、Node bridge、CloudAdapter、Worker/DO；旧 cloud 与双人验收获历史复核 incomplete | **不迁入 V1.1**。只做本地可信 JSONL 的原子导出；不重新做 HTML/云端协作引擎 | 没有 HTML 协作导出、云端 UI/双人协作；这是兼容缺口不是“已完成” |
| 项目列表前端 | 旧 React 工作台项目列表/选中项目逻辑全在 apps/web；旧路由又绑定旧 LocalAdapter | **停止扩展**，V1.1 不复制项目列表 | 只有 CLI 的 `status` 查看全库/卡状态；无独立项目列表界面 |
| 旧下载器、重复文献管理 | 旧 `lit-organizer` 属 LitScout 范围、旧 pipeline archive/manifest 只读；ChemEx 不应下载 | **未迁入**。取已归档 PDF/SI，不改 LitScout/LitRxn，不改下载器 | 不负责联网抓取/下载；不满足下载需求是有意分工，不是待补功能 |
| 旧审核数据模型 | 旧 `workspace` 是 JSONL journal + 自定义 V1/V2 schema；旧 `review/` 用 claim lease/命令 | 采用 V1.1 明确五表：documents/series/reactions/evidence/reviews，SQLite 原生 CHECK/UNIQUE/FK、只读 `v_reactions_v1`；保留 base_revision、revision、changes、reviewer、reviewed_at 的追加日志语义 | 未迁移旧 JSONL/V1 包/发布 schema；历史包若要导入另开迁移，不在本轮声称已迁 |
| 旧 OPSIN name→structure | `skills/chemdata/scripts/name2structure.py` 包装 `_data/v015/opsin/opsin-cli.jar` | **复用底层 jar 能力（非旧包装代码）**：W440 SI 的 47 个系统产物名全部经 OPSIN 2.10.0 解析为 SMILES，RDKit 规范化成功（39 自动 + 8 从原文换行名人工整理后再喂同一 jar） | 只解析了产物名；反应物/原子映射未猜；OPSIN 不是运行期必需依赖，种子内保存产物 SMILES 与来源说明 |

## 2. 为什么这些不算“重复开发已有能力”

- **不用旧 PDF 解析接口**不是因为想造新轮子，而是旧接口的硬依赖 `pypdfium2` 缺失且 8 个基线测试
  失败；旧仓库是冻结资产，不能改它。PyMuPDF 已在环境里可用，直接用它“提取页文本/块/裁图”，
  只写 ~100 行定位与缓存层，没有写 PDF 引擎。
- **不用旧 RDKit SVG 渲染器**是因为它经旧 `document.render` 的 `sys.path` 注入旧脚本；独立 V1.1
  不应在运行时反向依赖冻结仓库。`chemex.validate.render_structure` 只是调用 RDKit 已有绘图 API 的
  小函数，不是新绘图库；而且保留了“只画真实可验证结构”的边界。
- **不导入旧数据结构**：V1.1 的契约明确要求 SQLite 五表/只读 VIEW/新的 cache key；把旧 JSONL
  journal 或旧 V1 包硬粘过来会引入 V2 迁移税并破坏独立性。SQLite 原生能力直接承担唯一约束、
  外键、事务和 `v_reactions_v1`。
- **旧 HTML 协作/Cloud/剪贴板**不做“半套预览”：它们有真实旧依赖与未完成的旧门禁，V1.1 需要的是
  本地审核闭环。保留旧文件不删，能力缺口在报告中明说。

## 3. 新实现与旧资产边界

```text
新代码：chemex/{cache,validate,store,extract,review,editor,cli,util}.py  （Python；无旧运行时 import）
新静态宿主：chemex/static/{editor.html,ketcher_frame.html}
旧资产：chemex/vendor/legacy_ketcher/**（从旧 dist 原样拷贝的 Ketcher/Indigo + Vite deps）
旧包装/旧服务：dsh-plugin-chemdata/** 只读；chemex_local、clipboard、ocsr、publication 运行时不加载
```

- 唯一写入口 `apply_review_patch` 在 V1.1 原生实现；旧 `review.apply_operation` 不调用、不复制。
- 旧 `name2structure.py` 的 jar 只用于 pilot 数据准备；生产 `chemex extract` 的依赖只要求 PyMuPDF、
  RDKit、Pillow，不要求 Java/OPSIN。若以后要内置产品名解析，应作为可选 provider 并在 draft 中标
  `PRODUCT_NAME_TO_SMILES_OPSIN` 来源与需人工复核，而不是静默当实验结构。
- `chemex/vendor/legacy_ketcher/PROVENANCE.md` 记录拷贝来源和编译边界；原仓库未改。

## 4. 下一步建议（不冒充本轮已完成）

1. 若要旧 ChemDraw 粘贴/HTML 协作，给它们做**可选、默认关闭**的独立适配层；在旧依赖未装时
   UI 明示不可用，不把 Indigo/Win32/Node/Cloud 变成 V1.1 主链路硬依赖。
2. 若要 MinerU：只写一个 subprocess parser adapter，产出同样的 `content.md/layout.json/images`；
   parser_version/config_hash 进入 parse_key，然后复测“重复 0 调用”和损坏恢复。
3. 真实化学结构：在人工 Ketcher 会话/未来 OCSR 中补全完整反应 SMILES；继续用
   `STRUCTURE_PARTIAL_NO_REACTANTS/RING_ASSIGNMENT_NEEDS_REVIEW` 提醒，而不是自动猜。
4. 如行数预算被审计，优先合并 `review.py/editor.py` 的重复格式化辅助函数（现阶段用户界面
   简单、边界清晰更重要）；但不要用压缩可读性或删去受信边界换数字。
