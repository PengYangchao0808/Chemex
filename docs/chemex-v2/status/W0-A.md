# W0-A · V2 契约落盘 —— 状态报告

**任务**：`task-1`。**执行**：原派 Contract-Agent，写完全部产物后中途崩溃（未运行门禁），
由 Lead 接手补齐测试门禁并复核。**结论：门禁全绿，已验收。**

## 1. 产物清单

| 文件 | 大小 | 作用 |
|---|---|---|
| `contracts/v2/model.ts` | 14.0 kB | 第 3 节 3.2 全部领域类型（纯类型 + 常量，Node 24 类型剥离可直接 import） |
| `contracts/v2/api.ts` | 5.7 kB | `Page/PageQuery/PaperQuery/ReactionQuery/DataAdapter/Session` + `ErrorCode` |
| `contracts/v2/runtime.mjs` | 77.0 kB | 61 个导出：校验器 + `encodeReactionId`/`decodeReactionId`/`canonicalJson`/`sha256Hex`/`journalLineHash` |
| `contracts/v2/jcs.py` | 6.9 kB | Python 侧 RFC 8785 实现（零依赖），语义与 `runtime.mjs` 一致 |
| `contracts/v2/schemas/*.schema.json` | 14 个 | Draft 2020-12，全部 `additionalProperties:false` |
| `contracts/v2/schema-manifest.json` | 2.1 kB | 14 个 schema 的 sha256 |
| `contracts/v2/fixtures/` | 11 个 | 跨语言黄金样例 |
| `tests/v2/contracts/wire.test.mjs` | — | Node 门禁（Lead 补写） |
| `tests/v2/contracts/test_contracts.py` | — | Python 门禁（Lead 补写） |

### 黄金样例

| 文件 | 内容 |
|---|---|
| `p05.baseline.review-package.json` | 原 V1 包**逐字节副本**（15 687 B），用于迁移比对 |
| `p05.paper.json` | V2 `Paper`，`templates: []`（真实情况：无结构模板） |
| `p05.reactions.json` | 六条 `Reaction`（`exp_10`…`exp_15`） |
| `synthetic-main-si.paper.json` / `.reactions.json` | 合成正文+SI 论文，含 page 锚点与 `SourceCrop` |
| `stereo.reactions.json` | 带 R/S 与 E/Z 的 V3000 molblock |
| `quantified-yields.reactions.json` | `<10%` / `42% (dr 3:1)` / `n.r.` |
| `patch-conflict.json` | 版本冲突 Patch |
| `journal-chain.json` + `.expected.json` | 3 行日志链 + 冻结期望摘要 |
| `_molblocks.rdkit.json` | RDKit 生成 molblock 的中间产物 |

## 2. 门禁（真实输出）

```
> node --test tests/v2/contracts/wire.test.mjs
ℹ tests 28   ℹ pass 28   ℹ fail 0   ℹ duration_ms 86.35

> python -m pytest tests/v2/contracts -q
22 passed in 0.17s
```

```
> git diff --exit-code 245e3c5 -- contracts/*.schema.json skills/chemdata/schemas/review-package.schema.json
（无输出，退出码 0）
```

## 3. 跨语言哈希一致性

`journal-chain.expected.json` 冻结、**Node 与 Python 各自独立复算**并断言同一组值：

| 行 | `line_sha256` |
|---|---|
| 1 | `67d5f8b44bb1a9a7f618091f380098fc6e80a8ebd1e9af3998b9d998eb6d08b6` |
| 2 | `162c2f8e9404353af5b19b838d12ebbef45377b7224a8f003ccd27d378afcc7a` |
| 3 | `6ed523dcb102503cbffae8a633203b8984648ce6276866724af4189a4bdd0c4f` |

两边都覆盖 ECMAScript 数字格式的三个易错点，且取值相同：

