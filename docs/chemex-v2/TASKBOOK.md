# ChemEx v0.2.0 — 实施任务书（冻结）

> 本文件是 v0.2.0 的规范性任务书。与 `00-decisions.md` 冲突时以 `00-decisions.md` 为准。
> 子 Agent 只读本文件 + 自己的任务段，不需要其它上下文。

## 目录

- [第 3 节 · 冻结态核心契约](#第-3-节--冻结态核心契约)
  - [3.1 三层目录、版本和迁移](#31-三层目录版本和迁移)
  - [3.2 文件与线协议类型](#32-文件与线协议类型)
  - [3.3 本地 REST、WebSocket 与公网协议](#33-本地-restwebsocket-与公网协议)
- [第 4 节 · 多 Agent 排期与子 Agent 任务书](#第-4-节--多-agent-排期与子-agent-任务书)
- [附录 A · 开源参考库选型](#附录-a--开源参考库选型)

---

# 第 3 节 · 冻结态核心契约

## 3.1 三层目录、版本和迁移

```text
chemex_workspace/
  projects/<project_id>/
    project.json
    papers/<paper_id>/
      paper.json
      reactions.json
      review_log.jsonl
      source/<sha256>.pdf
      crops/<sha256>.png
      baseline/<sha256>.review-package.json
      inbox/<import_id>.json
```

`reactions.json` 是第三层反应索引与审核快照，每条记录由 `reaction_id` 定位。`source/`、`crops/` 等承载同一篇论文的附件与存储数据。前端 L4 直接使用 L3 的 reaction ID。

**本地写入纪律。** `project.json` 是项目元数据。首次建文献、机器导入、人工审核和补丁应用都先提交到该文献的 `review_log.jsonl`。本地 FastAPI 单进程持有工作区 writer lock，各篇论文串行写入。每笔事务为一条 JSONL，追加后 `flush/fsync`，再更新内存读模型、原子替换 `paper.json`/`reactions.json` 并广播。重启时重放日志，撕裂的末行按长度和哈希识别并恢复。提取 Agent 写临时文件后原子重命名进 `inbox/`，同一 `import_id` 重放幂等。Windows 文件替换失败时保留已提交日志，由投影重建。WS 只广播已提交的变动。

**V1 → V2。** 用 V1 schema 验证原始包，按文件字节计算 SHA-256 后归档。一个 experiment 对应一条 reaction，多个 outcome 仍归属该 reaction。V1 已有关联的结构才能作为结构字段导入，工作簿证据中的 SMILES 字符串继续可见，等待显式审核提取。`p05` 六条记录保留 `exp_10` 至 `exp_15` 关联、原始 `runId`、`entryLabel`、限定产率及 seed-row 锚点，迁移后的 `source_crops` 为空。重复抽取更新进入 proposal，由审核员采纳。原有人工历史通过版本链与 actor 迁移，审计日志缺失或无法对应的记录进入待审核队列。

**V2 → V1。** 兼容桥以 `runId` 为单位生成符合原 schema 的 `ReviewPackage` 和可表达的 `ReviewEvent`，调用 `createExporter`。逐 outcome 映射审核状态，保证旧 ML 导出的 `verified` 语义正确。Molblock、选择性细节、额外证据与 V2 事件进入哈希清单列出的 sidecar。仅核实事实进入已审导出。

## 3.2 文件与线协议类型

以下定义落到 `contracts/v2/model.ts` 和 `contracts/v2/api.ts`。同目录提交对应 JSON Schema Draft 2020-12、迁移黄金样例与跨运行时正反例。类型字段均必填，显式可空项使用 `null`。Schema 禁止额外字段，ID 和引用约束同时在运行时校验。

```ts
export type Id = string;
export type Sha256 = string;
export type ISOTime = string;
export type BBox = [number, number, number, number];
export type Ref = { project_id: Id; paper_id: Id };
export type ReactionRef = Ref & { reaction_id: Id };

export type Status = "pending" | "verified" | "flagged" | "rejected";
export type Qty = {
  raw: string;
  operator: "=" | "<" | ">" | "<=" | ">=" | "~" | "range" | "not_reported" | null;
  value: number | null;
  range: { min: number; max: number } | null;
  unit: string | null;
};
export type Field<T> = {
  state: "reported" | "not_reported" | "unresolved";
  value: T | null;
  evidence_ids: Id[];
  origin: "experiment" | "template" | "human" | "unknown";
};
export type Counts = {
  papers: number;
  reactions: number;
  pending: number;
  verified: number;
  flagged: number;
  rejected: number;
};
export type Project = {
  schema_version: "2.0.0";
  project_id: Id;
  title: string;
  description: string;
  created_at: ISOTime;
};
export type Source = {
  source_id: Id;
  kind: "main" | "si" | "workbook" | "figure" | "other";
  label: string;
  sha256: Sha256 | null;
  media_id: Id | null;
  page_count: number | null;
};
export type Evidence = {
  evidence_id: Id;
  source_id: Id | null;
  anchor:
    | { kind: "page"; page: number; bbox: BBox | null }
    | { kind: "seed_row"; sheet: string; row: number; cell: string | null }
    | { kind: "unresolved"; source_label: string };
  quote: string | null;
  entry_label: string | null;
};
export type SourceCrop = {
  crop_id: Id;
  evidence_id: Id;
  source_id: Id;
  page: number;
  bbox: BBox;
  media_id: Id;
  sha256: Sha256;
  width_px: number;
  height_px: number;
};
export type Mol = {
  canonical_smiles: string | null;
  molblock_v3000: string | null;
  coordinate_origin: "none" | "document" | "chemdraw" | "ocsr" | "editor" | "generated";
  source_crop_id: Id | null;
  depiction: {
    basis: "native" | "template" | "generated";
    template_id: Id | null;
    template_revision: number | null;
    aligned_molblock_v3000: string | null;
    rotate_quarters: 0 | 1 | 2 | 3;
    flip_x: boolean;
    flip_y: boolean;
  };
};
export type Participant = {
  participant_id: Id;
  role: "substrate" | "reagent" | "catalyst" | "additive" | "product" | "byproduct" | "other";
  label: string | null;
  structure: Field<Mol>;
  equivalents: Field<Qty>;
};
export type Conditions = {
  temperature: Field<Qty>;
  time: Field<Qty>;
  concentration: Field<Qty>;
  atmosphere: Field<string>;
  scale: Field<Qty>;
  solvents: Field<{ name: string; ratio: string | null; volume: Qty | null }[]>;
  equivalents: Field<{ participant_id: Id | null; label: string; amount: Qty | null }[]>;
  catalysts: Field<string[]>;
  additives: Field<string[]>;
  other: Field<{ name: string; reported_text: string }[]>;
};
export type Outcome = {
  outcome_id: Id;
  product_id: Id | null;
  role: "desired" | "competing" | "side" | "unassigned";
  yield: Field<{ measure: Qty; basis: "isolated" | "nmr" | "crude" | "lcms" |
    "unknown" | "not_reported"; scope: "single_step" | "sequence" | "global" | "not_reported" }>;
  selectivity: Field<{ kind: "dr" | "ee" | "rr" | "er" | "other"; raw: string;
    ratio_parts: number[] | null; percent: number | null; assignment: string | null }[]>;
};
export type AutoFlag = {
  flag_id: Id;
  code: string;
  severity: "info" | "warning" | "error";
  message: string;
  field_path: string | null;
  evidence_ids: Id[];
  rule_version: string;
};
export type Check = {
  result: "unchecked" | "matched" | "not_reported" | "needs_fix";
  evidence_ids: Id[];
  reason: string | null;
};
export type Checks = {
  structures: Check; conditions: Check; outcomes: Check; provenance: Check;
};
export type Template = {
  template_id: Id;
  revision: number;
  scope_label: string;
  role: Participant["role"];
  source_reaction_id: Id;
  source_participant_id: Id;
  source_crop_id: Id;
  molblock_v3000: string;
  created_by: Id;
  created_at: ISOTime;
};
export type Paper = Ref & {
  schema_version: "2.0.0";
  title: string;
  doi: string | null;
  journal: string | null;
  year: number | null;
  corresponding_authors: string[];
  sources: Source[];
  templates: Template[];
};
export type Reaction = ReactionRef & {
  schema_version: "2.0.0";
  version: number;
  entry_label: string;
  scheme_label: string | null;
  template_ref: Id | null;
  legacy: {
    paper_id: Id; run_id: Id; experiment_id: Id; package_revision: number;
    baseline_sha256: Sha256;
  } | null;
  description: Field<string>;
  reactants: Participant[];
  reagents: Participant[];
  products: Participant[];
  conditions: Conditions;
  outcomes: Outcome[];
  evidence: Evidence[];
  source_crops: SourceCrop[];
  auto_flags: AutoFlag[];
  checks: Checks;
  status: Status;
  last_decision: {
    event_id: Id;
    actor_id: Id;
    at: ISOTime;
    tag: "structure" | "conditions" | "outcome" | "evidence" | "out_of_scope" | "other" | null;
    note: string | null;
  } | null;
  updated_at: ISOTime;
};
export type Proposal = {
  proposal_id: Id;
  baseline_sha256: Sha256;
  candidate: Reaction;
};
export type ReactionFile = Ref & {
  schema_version: "2.0.0";
  seq: number;
  reactions: Reaction[];
  proposals: Proposal[];
};
```

坐标框统一为 `[x0,y0,x1,y1]`、左上原点、已应用 PDF 页旋转、数值在 `[0,1]`，四角严格有面积。`page` 从 1 起。`media_id` 由 API 解析为文件，`sha256` 校验内容。已有合法 2D Molblock 原样保存，规范 SMILES 供搜索，姿态编辑保存衍生位姿。`reported` 有值且有证据，`not_reported` 有明确核对来源，旧数据无法定位时为 `unresolved`。原始 `raw`、范围、比较符号及分离/测定基准须保留。`project_id` 和 `paper_id` 为可移植路径段，旧 ID 原值放在 `legacy`，涉及路径的旧 ID 在迁移时确定性编码并检查碰撞。

```ts
export type Actor = { actor_id: Id; display_name: string };
export type Edit =
  | { kind: "description"; value: Field<string> }
  | { kind: "conditions"; value: Conditions }
  | { kind: "outcomes"; value: Outcome[] }
  | { kind: "participants"; reactants: Participant[]; reagents: Participant[]; products: Participant[] }
  | { kind: "structure"; participant_id: Id; value: Field<Mol> }
  | { kind: "pose"; participant_id: Id; value: Mol["depiction"] }
  | { kind: "checks"; value: Checks };

export type DecisionTag = NonNullable<NonNullable<Reaction["last_decision"]>["tag"]>;
export type Operation =
  | { kind: "edit"; changes: [Edit, ...Edit[]]; note: string | null }
  | { kind: "verify"; checks: Checks }
  | { kind: "flag"; tag: DecisionTag; note: string | null }
  | { kind: "reject"; tag: DecisionTag; note: string }
  | { kind: "undo"; target_event_id: Id }
  | { kind: "adopt_proposal"; proposal_id: Id }
  | { kind: "set_template"; participant_id: Id; crop_id: Id; scope_label: string };

export type Claim = Ref & {
  claim_id: Id; actor_id: Id; expires_at: ISOTime;
};
export type ReviewCommand = ReactionRef & {
  client_op_id: Id;
  claim_id: Id;
  expected_version: number;
  operation: Operation;
};
export type ReviewEvent = ReactionRef & {
  event_id: Id;
  client_op_id: Id;
  actor: Actor;
  created_at: ISOTime;
  base_version: number;
  next_version: number;
  baseline_sha256: Sha256 | null;
  operation: Operation;
  before: Reaction;
  after: Reaction;
  template_added: Template | null;
};
export type BaselineImport = {
  import_id: Id;
  package_sha256: Sha256;
  paper: Paper;
  candidates: Reaction[];
};
export type Patch = Ref & {
  schema_version: "2.0.0";
  patch_id: Id;
  publication_id: Id;
  paper_snapshot_sha256: Sha256;
  exported_at: ISOTime;
  events: ReviewEvent[];
};
export type PatchResult = {
  patch_id: Id;
  committed_event_ids: Id[];
  duplicate_event_ids: Id[];
  seq: number;
};
export type JournalPayload =
  | { kind: "ingest"; payload: BaselineImport }
  | { kind: "review"; payload: ReviewEvent }
  | { kind: "apply_patch"; patch_id: Id; events: ReviewEvent[] };

export type JournalLine = Ref & {
  schema_version: "2.0.0";
  seq: number;
  previous_sha256: Sha256 | null;
  line_sha256: Sha256;
  created_at: ISOTime;
  body: JournalPayload;
};
export type LiveEvent = Ref & {
  seq: number;
  kind: "ingested" | "review_committed" | "patch_applied" | "resync";
  reaction_ids: Id[];
  event_ids: Id[];
};
export type RenderRequest = Ref & {
  structure: Mol;
  alignment: { template_id: Id; template_revision: number } | null;
  width: number;
  height: number;
};
export type RenderResult = {
  svg: string;
  depiction: Mol["depiction"];
  alignment: "native" | "aligned" | "generated" | "no_match" | "ambiguous" | "timed_out";
  matched_atoms: [number, number][];
};
export type StructureCandidate = {
  structure: Mol;
  provider: "molscribe" | "indigo" | "rdkit";
  input_sha256: Sha256;
  confidence: number | null;
  warnings: string[];
};
export type OcsrInput =
  | { kind: "image"; file: Blob }
  | { kind: "crop"; paper: Ref; crop_id: Id; bbox_in_crop: BBox };
export type ClipboardFormat = "cdx" | "cdxml" | "molfile" | "smiles";
export type ClipboardPayload = {
  format: ClipboardFormat; content: Blob;
};
export type Page<T> = { items: T[]; next_cursor: string | null };
export type PageQuery = { cursor: string | null; limit: number };
export type PaperQuery = PageQuery & {
  query: string; year: number | null; journal: string | null;
  corresponding_author: string | null; status: Status | null;
};
export type ReactionQuery = PageQuery & {
  status: Status | null; abnormal_only: boolean; scope_label: string | null;
};
export type Session = {
  actor: Actor;
  mode: "local" | "cloud";
  capabilities: {
    workspace_write: boolean; review: boolean; native_clipboard: boolean;
    ocsr: boolean; export_patch: boolean; publish: boolean;
  };
};
export type ExportFormat = "review-package" | "experiments" | "ml-dataset" |
  "rph" | "xlsx" | "verified-sdf";

export interface DataAdapter {
  session(): Promise<Session>;
  listProjects(query: PageQuery): Promise<Page<Project & { counts: Counts }>>;
  createProject(input: { project_id: Id; title: string; description: string }): Promise<Project>;
  listPapers(projectId: Id, query: PaperQuery): Promise<Page<Paper & { counts: Counts }>>;
  getPaper(ref: Ref): Promise<Paper>;
  listReactions(ref: Ref, query: ReactionQuery): Promise<Page<Reaction>>;
  getReaction(ref: ReactionRef): Promise<{ reaction: Reaction; proposals: Proposal[]; seq: number }>;
  importPackage(projectId: Id, file: Blob): Promise<{ import_id: Id; paper_id: Id; seq: number }>;
  readMedia(ref: Ref, mediaId: Id): Promise<Blob>;
  readPage(ref: Ref, sourceId: Id, page: number): Promise<Blob>;
  acquireClaim(ref: Ref): Promise<Claim>;
  renewClaim(claim: Claim): Promise<Claim>;
  releaseClaim(claim: Claim): Promise<void>;
  submit(command: ReviewCommand): Promise<{ event: ReviewEvent; seq: number }>;
  subscribe(ref: Ref, afterSeq: number, onEvent: (event: LiveEvent) => void): () => void;
  render(request: RenderRequest): Promise<RenderResult>;
  recognize(input: OcsrInput): Promise<StructureCandidate>;
  parseStructure(input: ClipboardPayload): Promise<StructureCandidate>;
  readNativeClipboard(): Promise<StructureCandidate>;
  writeNativeClipboard(structure: Mol): Promise<void>;
  exportDataset(projectId: Id, format: ExportFormat, verifiedOnly: boolean): Promise<Blob>;
  exportPatch(ref: Ref): Promise<Patch>;
  importPatch(patch: Patch): Promise<PatchResult>;
}
```

`[Edit, ...Edit[]]` 表示至少一次修改。冻结的操作是上述判别联合，HTTP 不开放任意 JSON Pointer 写入。`verify` 要求四项核对齐备，每项有证据或明确理由，对应结构、条件、结果与出处。结构、条件或结果的实质修改重置关联核对，原已通过记录回到待审。仅旋转/翻转更新版本和审计记录，审核状态原样保留。`set_template` 只能从同一文献下带坐标的结构与人工核对过的裁图建立引用，模板修订保留旧版本供重放。

## 3.3 本地 REST、WebSocket 与公网协议

以下路径均相对于 `/api/v2`。`P = /projects/{project_id}`，`R = P/papers/{paper_id}`，`X = R/reactions/{reaction_id}`。JSON 成功返回 `{ok:true,value}`。错误返回 `{ok:false,error:{code,message,current_version,claim_expires_at,conflict_event_ids}}`，无关字段填 `null`，`conflict_event_ids` 默认为 `[]`。媒体、下载和 `204` 按 HTTP 原生格式返回。

| 方法与路径 | 请求 → 返回 | 执行端 |
|---|---|---|
| `GET /session` | → `Session` | 本地、公网 |
| `GET /projects`、`POST /projects` | `PageQuery` → `Page<Project & {counts}>`。创建请求同 `createProject` → `Project` | 本地、公网读。本地创建，公网由发布包创建 |
| `GET P/papers`、`GET R` | `PaperQuery` → 分页文献与计数。单篇 → `Paper` | 本地、公网 |
| `GET R/reactions`、`GET X` | `ReactionQuery` → `Page<Reaction>`。单条 → `{reaction,proposals,seq}` | 本地、公网 |
| `POST P/imports` | `multipart/form-data` 的 `package` → `{import_id,paper_id,seq}` | 本地，走同一导入事务 |
| `GET R/media/{media_id}` | → 已关联的 PNG、PDF 或其他源文件字节 | 本地、公网，公网限已发布媒体 |
| `GET R/sources/{source_id}/pages/{page}` | → 上下文 PNG | 本地按需。公网由发布器预生成关联页 |
| `POST R/claim`、`PATCH R/claim/{claim_id}`、`DELETE R/claim/{claim_id}` | 创建/续租 → `Claim`。释放 → `204` | 本地、公网 |
| `POST X/review` | `ReviewCommand` → `{event,seq}` | 本地、公网 |
| `GET R/live?after_seq={n}` | WS → `LiveEvent` 流 | 本地、公网 |
| `POST /chem/render` | `RenderRequest` → `RenderResult` | 本地 Python。公网 Worker 转发至 Python 化学服务 |
| `POST /chem/ocsr` | multipart `image`，或 JSON `{paper,crop_id,bbox_in_crop}` → `StructureCandidate` | 本地、公网。裁图请求在可信服务端按源像素裁切 |
| `POST /chem/parse` | multipart `format` 与 `content` → `StructureCandidate` | 本地、公网 |
| `POST /clipboard/native/read`、`POST /clipboard/native/write` | 读取 → `StructureCandidate`。写入 `{structure:Mol}` → `204` | Windows 本地交互式进程 |
| `GET P/exports/{format}?verified_only=true` | → 带 SHA-256 manifest 的导出 ZIP | 本地 |
| `GET R/patch`、`POST R/patch/import` | 导出 → `Patch`。导入 `Patch` → `PatchResult` | 公网导出、本地导入 |
| `POST /publications/{publication_id}/assets/{sha256}`、`POST /publications/{publication_id}/commit` | 发布者上传媒体字节。提交 `{publication_id,project,papers:[{paper,reactions,seq,paper_snapshot_sha256,media_ids}]}` → `{publication_id,committed_at}` | 公网发布 CLI。资产与快照校齐后开放阅读 |

**并发协议。**

1. **Claim 粒度为一篇文献。** TTL 120 秒，前台每 30 秒续租。以服务器时钟裁决，主体由本地会话或 Access JWT 注入。有效 claim 被别人持有返回 `423`，UI 继续可浏览。关卡、切文献和退出时尝试释放，断线依赖 TTL。刷新时同一主体可恢复有效 claim。
2. **版本和幂等同事务。** 每条反应初始 `version=1`，成功命令递增一次。先查数据库或日志中同主体的 `client_op_id`。载荷相同返回原 ACK，载荷不同返回 `409`。首次命令在同一事务检查 claim 与 `expected_version`，随后落事件、更新投影并分配文献级 `seq`。版本冲突返回 `409` 和当前版本，前端保留草稿供显式比较。
3. **撤回是补偿事件。** `undo` 指向同一审核员自己的决策事件，仅当该决策仍是本反应最新事件且 claim 有效时恢复旧审核状态和核对项，再递增版本。`W/↑`、`J/K`、直接跳卡是浏览操作。切卡时发送中的决策等 ACK，迟到响应只能更新对应 ID。
4. **公网发布固定基线，补丁严格回放。** 发布后每篇论文用 `publication_id + project_id + paper_id` 路由到 SQLite DO。补丁按提交顺序包含事件和原发布快照摘要。导入端预演整份纸级补丁，逐事件验证版本、基线、归属、前后内容和依赖。完整重复导入返回已处理，部分已应用时按事件 ID 跳过已存在且内容相同的事件。任何冲突返回冲突事件清单，整份本次导入无新增提交。新版发布的论文快照须从合入上一轮补丁后的本地状态生成。
5. **热刷新用提交游标。** 收到事件先比较 `seq`，缺口或 `resync` 时重取文献快照；重连带最后一个已应用 `after_seq`。Vite 只负责开发代码 HMR。数据热刷新由 local watcher/DO 推送，保留当前卡、未提交草稿与缩放位置。

---

# 第 4 节 · 多 Agent 排期与子 Agent 任务书

按 **2 + 4 + 5 + 4 个工作日**排期。每个 Wave 结束统一验收，再进入下一 Wave。主控冻结路径和锁文件后分发同一提交。独立任务用独立 worktree，主控负责每波合并与集成门禁。各测试命令以 `00-decisions.md` D6 改写后的真实命令为准。

```mermaid
flowchart TD
  A["Wave 0 · 契约与脚手架"] --> B["Wave 1 · 本地服务、工作台、DSH 桥"]
  B --> C["Wave 2 · 绘图、对齐、剪贴板、OCSR"]
  C --> D["Wave 3 · 公网存储、前端、补丁回流"]
```

| Wave | 可并行任务 | 本波集成验收 |
|---|---|---|
| 0 | `W0-A`、`W0-B` | V1 基线、V2 契约、统一构建入口锁定 |
| 1 | `W1-A`、`W1-B`、`W1-C` | DSH 右侧打开，导入即刷新，滑卡、撤回、导出跑通 |
| 2 | `W2-A`、`W2-B`、`W2-C`、`W2-D` | 同文献视角、Ketcher、双向剪贴板、截图到结构写回 |
| 3 | `W3-A`、`W3-B`、`W3-C` | 静态构建上线，两人抢单与冲突可复现，补丁回流后可导出 |

同波通过第 3 节契约联调，用契约 fake/stub 启动。Wave 0 预置延迟加载入口和服务注册点，后续任务在自己的目录里填实现。只有主控在波次集成时接管需要同时装配多个任务的入口文件。

## Wave 0 · 契约与脚手架

### W0-A · Contract-Agent

- **前置依赖** — 已核对的 `main` 基线。
- **独占可写路径** — `contracts/v2/**`、`tests/v2/contracts/**`。
- **只读上下文与参考实现** — 三个 V1 schema、公开 `p05`、第 2 节 ORD/RDKit；第 3 节全部接口。
- **确定性实施步骤**
  1. 落盘 `model.ts`、`api.ts`、各端点请求/响应 schema 与 `schema-manifest.json`。冻结 ID、BBox、review、patch、错误码和当前 wave 的响应能力。
  2. 固化跨语言黄金样例，包括六条 `p05`、一篇合成正文/SI 论文、带 R/S 和 E/Z 的反应、限定产率、带版本冲突的补丁。
  3. 冻结 `reaction_id` 的输入元组和编解码、RFC 8785 规范化哈希、日志序列与错误结果。JS 与 Python 对同一黄金数据生成同一摘要。
- **自动化验收门禁** — `node --test tests/v2/contracts/wire.test.mjs` 和 `python -m pytest tests/v2/contracts -q`。通过标准为所有黄金样例一致，所有非法状态、坐标、actor/版本字段用例拒绝，旧三个 schema 字节与基线一致。

### W0-B · Build-Agent

- **前置依赖** — 已核对的 `main` 基线。
- **独占可写路径** — `apps/web/{package.json,vite.config.ts,tsconfig.json,index.html,playwright.config.ts}`、`apps/web/src/{main.tsx,mount.tsx}`、`apps/local/{pyproject.toml,dev.lock}`、`apps/local/chemex_local/{__init__.py,__main__.py,app.py}`、`apps/cloud/{package.json,wrangler.jsonc}`、`.github/workflows/chemex-ci.yml`。
- **只读上下文与参考实现** — 当前根 `package.json` 与 README 里的测试命令，Vite、FastAPI、Ketcher、Wrangler 文档。
- **确定性实施步骤**
  1. 固定 Node（本机 24，`engines>=22`）、Python 3.11+（本机 3.12）、React 18、TypeScript、Vite、Motion、Vitest 和 Playwright。化学推理在独立环境锁版本与模型文件。主仓根目录维持 DSH 入口。
  2. 定义 `pnpm run dev/build/test/test:e2e`，本地 CLI `serve/import/publish/apply-patch/export` 的入口和子命令注册方式。Vite 同源代理 HTTP 和 WS。
  3. CI 建立独立的 V1 回归、V2 契约、Web、服务、云端 job。Windows 路径及公开样例跑一遍，全语料用例按原有 skip 原因统计。
- **自动化验收门禁** — `pnpm -C apps/web install`、`pnpm -C apps/web run build`、`python -m pip install -e "apps/local[dev]"`、`python -m chemex_local --help`、V1 三条命令。通过标准为构建和原回归通过，Python CLI 显示约定子命令。

## Wave 1 · 本地核心闭环

### W1-A · Local-Service-Agent

- **前置依赖** — `W0-A`、`W0-B`。
- **独占可写路径** — `apps/local/chemex_local/{workspace,api,watch,document,review}/**`、`apps/local/tests/w1_core/**`。
- **只读上下文与参考实现** — 第 3 节全契约、V1 smoke、`document.py`、FastAPI WebSocket、Watchfiles、PDFium。
- **确定性实施步骤**
  1. 实现 `open_workspace`、`append_transaction`、`replay_paper`、`serialize_projection`，解析安全相对路径并按 type 校验。建立事件、操作 ID 和版本索引。
  2. 实现 `import_v1_package`、`subscribe_paper`、`apply_review_command`。导入使用已落盘基线与 proposals，所有 mutation 走同一 writer。
  3. 用 `awatch()` 对 inbox 的最终文件去抖。为项目列表和反应筛选提供稳定分页。用 PDFium 从文献页生成裁图及上下文，且从现有 `render.py` 注册基础 SVG 路由。
- **自动化验收门禁** — `python -m pytest apps/local/tests/w1_core -q`。通过标准为 `p05` 导入六条，二次投递零新增，裁图 bbox 四角正确，模拟写入崩溃可重放，竞争写恰好成功一次，WS 重连游标可恢复。

### W1-B · Audit-Deck-Agent

- **前置依赖** — `W0-A`、`W0-B`。
- **独占可写路径** — `apps/web/src/{shell,catalog,deck,evidence,adapters/local}/**`、`apps/web/tests/{w1_ui,w1_e2e}/**`。
- **只读上下文与参考实现** — `client/client.js`、`tests/ui/`、ORD、Argilla、Motion、第 3 节 `DataAdapter` 与 `LiveEvent`。
- **确定性实施步骤**
  1. 做 `ProjectCatalog → PaperCatalog → ReactionCatalog → AuditDeck`。L2 按 DOI、年份、期刊、通讯作者和状态筛选。L3 在缩略图与紧凑表间切换，保留分组、筛选和返回位置。
  2. L4 顶部显示 Entry、状态和异常，中段白底反应式，下段为字段和证据，底部常驻决策及跳卡。`600–719px` 证据与字段上下排，`720–900px` 并排。正文/SI 切换、缩放与上下文页在卡内显示。
  3. `D/→/右滑` 通过，`A/←/左滑` 打开异常标签菜单并区分待修与排除，`W/↑/上滑` 跳过，`J/K` 前后浏览，`E` 打开聚焦分子的编辑入口，`Ctrl+Z` 撤回。以主轴距离至少 72px、轴比至少 1.25 判定手势。拖动限定于卡片抓手，文本框、Modal 和图像缩放不吞快捷键。写入统一等 ACK。
- **自动化验收门禁** — `pnpm -C apps/web run test -- tests/w1_ui` 和 `pnpm -C apps/web run test:e2e -- tests/w1_e2e`。通过标准为 600、768、900px 无横向溢出，键盘/按钮/滑动提交同一命令，跳卡零写入，断线保留草稿，撤回刷新后仍可见。

### W1-C · DSH-Bridge-Agent

- **前置依赖** — `W0-A`、`W0-B`。
- **独占可写路径** — `src/{index.js,tools.js}`、`src/chemex-v2/**`、`tests/v2/dsh/**`、`docs/chemex-v2/local.md`。
- **只读上下文与参考实现** — `src/{store,review,export,rpc}.js`、`tests/helpers/memory-domain.js`、DSH Browser README、第 3 节导入和事件协议。
- **确定性实施步骤**
  1. 实现 `enqueueReviewPackage`，用原包校验、确定性 `import_id` 和原子重命名接通本地 watcher。把完整审核历史按 run 提供给迁移器。
  2. 实现 `projectToLegacyPackage` 和 `exportReviewedRun`，用现有 exporter 写原格式和 manifest。DSH 继续拥有机器提取，审核仍通过 Web 人工提交。
  3. 写 Desktop 启动流程。开发 URL 为 `http://127.0.0.1:5173`，本地成品 URL 为 `http://127.0.0.1:8765`。主控验收侧栏后切换默认审核入口。
- **自动化验收门禁** — `node --test tests/v2/dsh/bridge.test.mjs tests/v2/dsh/export.test.mjs` 和 `python benchmark/run.py --config benchmark/configs/smoke-fixture.json`。通过标准为原工具能投递真实 `p05`，新工具能从已审投影导出且校验 SHA-256。另在 Windows DSH Desktop 实测一次左侧 Agent 投递、右侧原卡原位更新，三层菜单和全屏切换都可用。（该桌面实测记为人工验收项）

## Wave 2 · Ketcher、视角对齐、剪贴板与 OCSR

### W2-A · Depiction-Agent

- **前置依赖** — `W1-A`、`W1-B`、`W1-C`。
- **独占可写路径** — `skills/chemdata/scripts/render.py`、`apps/local/chemex_local/depiction/**`、`apps/web/src/depiction/**`、`apps/local/tests/w2_depiction/**`。
- **只读上下文与参考实现** — 第 3 节 `Mol/Template/RenderResult`、RDKit rdDepictor/rdFMCS/Molfile、RDKit.js。
- **确定性实施步骤**
  1. 实现 `render_native`。有合法 2D 构象时直接绘制。只有 SMILES 时生成坐标并标记 `generated`。反应卡按角色拼接 SVG，箭头条件独立排版。
  2. 实现 `align_to_template`。按同文献同 scope 和同角色选模板，优先已有原子映射与完整子结构匹配。其余用 2 秒 MCS，元素、键阶、环匹配，按 atom map、坐标 RMSD 复排序。匹配少于 4 个重原子或覆盖不足较小骨架的 60% 返回 `no_match`。对称解无法唯一定位时返回 `ambiguous`。模板对齐产生独立衍生 Molblock，原始坐标保留。
  3. 实现 `apply_pose`，以分子坐标中心应用旋转/翻转。根据原分子立体标签重建楔键并 round-trip 比较结构、手性、E/Z、同位素和增强立体组。浏览器即时预览可回退到服务器渲染，正式保存走同一校验。
- **自动化验收门禁** — `python -m pytest apps/local/tests/w2_depiction tests/chemistry/test_render.py -q`。通过标准为原坐标 fixture 不被重算，模板锚点方向按原图，镜像与四次 90° 回转保持化学立体身份，歧义与超时显式报告。

### W2-B · Ketcher-Agent

- **前置依赖** — `W1-A`、`W1-B`、`W1-C`。
- **独占可写路径** — `apps/web/src/editor/**`、`apps/web/scripts/stage-ketcher.mjs`、`apps/web/tests/{w2_editor,w2_editor_e2e}/**`。
- **只读上下文与参考实现** — 第 3 节 `Edit/StructureCandidate/DataAdapter`、Ketcher React README、应用 API 和快捷键文档。
- **确定性实施步骤**
  1. `StructureEditorDialog` 懒加载 Ketcher，等待 `onInit` 后 `setMolecule(sourceBlock)`。保存走 `getMolfile('v3000')` 和 `parseStructure()`，校验返回后发带版本的 `structure` edit。
  2. 键盘作用域由 Modal 独占。关闭时有未提交修改则显示保留草稿/丢弃选项。粘贴文本、Windows bridge 和识别候选共同进入 `loadCandidate`。
  3. 保持原坐标预览与编辑后的预览并列。加载错误显示按钮和重试，能继续浏览其他卡。
- **自动化验收门禁** — `pnpm -C apps/web run test -- tests/w2_editor`、`pnpm -C apps/web run test:e2e -- tests/w2_editor_e2e`。通过标准为首屏未加载 Indigo WASM，开关 20 次无残留监听，旧 Molblock 稳定 round-trip，版本冲突只保留草稿，`Esc` 和绘图快捷键不会向 Deck 发送决策。

### W2-C · Clipboard-Agent

- **前置依赖** — `W1-A`、`W1-B`、`W1-C`。
- **独占可写路径** — `apps/clipboard/**`、`apps/local/chemex_local/clipboard/**`、`apps/web/src/clipboard/**`。
- **只读上下文与参考实现** — 第 3 节 parse/native 端点，ChemDraw CDX 规范、Indigo Python、pywin32、真实 MDLCT 参考。
- **确定性实施步骤**
  1. 写 `classify_clipboard_text`，按 CDXML → V2000/V3000 Molfile → SMILES 路由。编辑器普通粘贴与一键复制使用标准文本通道，复制目标按用户选择生成。文件导入/导出覆盖 CDX/CDXML。
  2. 在启动 ChemEx 的 Windows 登录会话内运行原生桥。只在用户点击「从 ChemDraw 导入」或「复制到 ChemDraw」时打开剪贴板。先从目标版本抓取格式名和字节 fixture，再实现 CDX、MDLCT 和 Unicode 文本读取，Indigo 转成 Molblock。反向写真实验证过的 native 格式和标准文本。
  3. 本地桥只通过 loopback ChemEx 会话调用。公网保留文本及文件通路。若 DSH webview 拦截系统剪贴板能力，以原生桥按钮完成桌面互通，浏览器不需要额外的宿主注入。
- **自动化验收门禁** — `python -m pytest apps/clipboard/tests -q -m "not native"`、Windows 交互桌面运行 `python -m pytest apps/clipboard/tests -q -m native`。通过标准为真实 CDX/MDLCT fixture 保留坐标与立体身份，文本双向通过，Windows 原生 Unicode 和私有格式回读通过。发布记录另附目标 ChemDraw 桌面版普通复制和粘贴各一轮的验收结果。

### W2-D · OCSR-Agent

- **前置依赖** — `W1-A`、`W1-B`、`W1-C`。
- **独占可写路径** — `apps/ocsr/**`、`apps/local/chemex_local/ocsr/**`、`apps/web/src/ocsr/**`、`skills/chemdata/scripts/ocsr.py`。
- **只读上下文与参考实现** — MolScribe `interface.py`、V1 OCSR provider 测试、`OcsrInput`、`StructureCandidate`、证据框坐标定义。
- **确定性实施步骤**
  1. 将 MolScribe 包、Torch 依赖、checkpoint 的来源和 SHA-256 固定到推理部署。启动时加载一次模型，队列限并发，解码异常返回结构化错误。
  2. 实现上传与框选两条入口。框选传 `crop_id` 与规范化 bbox，服务端从真实裁图像素裁切。识别后把预测 Molfile 转为 V3000，记录模型来源、输入摘要与置信度，保留预测坐标。
  3. 以候选形式送入 Ketcher，和原图并排。人工改正后才调用正式结构保存。把新 provider 接到既有 `chemdata_ocsr` 调用层。
- **自动化验收门禁** — `python -m pytest apps/ocsr/tests -q -m "not model"`、`python -m pytest apps/ocsr/tests -q -m model`、`python -m pytest tests/chemistry/test_ocsr.py -q`。通过标准为真模型对冻结单分子图集输出可读 V3000 和非空二维构象，粘贴/框选同一像素得到同一输入摘要，空白、损坏图和无可解析分子可回到编辑器，取消时反应版本不递增。

## Wave 3 · 公网 HTML 发布与多人协同

### W3-A · Cloud-State-Agent

- **前置依赖** — `W2-A`、`W2-B`、`W2-C`、`W2-D`。
- **独占可写路径** — `apps/cloud/{src,migrations,tests}/**`。
- **只读上下文与参考实现** — `/api/v2` 契约、Cloudflare Static Assets、Access JWT、SQLite DO、R2、Tunnel。
- **确定性实施步骤**
  1. `worker.ts` 验证 Access JWT，按 publication membership 绑定 reviewer/publisher；R2 用 SHA-256 作为媒体对象键。发布 `commit` 校验引用和摘要后依次更新可读索引。
  2. `PaperReviewObject` 实现 `acquireClaim`、`renewClaim`、`submitReview`、`exportPatch` 和 WS。Claim、CAS、幂等、事件和投影扣在同一 `transactionSync()` 中。目录列表读取已发布元数据与 DO 聚合状态。
  3. Worker 代理 Python 渲染、解析、OCSR，使用独立服务凭据。云端浏览器使用同源静态 HTML、API 和 WS，裁图按所发布的文献资源 ID 取字节。
- **自动化验收门禁** — `pnpm -C apps/cloud run test -- tests/state.test.ts tests/http.test.ts tests/publication.test.ts`。通过标准为双方同时领单只有一人成功，过期接手，过时版本 `409`，同操作重试返回原事件，WebSocket 重连可追齐，未完成发布不会进入列表。

### W3-B · Cloud-UI-Agent

- **前置依赖** — `W2-A`、`W2-B`、`W2-C`、`W2-D`。
- **独占可写路径** — `apps/web/src/{adapters/cloud,collaboration}/**`、`apps/web/tests/w3_cloud_e2e/**`。
- **只读上下文与参考实现** — `LocalAdapter`、第 3 节 `DataAdapter`/`Claim`/`Patch`、Argilla 队列与提交状态。
- **确定性实施步骤**
  1. 实现 `CloudAdapter`，将 HTTP/WS 映射到同一数据契约。L1/L2 显示项目进度、文献领单者和待审数，进入 L4 时按可用能力启用决策。
  2. 处理租约丢失、HTTP 冲突、WS 补拉与显式草稿比较。下载纸级增量补丁，显示包含事件数及对应发布版本。
  3. 与本地共用卡片、原图缩放、Ketcher 和 OCSR 操作。公网化学代理断线时保留未提交的编辑草稿，并给当前操作提供重试。
- **自动化验收门禁** — `pnpm -C apps/web run build` 和 `pnpm -C apps/web run test:e2e -- tests/w3_cloud_e2e`。通过标准为两浏览器上下文可在不同论文并行审核，同一论文领取互斥，刷新及重连保持身份和正确版本，静态首屏与 API 均能独立返回预期内容。

### W3-C · Publication-Bridge-Agent

- **前置依赖** — `W2-A`、`W2-B`、`W2-C`、`W2-D`。
- **独占可写路径** — `apps/local/chemex_local/publication/**`、`apps/local/tests/w3_roundtrip/**`、`scripts/chemex-release/**`、`docs/chemex-v2/publish.md`。
- **只读上下文与参考实现** — 本地 journal/replay、V1 exporter、`Patch` 与发布 REST、Cloudflare 静态资源与 R2 参考。
- **确定性实施步骤**
  1. `publish` 从本地读一致性快照。针对用户选定的项目和文献，生成不可变发布清单、反应快照、裁图和关联上下文页。先上传内容寻址资源，再提交发布版本。
  2. `apply-patch` 实现预演与提交，按 `event_id` 去重，按版本和基线校验，输出每条冲突的反应与本地版本。成功路径追加单条纸级 `apply_patch` 日志并触发本地热刷新。
  3. 从回流后的快照导出 `rph`、`ml-dataset` 和已审 SDF，验证人审修订、运行记录与文件摘要可追踪。
- **自动化验收门禁** — `python -m pytest apps/local/tests/w3_roundtrip -q`。通过标准为 `publish → 两人审核 → 导出补丁 → 本地回流 → RPH/ML 导出` 整链跑通，同一补丁重放零新增，冲突补丁无部分覆盖，导出文件摘要与事件版本一致。

**最终合并门禁**以实际使用流程收口。Windows DSH Desktop 右侧在 600–900px 实测导入和审阅；带正文/SI 的反应跑通裁图缩放、视角对齐、ChemDraw 往返及截图识别；公网两名审核员在同一发布上完成分工、冲突与增量回流。当前交付为已核查代码和上游接口的实施任务书，Wave 0 契约落盘、上述自动化门禁及 DSH/ChemDraw 桌面联调均属于实施阶段。

---

# 附录 A · 开源参考库选型

| 模块 | 选定 | 关键 API / 文件 | 集成避坑 |
|---|---|---|---|
| 化学审核与滑卡 | **Motion**（React Tinder Card 仅作手势样本） | `useDragControls` / `onDragEnd` | 拖动、键盘、按钮共用一个 command dispatcher，提交结果决定前进；证据图缩放、列表滚动、编辑器焦点各有独立事件域 |
| RDKit 坐标/模板/SVG | **Python RDKit 权威渲染**，RDKit.js 浏览器预览 | `MolFromMolBlock`→`MolDraw2DSVG`；`FindMCS`→`GenerateDepictionMatching2DStructure`；`MolToV3KMolBlock` | 原坐标与对齐衍生物**分别持久化**；MCS 参数、映射排序、镜像楔键复验归 Python；WASM 从输入 Molblock 预览，Web Worker 按需加载 |
| 内置绘图 | **Ketcher Standalone + Indigo WASM** | `Editor`、`StandaloneStructServiceProvider`、`onInit`、`setMolecule()`、`getMolfile('v3000')`、`getCDXml()` | 同一版本 `ketcher-react`/`ketcher-core`/`ketcher-standalone` 一起锁定；Modal 动态 import；快捷键沿用官方映射，ChemEx 只实现外层打开/保存/关闭/粘贴分流 |
| ChemDraw 双向剪贴板 | **浏览器标准文本通道 + Windows 原生 CDX/MDLCT 桥 + Indigo 转码** | `ClipboardEvent.clipboardData`、`writeText`、pywin32 枚举读写、Indigo `loadMoleculeFromFile`/`molfile()`/`saveCdx()` | CDXML/Molfile/SMILES 显式格式判断；普通 `Ctrl+C` 私有格式经 Windows 交互进程读取；MDLCT 按真实抓取字节 fixture 解包 |
| 截图 OCSR | **MolScribe** | `predict_image_file(path, return_atoms_bonds=True, return_confidence=True)` | 保留模型坐标；checkpoint 与环境锁进独立推理部署；粘贴截图与原文框选共用同一候选接口；候选进 Ketcher，人工保存才生成结构修订 |
| DSH 侧栏与本地热刷新 | **DSH Desktop 右侧 Browser + Vite + FastAPI + Watchfiles** | Electron webview 打开 loopback；`awatch()` 监听原子落盘；WebSocket 推送 | 开发访问 Vite（5173），成品从 FastAPI 同源提供（8765）；Vite 同源代理 `/api/v2` 与 WS |
| 公网静态发布与协作 | **Cloudflare Workers Static Assets + SQLite DO + 私有 R2 + Access** | 静态 SPA；`transactionSync()`；R2 以 sha256 为键 | 一个 Worker 部署单元，静态 HTML 与 API 同域；`/api/v2/*` 先经 Worker，避免 SPA fallback 把 API 错误变成 HTML；Python 能力经 Tunnel 后的化学服务 |

参考 URL：

- ORD <https://github.com/open-reaction-database/ord-app>；Argilla <https://docs.argilla.io/latest/how_to_guides/annotate/>
- Motion drag <https://motion.dev/docs/react-use-drag-controls>；Tinder Card <https://github.com/3DJakob/react-tinder-card-demo/blob/master/src/examples/Advanced.js>
- rdDepictor <https://rdkit.org/docs/source/rdkit.Chem.rdDepictor.html>；rdFMCS <https://rdkit.org/docs/source/rdkit.Chem.rdFMCS.html>；RDKit.js <https://rdkitjs.com/>
- Ketcher <https://github.com/epam/ketcher/blob/master/packages/ketcher-react/README.md>；快捷键 <https://github.com/epam/ketcher/blob/master/documentation/help.md>
- Clipboard API <https://developer.mozilla.org/en-US/docs/Web/API/Clipboard/write>；CDX 规范 <https://iupac.github.io/IUPAC-FAIRSpec/cdx_sdk/>；pywin32 <https://mhammond.github.io/pywin32/win32clipboard.html>；Indigo Python <https://lifescience.opensource.epam.com/indigo/api/python_ref.html>
- MolScribe <https://github.com/thomas0809/MolScribe/blob/main/molscribe/interface.py>；MolNexTR <https://github.com/CYF2000127/MolNexTR>
- Cloudflare 静态 SPA <https://developers.cloudflare.com/workers/static-assets/routing/single-page-application/>；SQLite DO <https://developers.cloudflare.com/durable-objects/api/sqlite-storage-api/>；R2 <https://developers.cloudflare.com/r2/api/workers/workers-api-reference/>；Access JWT <https://developers.cloudflare.com/cloudflare-one/identity/authorization-cookie/validating-json/>；Tunnel <https://developers.cloudflare.com/cloudflare-one/networks/connectors/cloudflare-tunnel/>
