# W2-A · Depiction-Agent —— 状态报告

**任务**：`task-6`。**执行**：w2-depiction。**写作用域**：
`skills/chemdata/scripts/render.py`、`apps/local/chemex_local/depiction/**`、
`apps/web/src/depiction/**`、`apps/local/tests/w2_depiction/**`。

本文件按切片追加，每个切片都记录**真实命令输出**。

## 模块清单

| 文件 | 行数（量级） | 作用 |
|---|---|---|
| `apps/local/chemex_local/depiction/__init__.py` | 40 | 公开导出（`render_native`/`align_to_template`/`apply_pose`/`register_depiction_routes`） |
| `apps/local/chemex_local/depiction/molblocks.py` | 260 | molblock 解析、**原生 2D 构象判定**（全 0/共线/3D 拒绝）、`Mol.depiction` 规范化、坐标原样返回 |
| `apps/local/chemex_local/depiction/render.py` | 250 | `render_native`（原样绘制）+ `render_reaction_card`（按 role 拼接、箭头/条件独立 `<g>`） |
| `apps/local/chemex_local/depiction/align.py` | 460 | `align_to_template`：模板筛选 → 完整子结构/原子映射 → 2s MCS → 复排序/歧义/超时；`GenerateDepictionMatching2DStructure` 产出独立衍生物 |
| `apps/local/chemex_local/depiction/pose.py` | 220 | `apply_pose`（几何中心 90° 旋转/镜像）+ 楔键重建 + 立体身份 round-trip（不一致抛 `PoseInvariantError`） |
| `apps/local/chemex_local/depiction/routes.py` | 240 | `POST /api/v2/chem/render`（native + alignment，替换 W1-A 的 501 桩） |
| `skills/chemdata/scripts/render.py` | +75（新增，未改旧逻辑） | 新增公开 `molecule_svg_inner` / `mol_svg`：对已有 `Mol` 绘制而不经 SMILES 重解析 |

## 切片 1 · 原生渲染 ✅

**行为**
- 合法 2D 构象（非全 0、非共线、|z| ≤ 1e-3）→ **不重算坐标**，`depiction.basis="native"`、
  `coordinate_origin` 原值返回；渲染前后请求对象深比较相等。
- 仅 `canonical_smiles`、或 molblock 坐标退化/3D → 生成坐标并标 `basis="generated"`、
  `coordinate_origin="generated"`。
- 反应卡：左（substrate/reagent/catalyst/additive/other）→ 箭头 → 右（product/byproduct）；
  SVG 结构为三个独立分组 `data-part="structures" | "arrow" | "conditions"`，条件文字只出现在
  `conditions` 分组内。

**门禁（真实输出）**

```
& $PY -m pytest apps/local/tests/w2_depiction/test_native.py -q
13 passed in 0.06s
```

覆盖：坐标逐位相同（`actual == expected` 元组比较）、请求不被修改、主题中性（`currentColor`、
无 `#000000`、XML 合法）、全 0 坐标退化、共线坐标退化、真实 3D 构象、尺寸拒绝（10/0/5000）、
空结构报错、反应卡条件不泄漏进分子分组、缺一侧参与者报错、未解析参与者画虚线占位。

## 切片 2 · 模板对齐 ✅

**选模板**：同论文（调用方传入该 `Paper.templates`）+ 同 `scope_label` + 同 `role`，
`template_id` + `revision` 精确匹配；候选按 `(template_id, revision)` 稳定排序。

**MCS 参数（冻结取值，测试逐项断言）**

| 参数 | 取值 |
|---|---|
| `timeout` | `2`（秒，`MCS_TIMEOUT_SECONDS=2.0` → `int(round())`） |
| `atomCompare` | `rdFMCS.AtomCompare.CompareElements` |
| `bondCompare` | `rdFMCS.BondCompare.CompareOrderExact` |
| `ringMatchesRingOnly` | `True` |
| `completeRingsOnly` | `True` |
| `matchValences` | `False` |

