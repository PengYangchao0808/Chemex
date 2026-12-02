# W2-D · 截图 OCSR：provider 协议、框选裁剪、候选写回

- 分支：`feat/v0.2.0`（基线 `ab17060`，未 commit）
- 作用域内新增：`apps/ocsr/**`、`apps/local/chemex_local/ocsr/**`、`apps/web/src/ocsr/**`、`apps/web/tests/w2_ocsr/**`
- 作用域内修改：`skills/chemdata/scripts/ocsr.py`
- **未**修改：`apps/local/chemex_local/api/**`、`apps/web/package.json`、任何 V1 测试断言

## 结论摘要

| 交付项 | 状态 | 证据 |
|---|---|---|
| 1 · provider 协议（`predict(image_bytes, *, return_confidence=True) -> StructureCandidate`） | ✅ | `apps/ocsr/provider.py`；单例/并发 1 有单测 |
| 2 · 两条入口 `POST /api/v2/chem/ocsr`（multipart / JSON 框选） | ✅ | `apps/local/chemex_local/ocsr/routes.py`；TestClient 走通两条入口 |
| 3 · 同一像素区域 → 同一 `input_sha256` | ✅ | service 级 + **HTTP 级**测试各一条，用同一 PNG 两种路径断言相等 |
| 4 · Molfile → V3000、保留预测坐标、`coordinate_origin="ocsr"` | ✅ | `apps/ocsr/postprocess.py`；`MolToV3KMolBlock`，无 conformer 直接 `decode_error` |
| 5 · 候选不落库（版本不递增） | ✅ | 路由不调用任何 `append_*`；测试断言 journal 字节、`seq`、`version` 前后完全一致 |
| 6 · 接 V1 `chemdata_ocsr` 调用层 | ✅ | `--provider molscribe`（strict）；`tests/chemistry/test_ocsr.py` 3 passed；V1 全量 143 passed |
| 7 · 前端 `OcsrCandidatePanel` | ✅ | 9 个 vitest 用例通过；`loadCandidate()` 注入、stub 显眼、错误可回编辑器 |
| 真实 MolScribe 推理 | ⏭️ skip（环境不可得） | `-m model`：1 passed, 3 skipped，原因见下 |

## 模块

| 文件 | 作用 |
|---|---|
| `apps/ocsr/errors.py` | `OcsrError` + 7 个稳定错误码 → HTTP 状态 / V1 错误码的唯一映射表 |
| `apps/ocsr/provider.py` | `OcsrProvider` 协议、`StructureCandidate`、`MolScribeProvider`、`StubProvider`、`get_provider()`、`provider_status()`、`warmup()` |
| `apps/ocsr/imaging.py` | 解码、空白检测、归一化 bbox → **真实像素**框（half-up + clamp）、规范 PNG、SHA-256 |
| `apps/ocsr/postprocess.py` | 预测 Molfile → 冻结 `Mol` 载荷（V3000、坐标原样保留、`depiction.basis="native"`） |
| `apps/ocsr/service.py` | `recognize_image()` / `recognize_crop()`，两条路径共用 `_recognize_pixels()` |
| `apps/local/chemex_local/ocsr/routes.py` | `register_ocsr_routes(app, workspace)`：一个路径两种 content-type；裁图解析与摘要校验；零写入 |
| `apps/ocsr/tests/**` | 44 个非 model 用例 + 4 个 model 用例 |
| `apps/web/src/ocsr/OcsrCandidatePanel.tsx` + `ocsr.css` | 候选与原图并排、provenance、stub 横幅、错误态回编辑器 |
| `apps/web/tests/w2_ocsr/OcsrCandidatePanel.test.tsx` | 9 个前端用例 |

## 切片 1 · provider 协议

```python
class OcsrProvider(Protocol):
    name: str
    def predict(self, image_bytes: bytes, *, return_confidence: bool = True) -> StructureCandidate: ...
```

- **`MolScribeProvider`**：`molscribe` 延迟 import（`availability()` 只用 `importlib.util.find_spec`，不加载 torch）；
  模型走**模块级缓存** `_MODEL_CACHE[(checkpoint, device)]` + `_MODEL_LOCK`，首调加载、之后复用（有单测证明缓存命中）；
  推理串行化在 `_INFERENCE_SLOT = BoundedSemaphore(1)`，4 线程并发测试断言**峰值并发 = 1**；
  推理/解码异常一律 `OcsrError("decode_error")`，无 Molfile → `decode_error`，绝无假结构。
- **`StubProvider`**：由 `sha256(image_bytes)` 选择固定表里的合法分子 → RDKit 2D 坐标 → Molblock；
  确定性（两次调用结果全等，有单测）；`warnings[0]` 恒为 **`stub_provider: no real model`**（冻结字符串，前后端共用）；
  `confidence = None`（不编造置信度）。