| 输入 | 两边一致的 canonical 输出 |
|---|---|
| `42.0` | `{"n":42}` |
| `0.1 + 0.2` | `{"n":0.30000000000000004}` |
| `1e21` | `{"n":1e+21}` |
| `NaN` / `Infinity` / `undefined` | 两边都抛错，不静默变 `null` |

## 4. 拒绝用例覆盖表

| 用例 | Node 断言 | Python 断言 |
|---|---|---|
| bbox 反序 | `validateBBox` 抛错 | schema 拒绝（arity/类型） |
| bbox 零面积 | 抛错 | — |
| bbox 越界 [0,1] | 抛错 | schema 拒绝 |
| bbox 长度非 4 | 抛错 | schema 拒绝 |
| status 拼错 | 抛错 | schema 拒绝 |
| `reported` 但 `value:null` | 抛错 | — |
| `reported` 但 `evidence_ids:[]` | 抛错 | — |
| `next_version != base+1` | 抛错 | JSON Schema 无法表达，由 runtime 负责 |
| 事件缺 `actor` | 抛错 | schema 拒绝 |
| 命令缺 `claim_id` / `expected_version:0` / `1.5` / `client_op_id:''` | 抛错 | — |
| Operation 混入异类字段 | 抛错 | — |
| `edit` 空 changes | 抛错 | — |
| `reject` 缺 note | 抛错 | — |
| `flag` 缺 tag | 抛错 | — |
| 未知 operation kind | 抛错 | — |
| patch 基线不接续快照 | `validatePatchSequence` 抛错 | — |
| patch 缺 `paper_snapshot_sha256` | — | schema 拒绝 |
| 日志链断链 | `validateJournalChain` 抛错 | 链摘要不匹配 |
| 非规范 reaction_id | 抛错（含手写未转义 `-`） | — |
| 多余字段 | — | schema 拒绝 |

## 5. 复核中修掉的问题（Lead）

1. 手写 `reaction_id` 用了未转义的 `-`，被 runtime 正确拒绝 —— 是**测试写错**，改为用 `encodeReactionId` 生成，并把「手写非规范 id 必须被拒」补成一条正式断言。
2. `reaction_id` 组件含 `/` 被拒 —— 实现是对的（id 兼作路径段），测试用例改为合法组件。
3. Python 侧原以为 `journal-chain.json` 是键值对象，实为 JSON 数组；已按数组解析并兼容两种形态。
4. Python 侧不能断言 `next_version` 算术 —— JSON Schema 表达不了，改为断言 schema 能表达的 `actor` 缺失，并在测试注释里写明算术规则的归属。

## 6. 集成修正（Lead，提交 51f53d7）

**基线副本的字节稳定性**：`.gitattributes` 原本规定 `*.json text eol=lf`，而 `p05.baseline.review-package.json`
在工作区里是 CRLF（与 `benchmark/fixtures/.../paper-p05.review-package.json` 逐字节相同，sha256 `310f4436…`）。
若不做处理，新克隆会把 CRLF 归一成 LF，`legacy.baseline_sha256` 立刻对不上。已加规则：

```
contracts/v2/fixtures/*.baseline.review-package.json binary
benchmark/fixtures/**/*.review-package.json binary
```

并补了一条测试 `p05: the archived baseline digest matches its own bytes` —— 它**重新计算**归档文件摘要再与
`legacy.baseline_sha256` 比对，而不是信任字面量，所以换机器/换克隆也成立。
JS 门禁因此从 28 增至 **29**。

## 7. 遗留风险

- `runtime.mjs` 77 kB 是**逐字段展开、无 `$ref` 依赖**的写法；功能正确但与 `schemas/` 有重复定义，将来改字段需同步两处。已在 `contracts/v2/README.md` 之外由 Lead 记录，W1-A 起一律以 `runtime.mjs` 为唯一运行时权威。
- `canonicalJson` 对 `-0.0` 输出 `0`，与 JCS 一致；但 Python `json` 无法区分 `-0.0`，只影响哈希无关的展示。