**排序规则**：`(-匹配重原子数, 坐标 RMSD)`；RMSD 用 Kabsch 最优真旋转（不允许反射）。
前两名**完整度相同但原子映射不同**且 `|ΔRMSD| < 0.10 Å` → `ambiguous`。
匹配重原子 `< 4` 或覆盖 `< 较小骨架的 60%` → `no_match`；`rdFMCS` 返回 canceled → `timed_out`。

**四种结果构造**（全部显式返回，不抛异常）

| 结果 | 构造方式 | 测试用例 |
|---|---|---|
| `aligned` | 苯环模板 `O=C(O)c1ccc(Cl)cc1` ↔ 酯 `COC(=O)c1ccc(Cl)cc1`（完整子结构） | `test_aligned_result_uses_template_orientation` |
| `ambiguous` | 苯模板 `c1ccccc1` ↔ 甲苯 `Cc1ccccc1`（多个环自同构映射 RMSD 相同） | `test_ambiguous_symmetric_solutions` |
| `no_match` | 乙烷模板（匹配 2 个重原子 < 4）；或芳香/脂肪链 `c1ccccc1CCCC` ↔ `C1CCCCC1CCCC`（5/10 = 50% < 60%） | `test_no_match_when_template_is_too_small` / `test_no_match_when_coverage_is_below_sixty_percent` |
| `timed_out` | 注入返回 `canceled=True` 的 `_find_mcs` 结果（MCS 搜索属 NP-hard，现有 fixture 上真实 2s 未触发） | `test_timed_out_is_returned_not_raised` |

**门禁（真实输出）**

```
& $PY -m pytest apps/local/tests/w2_depiction/test_align.py -q
12 passed in 0.06s
```

覆盖：模板筛选（scope/role/revision/id）、对齐后锚点与模板坐标偏差 < 0.05 Å、原始 molblock 不被改动
（请求深比较 + 字节字符串相等）、衍生物为独立 V3000、带 atomMap 的输入不崩、
三类显式失败、MCS 参数冻结、阈值常量冻结。

## 切片 3 · 位姿变换 ✅

**行为**：以分子坐标**几何中心**为轴，`rotate_quarters` 0..3 + `flip_x`/`flip_y`
（先镜像后旋转，右手 90°）；变换后 `Chem.WedgeMolBonds` + `AssignStereochemistry(cleanIt=True, force=True)`
重建楔键；与变换前比较 canonical SMILES、全部手性中心、每条双键 `GetStereo()`+`GetStereoAtoms()`、
全部同位素、全部增强立体组（`StereoGroupType`+原子集合）。任一不同 → `PoseInvariantError`，不静默保存。

**门禁（真实输出）**

```
& $PY -m pytest apps/local/tests/w2_depiction/test_pose.py -q
14 passed in 0.05s
```

覆盖：四次 90° 回转坐标最大偏差 ≤ 1e-9 且立体签名一致；flip_x/flip_y/双镜像后化学身份不变而图形改变；
含手性+E/Z+同位素+增强立体组的分子在 3×2×2 全部位姿下签名一致；注入"改手性"的变换必须抛
`PoseInvariantError`；`apply_pose_to_structure` 返回独立 V3000 且不改输入；位姿累加与回绕；
非法位姿参数拒绝。

## 切片 4 · 路由 ✅

```
& $PY -m pytest apps/local/tests/w2_depiction/test_routes.py -q
8 passed in 0.28s
```

覆盖：native 信封恰好四字段、alignment 返回 `aligned`（不再 501）且 SVG 带
`data-alignment="aligned"`、未知模板 → `no_match` 200、无 workspace → `no_match` 200、
非法 width → 400 错误信封、revision 类型校验、**同路径旧 501 桩被替换**（路由数恰好 1）、
**在真实 `create_app()` 上挂载**：W1-A 的 `POST /chem/render` 被替换后 native 与 alignment 均 200
（不是 501/405）。