- **`get_provider(name="auto")`**：真实 provider 可用则用之；不可用时回落 stub，并把**精确原因**写进
  `warnings`（`molscribe_unavailable: <reason>`）。`CHEMEX_OCSR_STRICT=1` 时**拒绝**回落，直接 503
  `model_unavailable`。`get_provider("stub")` 仅供测试/演示显式使用。
- `warmup()` 供服务启动时预热（可选集成点），返回 `(loaded, reason)` 而不抛异常。

**契约限制（不谎报）**：`StructureCandidate.provider` 的冻结枚举只有 `molscribe|indigo|rdkit`，**无法表达 "stub"**。
stub 候选因此写 `provider="rdkit"`（确实是 RDKit 生成的分子），真实性完全由强制 warning 承载；
前端把该 warning 渲染成 `role="alert"` 的红色横幅。若 Lead 认为不够，需要契约层（D 级决策）新增枚举值。

## 切片 2 · 两条入口

| 入口 | 请求 | 处理 |
|---|---|---|
| 粘贴截图 | `multipart/form-data` 的 `image` | 直接 `recognize_image(bytes)`；`source_crop_id = null`，warning `source_crop_id: null (pasted image, not a stored crop)` |
| 原文框选 | JSON `{paper:{project_id,paper_id}, crop_id, bbox_in_crop}` | `paper_state()` → 各 reaction 的 `source_crops[]` 找 `crop_id` → `content_path(..., "crops", sha256)` 读**真实裁图字节** → 校验磁盘字节 sha256 与记录一致 → `recognize_crop(bytes, bbox)` |

- bbox：归一化值先 clamp 到 `[0,1]`，再乘**解码后的实际像素尺寸**，`floor(v+0.5)` 四舍五入，再 clamp 到像素边界；
  零面积 / 反序 / 长度非 4 / 非数字 / bool / NaN 全部 `invalid_bbox`（400），**绝不**静默放大成 1px。
- 错误码映射（唯一来源 `apps/ocsr/errors.py`）：
  `blank_image|corrupt_image|no_structure|invalid_bbox|unknown_provider → 400 invalid_payload`；
  `model_unavailable|decode_error → 503 provider_unavailable`。全部走 W1-A 的五字段错误信封。

## 切片 3 · 一致性硬要求（设计说明）

要求是「**同一像素区域**，粘贴与框选 → 同一 `input_sha256`」。若直接哈希上传的原始字节，这条永远不可能成立：
浏览器导出的 PNG 与裁图重新编码的 PNG 字节不同。因此本实现把 `input_sha256` 定义为

> **裁剪后像素的规范 PNG 字节的 sha256**（`RGBA`、`optimize=False`、`compress_level=6`、无元数据）

两个入口都先得到像素、再走同一个 `canonical_png()`：

- 粘贴：`decode_image(upload) → canonical_png()`
- 框选：`decode_image(crop) → crop_pixels(bbox) → canonical_png()`

像素相同 ⇒ 规范字节相同 ⇒ 摘要相同，与编码器、色彩模式（RGB/RGBA）、压缩级别、EXIF 全部无关（有单测）。
**裁出的字节就是参与哈希的字节**，模型输入也是同一份规范字节。

证据：

- `test_service.py::test_paste_and_crop_of_the_same_pixels_share_the_digest`（service 级，RGBA 重编码的"截图" vs 框选）
- `test_routes.py::test_same_pixels_through_both_entries_share_the_digest`（**HTTP 级**，multipart vs JSON，断言 `input_sha256` 与 `molblock_v3000` 都相等）

## 切片 4 · 输出处理

预测 Molfile → `Chem.MolFromMolBlock(strictParsing=True)` → `MolToV3KMolBlock`（坐标不动、不做 `Compute2DCoords`）→
`Mol{canonical_smiles, molblock_v3000, coordinate_origin:"ocsr", source_crop_id, depiction{basis:"native",...}}`。
无原子 → `no_structure`；无 conformer → `decode_error`（宁可报错也不伪造坐标）。
候选 JSON 通过 `contracts/v2/schemas/api.structure-candidate.schema.json` 校验（测试里用 `jsonschema` 实跑）。

## 切片 5 · 候选不落库

`register_ocsr_routes` 的实现里没有任何 `append_transaction/append_guarded/atomic_write_*` 调用。
测试 `test_recognizing_never_writes_to_the_workspace` 在一个**真实 workspace**（journal + 真实裁图字节）上：
识别前后 journal 文件字节完全相等、`state.seq` 不变、每个 reaction 的 `version` 不变。
结构修订只能由人工在 Ketcher 保存后经 `POST X/review` 产生。

## 切片 6 · V1 调用层

`skills/chemdata/scripts/ocsr.py` 增加 `--provider molscribe`（`LocalMolScribeProvider`）：

- `detect()` / `detect_batch()` / `--dry-run` 输出形状**与原来一致**；`uniparser` 路径逐字节行为未变
  （`missingEnv`、`provider_not_configured` hint 文案、`crop-region` 全部保留）。
- 本地 provider 的 `configured` = 「包 + checkpoint 可用」，缺失时 `missingEnv = ["CHEMEX_OCSR_CHECKPOINT"]`。
- 调用 `apps/ocsr` 时 **`strict=True`**：checkpoint 缺失 → `provider_not_configured`（V1 错误码），
  **绝不会**把 stub 结果当识别结果返回（V1「不编造结构」纪律）。
- `src/tools.js` 的 `provider` 是自由字符串并原样传 `--provider`，**Host Tool 无需改动**即可用 molscribe。

实测（本机）：

```
DRY configured= False missingEnv= ['CHEMEX_OCSR_CHECKPOINT'] endpoint= <local molscribe inference; $CHEMEX_OCSR_CHECKPOINT>
REAL -> ChemDataError | provider_not_configured | local OCSR provider 'molscribe' is not available: molscribe package is not installed (...)
V1 uniparser dry-run missingEnv= ['CHEMDATA_OCSR_ENDPOINT', 'CHEMDATA_OCSR_KEY']     # 原行为不变
```

## 切片 7 · 前端

`OcsrCandidatePanel` 是纯展示组件：

- props：`candidate`、`imageSrc`、`candidateSvg?`、`failure?`、`pending?`、`loadCandidate(molblockV3000)`、`onBackToEditor?`、`onRetry?`。
- **不发 HTTP**：识别由宿主（`LocalAdapter.recognize`，W1-B 已实现两种入参）负责；面板只用注入的 `loadCandidate` 把结构交给编辑器。
  测试用 `vi.spyOn(globalThis,'fetch')` 断言**零 fetch**。
- stub 候选 → `role="alert"` 横幅「STUB RESULT — no real model was run」，同时完整列出所有 warnings。
- `provider` / `confidence`（null 显示 `not reported`）/ `coordinate_origin` / `input_sha256` 全部展示。
- 空白图/损坏图 → 结构化错误块（`code` + `message` + 「The reaction is unchanged」+ Back to editor / Try again）。
- 候选与原图**并排**（`grid-template-columns: 1fr 1fr`）；无注入 SVG 时退回显示 V3000 块（不假装有 depiction）。

## 门禁真实输出（本机实跑）

```
$PY='C:\Users\彭扬超\.dsh\dsh-runtimes\dsh-primary-runtime\dependencies\python\python.exe'

& $PY -m pytest apps/ocsr/tests -q -m "not model"
  -> 44 passed, 4 deselected        EXIT=0

& $PY -m pytest apps/ocsr/tests -q -m model -rs
  -> 1 passed, 3 skipped            EXIT=0

& $PY -m pytest tests/chemistry/test_ocsr.py -q
  -> 3 passed                       EXIT=0

& $PY -m pytest tests/chemistry tests/skill tests/regression -q
  -> 143 passed                     EXIT=0     # V1 基线未退化

& $NODE node_modules\vitest\vitest.mjs run tests/w2_ocsr   (cwd=apps/web)
  -> 1 file / 9 tests passed        EXIT=0
```

> 前端 `tsc --noEmit` 当前整体 FAIL（`tests/w2_editor/**`、`tests/w2_editor_e2e/**` 缺 `@types/node` 等），
> 这些文件属 W2-B 并行工作，**与 `src/ocsr/**`、`tests/w2_ocsr/**` 无关**：`tsc` 输出中 `ocsr` 相关错误数为 **0**。
> 本波未跑 `benchmark/run.py`（遵守 00-decisions D7.1）。

## `model` 标记的 skip 原因（原文）

```
SKIPPED [3] apps\ocsr\tests\test_model.py:44: molscribe checkpoint unavailable:
molscribe package is not installed (pip install molscribe; MolScribe 1.1.1 declares torch<2.0
and this environment ships torch 2.15.0+cpu, so its inference environment must be deployed separately)
```

（4 个 model 用例中 1 个是常量断言 `CHECKPOINT_ENV`，无外部依赖，恒通过。）

## checkpoint 固定方案

**包**：PyPI `molscribe==1.1.1`（本机 `pip index versions molscribe` 实测唯一可用版本）。

**不可直接安装的证据**（`pip install --dry-run molscribe`，EXIT=1）：

```
ERROR: Could not find a version that satisfies the requirement torch<2.0,>=1.11.0 (from molscribe)
       (from versions: 2.2.0, ..., 2.15.0)
```