## 切片 5 · 浏览器即时预览 ✅

`apps/web/src/depiction/DepictionPreview.tsx`：

- 直接消费 `RenderResult.svg`，以 `data:image/svg+xml` 的 `<img>` 呈现（沿用 W1-B
  `evidence/svgData.ts`：图片文档无法脚本化宿主页）。
- `isUsableSvg()` 只接受 `<svg…</svg>` 且拒绝 `script`/`foreignObject`/`iframe`/`javascript:`；
  不可用或浏览器 `onError` → **回退调用一次** `adapter.render(request)`（即 `POST /api/v2/chem/render`），
  失败原因原样显示（`role="alert"`），不吞错。
- **不引入 RDKit.js / Indigo WASM**：本波以 Python 服务端 RDKit 渲染为唯一权威，浏览器不持有第二套坐标引擎。

```
& $NODE $PNPM -C apps/web run test tests/w2_depiction
 Test Files  1 passed (1)
      Tests  9 passed (9)
```

覆盖：inline SVG 不触发服务端；无结果/非法 SVG 触发且只触发一次回退；`onError` 后重取并标记
`data-fallback="true"`；服务端 reject 显示原文；服务端返回含 `script` 的 SVG 被拒；
无结果且无回退时给出错误而不是空白。

## 门禁总表（全部真实执行，EXIT=0）

| 门禁 | 命令 | 真实结果 |
|---|---|---|
| W2-A 交付门禁 1 | `& $PY -m pytest apps/local/tests/w2_depiction tests/chemistry/test_render.py -q` | **51 passed, 0 failed, 0 skipped**（0.33s） |
| V1 化学（本波不得退化） | `& $PY -m pytest tests/chemistry -q` | **41 passed**（2.29s） |
| V1 Python 全量（基线 143） | `& $PY -m pytest tests/chemistry tests/skill tests/regression -q` | **143 passed**（4.81s）—— 未退化 |
| 本地服务全量 | `& $PY -m pytest apps/local/tests -q` | **181 passed**（W1-A 134 + W2-A 47） |
| Web 预览单测 | `& $NODE $PNPM -C apps/web run test tests/w2_depiction` | **9 passed / 1 file**（`vitest` 只扫 `apps/web/tests/**`，故测试放 `apps/web/tests/w2_depiction/`） |
| Web 类型检查（我的文件） | `& $NODE $PNPM -C apps/web exec tsc --noEmit` | 我新增的 `src/depiction/**`、`tests/w2_depiction/**` **无错误**；报错的 3 条全在 W2-B 在建的 `tests/w2_editor/**`（见遗留风险 5） |

## 集成请求（Lead 需要动的文件）

1. **`apps/local/chemex_local/api/routes.py`（必需，一行）**：在 `register_routes()` 末尾
   （`register_review_routes` 之后）加：

   ```python
   from ..depiction.routes import register_depiction_routes
   register_depiction_routes(app, workspace)
   ```

   与注册顺序无关：`register_depiction_routes` 会先删掉同路径旧 `POST` 处理器，再把新路由插到
   `app.mount("/", StaticFiles(...))` **之前**（否则会被 SPA 静态挂载吃掉并回 405）。
   `workspace is None` 时（`create_app(None)`）仍可挂载：native 渲染正常，alignment 回 `no_match`。

2. **`apps/local/tests/w1_core/test_document.py::test_render_alignment_is_unsupported`（必需，跨作用域）**：
   该用例断言 `alignment != null → 501`，集成后应改为 `200` 且 `value.alignment ∈
   {aligned, no_match, ambiguous, timed_out}`、`value.depiction.basis ∈ {native, template, generated}`。
   该文件属 W1-A / Lead，我没有改。