即 MolScribe 1.1.1 硬性要求 `torch<2.0`，而冻结运行时是 `torch 2.15.0+cpu`。
**结论：不得装进共享 ChemData 运行时**（会降级 torch，破坏其他门禁）；必须按任务书原文
「checkpoint 与环境锁进**独立推理部署**」处理。部署方式：独立 venv（`torch<2.0`）+ 该 venv 起独立
OCSR 服务，或由 Lead 决策引入 HTTP 代理层；本地服务侧已把 provider 抽象成 `OcsrProvider`，替换成本低。

**checkpoint**（来源与期望摘要已核实，本波**未下载** 1.08 GB 权重）：

| 项 | 值 |
|---|---|
| URL | `https://huggingface.co/yujieq/MolScribe/resolve/main/swin_base_char_aux_1m.pth` |
| 期望 sha256 | `6f0df56fa32b5ffc21f8c7f311ef333da522f590bf5622e966c6bcb1f2d9ea1d` |
| 大小 | `1134940406` bytes |
| 依据 | HuggingFace 仓库 `yujieq/MolScribe` 的 Git LFS 指针（`oid sha256:...`，commit `66f8994`） |
| 配置 | `CHEMEX_OCSR_CHECKPOINT=<本地文件路径>`；`warmup()` 启动预热 |
| 摘要校验 | **待部署时固定**：本波未下载权重，未在本地实测该 sha256；部署脚本必须在加载前校验文件 sha256 等于上值 |

## 集成请求（Lead 需要动的文件，均不在我的作用域）

1. **`apps/local/chemex_local/api/routes.py`（必需，1 行 + import）**：把 OCSR 路由挂上。

   ```python
   # 放在 install_error_handlers(app) 之后、if workspace is None: return 之前，
   # 这样「没有配置 workspace」时 multipart 入口仍然可用（只有框选入口回 503）。
   from ..ocsr import register_ocsr_routes

   register_ocsr_routes(app, workspace)
   ```

   若放在 `register_review_routes(app, workspace)` 之后也可以（路由路径不冲突），
   但 `workspace is None` 时该行不会执行，multipart 入口会 404 —— 不推荐。

2. **`apps/local/chemex_local/app.py`（必需）**：`LOCAL_CAPABILITIES["ocsr"] = True`（W0-B 注释写着「直到 W2-D 落地」）。
3. **`apps/local/pyproject.toml`（必需）**：`apps/ocsr` 运行时需要 `Pillow>=10`（本机 12.3.0）与
   `rdkit>=2023.9`（本机 2026.03.3）。当前 `dependencies` 两者都没有；干净 `pip install -e apps/local` 后
   OCSR 会 `provider_unavailable`。
4. **（可选）`apps/local/chemex_local/app.py::create_app`**：启动时调 `apps.ocsr.warmup()`，把 checkpoint
   加载成本挪出首次点击；返回值写进 `app.state.features["ocsr"]`。
5. **（可选，非阻塞）`src/tools.js`**：`chemdata_ocsr` 的 description 仍写「Requires a configured provider endpoint」，
   现在还有 `--provider molscribe` 这条离线路径；`provider` 参数本身是自由字符串，无需改 schema。

## 未达标项与遗留风险（不谎报）

1. **真实模型路径未真机验证**：无 checkpoint，`MolScribeProvider` 只经过「fake model」单测
   （单例缓存、并发=1、decode 异常→结构化错误）。真实 `predict_image_file` 的返回键、置信度范围、
   CPU 单图耗时**未实测**。`-m model` 门禁为 skip，不是通过。
2. **stub 的 provider 字段只能写 `rdkit`**：契约枚举无 `stub`，真实性靠 warning 字符串；
   若前端/导出链路有人忽略 warnings，存在误用风险。建议 Lead 评估契约变更。
3. **`input_sha256` 是规范 PNG 的摘要**：同一进程/同一 Pillow+zlib 版本内确定；跨版本若编码器行为变化，
   同一像素可能得到不同摘要（未验证）。像素一致性本身是精确的。
4. **无上传体积上限**：multipart 入口不限字节数（FastAPI 默认缓冲到内存），大图有 DoS 风险，建议在
   W3 公网层/反向代理加限制；本波未加，避免与 W1-A 的 API 层风格冲突。
5. **未校验 `source_crops[].width_px/height_px` 与解码像素是否一致**：bbox 一律按**解码后的真实像素**换算，
   元数据不一致不会导致错裁，但也不会报警。
6. **前端未接入 AuditDeck 按键流**：面板是纯组件，宿主接线（`E` 键/粘贴事件 → `adapter.recognize` →
   `<OcsrCandidatePanel>` → `editorSlot` 的 Ketcher `setMolecule`）属 W2-B/Lead 集成；本波只保证组件契约与
   零 HTTP/零落库语义。
7. **未跑 benchmark**（D7.1 纪律），因此未产生 `benchmark/runs/*` 污染。