3. **`apps/local/chemex_local/document/render.py`（可选，勿删）**：HTTP 路由被替换后该适配器不再被
   `content_routes` 调用，但 W1-A 的 `test_document.py` 仍直接测试它；本波不动，若 Lead 要清理须连同
   W1-A 测试一起改。

4. **前端挂载点（W1-B/W2-B，可选）**：`DepictionPreview` 已就绪，可直接替换 `ReactionThumb` /
   `DeckFigure` 里的 `<img src={svgDataUri(...)}>`；**无需改 `apps/web/package.json`**（零新依赖）。

## 未达标项（不谎报）

1. **未引入 RDKit.js / Indigo WASM**（任务书允许）。当前浏览器"即时预览"= 展示服务端 SVG + 一次
   `/chem/render` 回退；真正的客户端化学计算（编辑时即时重绘）仍走 W2-B 的 Ketcher/Indigo 路径。
2. **反应卡没有契约端点**：冻结的 `RenderRequest` 只携带单个 `Mol`，无法表达多参与者反应卡。
   `render_reaction_card` 是库函数（有 SVG 分组与条件隔离测试），本波**不申请改契约**。
3. **`timed_out` 只有注入取消结果的单测**：`rdFMCS` 的 2 秒参数被逐项断言，但现有 fixture 上真实 MCS
   在毫秒级完成，没有"真跑满 2 秒"的用例；用 `canceled=True` 的 MCS 结果验证分支，未伪造化学数据。
4. **全量 `pnpm -C apps/web run test` 当前不是全绿**：失败在 W2-B 在建的 `tests/w2_editor/**`
   （13 failed）与其 3 条 `tsc` 报错，与本波文件无关；我的 `tests/w2_depiction` 单独 9/9 通过。
   集成时请 Lead 在 W2-B 收尾后重跑全量。
5. **没有浏览器 e2e**：W2-A 的预览只有 jsdom 单测（`img` 真实解码/主题色继承属人工验收项）。
6. **`prepare_depiction` 对 |z| > 1e-3 的构象按"3D"处理**：会重新生成 2D 坐标，即返回的 `mol` 不再
   带原 3D 投影（原始 molblock 字符串仍原样保留在请求/记录里，未被改写）。

## 遗留风险

1. **歧义阈值是启发式**：`AMBIGUITY_RMSD_EPS = 0.10 Å`；规则对称分子（如苯的 6 重环自同构）会被
   永远判为 `ambiguous`，这是有意的诚实行为（模板确实无法唯一定向），但会让"对齐苯环"这类模板
   需要更不对称的裁剪模板。
2. **RMSD 基于目标当前 depiction 坐标**：只有 SMILES 时目标是生成的坐标，方向任意，但对称解的
   RMSD 比较仍在同一坐标系内进行，不会把非对称误判为对称。
3. **`GenerateDepictionMatching2DStructure` 的映射会被复核**：RDKit 实际使用的 `(ref, mol)` 映射必须
   与我们排序后的最佳映射一致，否则回退到 Kabsch 刚体变换（锚点仍严格落在模板坐标上，测试实测
   最大偏差 0.0 Å）。
4. **模板只来自同一篇 `Paper.templates`**：不跨文献借模板；模板缺 `molblock_v3000` → `no_match`
   （不猜）。
5. **`<img>` 内的 SVG 不继承宿主 `currentColor`**：主题中性标记仍然正确（SVG 自身用
   `currentColor`），但 `<img>` 中的 currentColor 取默认黑/描边色；要真正随主题变色需内联 SVG +
   清洗，属后续视觉优化。
6. **`apply_pose` 依赖 `AssignStereochemistry(cleanIt=True)`**：非法手性标记会被清理，因此 round-trip
   比较能发现"画出的结构不再对应记录"；反过来，若某历史 molblock 本身就带非法标记，`apply_pose`
   会抛 `PoseInvariantError` 而不是修正它——这是"不静默改写化学"的代价。

