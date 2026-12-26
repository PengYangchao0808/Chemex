"""Build an offline Chinese review workbook and interactive evidence viewer for a unified snapshot."""

from __future__ import annotations
from collections import Counter, defaultdict
from pathlib import Path
import argparse, base64, hashlib, json, re, sqlite3
from contextlib import closing
from functools import lru_cache


def read(p):
    return json.loads(p.read_text("utf-8"))


def js(v):
    return json.dumps(v, ensure_ascii=False, separators=(",", ":"))


def fmt(v):
    if isinstance(v, (list, tuple)):
        return "  |  ".join(fmt(x) if x is not None else "∅" for x in v)
    if isinstance(v, dict):
        return js(v)
    return "" if v is None else str(v)


def flatten(v):
    return re.sub(r"[\x00-\x08\x0b-\x0c\x0e-\x1f]", " ", fmt(v))[:32000]


def encode(raw):
    return base64.b64encode(raw).decode("ascii")


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


EXCLUSIONS = {
    "CHECK_MENTION",
    "POSSIBLE_REPEAT",
    "POSSIBLE_CROSS_TABLE_REPEAT",
    "ALSO_IN_T1",
    "NEW_STRUCTURE_PROPOSAL",
    "IN_SITU_DIPOLE_MODEL",
}


class Export:
    def __init__(self, root, out, db, windows=None, deep=None):
        def auxiliary(path, key):
            if path is None:
                return {}
            info = read(path)
            if info["snapshot"] != read(root / "manifest.json")["id"]:
                raise ValueError("wrong snapshot for " + str(path))
            return info[key]

        self.windows = auxiliary(windows, "rows")
        self.deep = auxiliary(deep, "results")

        self.root, self.out, self.db = root, out, db
        self.summary = read(root / "summary.json")
        self.stats = self.summary["totals"]
        self.graphs = sorted(
            [read(f) for f in (root / "papers").glob("*.json")],
            key=lambda g: (g["paper"]["source_plan"] != "pilot22", g["paper"]["paper_id"]),
        )
        self.papers = {g["paper"]["paper_id"]: g["paper"] for g in self.graphs}
        self.nodes = {k: v for g in self.graphs for k, v in g["nodes"].items()}
        self.rs = {r["id_key"]: r for g in self.graphs for r in g["rows"]}
        self.jobs = {
            x["job"]: x
            for x in map(json.loads, (root / "jobs.jsonl").read_text("utf-8").splitlines())
        }
        self.cm = defaultdict(list)
        for k, d in db.execute("select reaction,data from comparison order by paper,old_id,source"):
            self.cm[k].append(json.loads(d))
        self.conservative = {
            k
            for k, r in self.rs.items()
            if r["target"]
            and r["all_centers_exact"]
            and r["review"] != "conflict"
            and not r["mapping"]
            and not EXCLUSIONS.intersection(r["issues"])
        }
        self.complete = {
            k
            for k, r in self.rs.items()
            if r["target"]
            and r["all_centers_exact"]
            and all(self.jobs[c["job"]]["center"]["complete_atom_map"] for c in r["checks"])
        }
        self.restored = {k for k, c in self.cm.items() if any(i.get("restored_pair") for i in c)}
        self.links = list(db.execute("select * from possible_links order by producer,consumer,cid"))
        self.ps = defaultdict(list)
        for a, b, c, v in self.links:
            self.ps[a].append([b, c, "下游"])
            self.ps[b].append([a, c, "上游"])

    def version(self, p):
        return self.nodes[p["cid"]]["versions"].get(p["version"], {})

    def excel(self):
        import xlsxwriter

        book = xlsxwriter.Workbook(
            self.out.with_suffix(".xlsx"),
            {"strings_to_formulas": False, "strings_to_urls": False, "constant_memory": True},
        )
        head = book.add_format(
            dict(
                bg_color="#103648", font_color="#FFFFFF", bold=True, valign="vcenter", font_size=11
            )
        )
        cell = [
            book.add_format(
                dict(
                    bg_color=bg,
                    font_color="#173949",
                    valign="vcenter",
                    font_size=10,
                    text_wrap=True,
                )
            )
            for bg in ("#FFFFFF", "#EDF5F5")
        ]
        orange = book.add_format(
            dict(bg_color="#FEEDD6", font_color="#87381A", bold=True, valign="vcenter")
        )
        teal = book.add_format(
            dict(bg_color="#D4EEE7", font_color="#006252", bold=True, valign="vcenter")
        )

        def sheet(title, cols, data, frozen=2, height=35):
            ws = book.add_worksheet(title)
            cols = cols.split()
            ws.set_tab_color(
                "#077669" if title in ("总览", "文献", "目标反应", "原十篇对照") else "#6994A4"
            )
            ws.hide_gridlines(2)
            ws.set_zoom(85)
            ws.freeze_panes(1, frozen)
            ws.set_row(0, 31)
            for i, col in enumerate(cols):
                label, _, width = col.partition("/")
                ws.set_column(i, i, int(width or 18))
                ws.write(0, i, label, head)
            n = 0
            for n, row in enumerate(data, 1):
                if len(row) != len(cols):
                    raise ValueError((title, n, len(row), len(cols)))
                ws.set_row(n, height)
                for i, v in enumerate(row):
                    if isinstance(v, bool):
                        v = "是" if v else "否"
                    if not isinstance(v, (int, float)):
                        v = flatten(v)
                    st = (
                        orange
                        if v
                        in (
                            "conflict",
                            "MISMATCH",
                            "label_only_provisional",
                            "incomplete",
                            "canceled",
                        )
                        else teal if v in ("MATCH", "exact", "已恢复") else cell[n % 2]
                    )
                    ws.write(n, i, v, st)
            if n:
                ws.autofilter(0, 0, n, len(cols) - 1)

        s = self.stats
        sheet(
            "总览",
            "ChemEx/27 本轮/20 口径与检索路径/101",
            [
                (
                    "[3+2] 统一精炼",
                    "待审草稿",
                    "全表以文献内编号和结构版本定位。结果未经人工盲检，无生产发布。",
                ),
                (
                    "文献",
                    s["papers"],
                    f"{s['docs']} 份 PDF，共 {s['pages']} 页。文献表中 SI 缺失表示本地未取得。",
                ),
                (
                    "原十篇",
                    s["pilot"],
                    f"{s['pilot_target']} 条目标及 {s['pilot_context']} 条上下游均保留。原十篇对照可筛选已恢复的 {s['restored']} 组异构体。",
                ),
                (
                    "原批次提及",
                    s["baseline"],
                    f"逐条对照在旧批次对照。{s['provisional_mentions']} 条只凭编号和结果关联，需查原文。",
                ),
                (
                    "目标候选",
                    s["target"],
                    f"含失败、混合物、优化实验及可能重复的正文提及。另收录 {s['context']} 条背景步骤。",
                ),
                (
                    "可核验端点",
                    s["complete"],
                    "按产物逐个提交，可能有专供映射的原位中间体。投料和映射输入分列。",
                ),
                (
                    "全产物中心吻合",
                    s["exact"],
                    "每个产物都符合 [3+2] 的连接关系。不能据此确定立体构型、唯一映射或实验归属。",
                ),
                (
                    "保守筛选",
                    len(self.conservative),
                    "在全产物吻合中排除冲突行、替代映射输入、原位模型、新结构提议、仅编号关联及标记的潜在重复。仍需审核。",
                ),
                (
                    "全原子一致映射",
                    len(self.complete),
                    "该行每个产物的共识覆盖全部原子。代表映射仅供辅助核对。",
                ),
                (
                    "HRMS 吻合",
                    s["match"],
                    "按产品槽绑定实测峰。多产物需全部吻合，仍须复查编号和加合物。",
                ),
                (
                    "缺结构",
                    s["no_endpoint"],
                    "报告生成产物但无法核齐结构端点，见目标反应中的缺口列。",
                ),
                (
                    "二查触发",
                    s["pending_stereo"],
                    "包含缺结构、立体、质量和多产物等触发项。与冲突可重叠。",
                ),
                (
                    "缺口与冲突",
                    s["conflicts"],
                    "目标行中至少有一项冲突。按反应键在证据、质谱、原子映射和参与物之间对照。",
                ),
                (
                    "原图定位",
                    "PDF 物理页",
                    "页从 1 开始，槽位、名称序号、文本偏移从 0 开始。图框坐标为 PDF 点，左上角为原点。",
                ),
                (
                    "候选连接",
                    s["links"],
                    "同篇同一 CID 及结构版本的产物和反应物关联。尚未确认实际先后关系。",
                ),
                (
                    "全量数据",
                    "unified.sqlite3",
                    "单元格过长时截断显示。数字和空白请以对应 JSON 及原文为准。",
                ),
            ],
            1,
            41,
        )

        def papers():
            for pid, p in self.papers.items():
                a = self.summary["papers"][pid]
                yield [
                    pid,
                    p["family"],
                    p["source_plan"],
                    p["si"],
                    p.get("year"),
                    p["doi"],
                    p["title"],
                ] + [
                    a[x]
                    for x in "docs pages rows target context complete exact match no_endpoint conflicts pending_stereo pilot table aliases provisional_mentions names cids versions optical optical_structures held optical_pairs".split()
                ]

        sheet(
            "文献",
            "文献ID/19 家族 来源 SI 年/10 DOI/32 篇名/75 文件/10 页数/10 全部/10 目标/10 背景/10 端点齐/11 中心吻合/12 HRMS吻合/14 结构缺/12 冲突/10 二查/10 试点/11 补表/11 关联/11 暂关联/11 名称/10 CID/10 版本/10 图框/10 可解析/11 搁置/10 图像线索/12",
            papers(),
        )

        def vals(s, key):
            return [v.get(key) for v in s]

        def rows(target):
            for k, r in self.rs.items():
                if r["target"] != target:
                    continue

                def sm(side):
                    return [self.version(x).get("smiles") for x in r[side]]

                ev = r["evidence"]
                co = r.get("conditions") or {}
                yield [
                    k,
                    r["origin"],
                    r.get("group"),
                    r.get("arrow"),
                    r.get("label"),
                    r.get("reaction_type"),
                    r.get("outcome"),
                    r.get("yield_raw"),
                    r.get("yield_scope"),
                    r.get("selectivity"),
                    co.get("conditions_raw"),
                    co.get("reagents"),
                    co.get("solvent"),
                    co.get("temperature"),
                    co.get("time"),
                    vals(r["reactants"], "label"),
                    vals(r["products"], "label"),
                    vals(r["mapping"], "label"),
                    r["endpoints_complete"],
                    r["all_centers_exact"],
                    k in self.complete,
                    k in self.conservative,
                    r["mass"],
                    r["review"],
                    r["stereo_pass2"],
                    r.get("stereo_scope"),
                    r["issues"],
                    r.get("notes"),
                    [str(e["doc_id"]) + " p." + str(e["page"]) for e in ev],
                    sm("reactants"),
                    sm("products"),
                    sm("mapping"),
                    r.get("inference"),
                    r.get("legacy_ids"),
                    r.get("mention_ids"),
                    k.split(":")[0],
                ]

        cols = "反应键/41 来源 组号 箭头 标签/33 类型/26 结果 收率原文/19 收率口径 选择性/30 原始条件/70 试剂/43 溶剂/25 温度/21 时间/21 投料编号/34 产物编号/32 映射替代编号/28 端点齐/12 中心吻合/13 全原子共识/16 保守筛选/13 HRMS/24 复核/16 二查触发/44 立体范围 缺口/70 注释/60 文献页/55 投料SMILES/75 产物SMILES/75 映射替代SMILES/62 推断/55 旧单元ID/24 原批次ID/32 文献ID/19"
        sheet("目标反应", cols, rows(True), 1, 52)
        sheet("背景步骤", cols, rows(False), 1, 52)

        def comparisons(source):
            for k, ls in self.cm.items():
                for a in ls:
                    if a["source"] != source:
                        continue
                    old, cur = a["original"], a["current"]
                    orig = next(
                        (
                            b
                            for b in ls
                            if b["source"] == "candidate" and b["old_id"] == a["old_id"]
                        ),
                        {},
                    )
                    yield [
                        a["paper"],
                        a["old_id"],
                        k,
                        a["reason"],
                        "已恢复" if k in self.restored else "",
                        a.get("prior_light"),
                        a.get("tier"),
                        a.get("old_cids") or a.get("original_labels"),
                        a.get("yield_raw"),
                        self.rs[k].get("yield_raw"),
                        old.get("reactants"),
                        old.get("products"),
                        orig.get("original", {}).get("products"),
                        cur["reactants"],
                        cur["products"],
                        cur["mapping"],
                        orig.get("old_center"),
                        a["exact"],
                        orig.get("old_mass", a.get("old_mass")),
                        a["mass"],
                        self.rs[k]["issues"],
                    ]

        for title, x in [
            ("原十篇对照", "pilot"),
            ("旧批次对照", "candidate"),
            ("旧P6C对照", "p6c"),
        ]:
            sheet(
                title,
                "文献ID/19 旧ID/28 现反应键/40 关系/26 双产物 原灯色 层级 原CID或标签/50 旧候选收率 现收率 该来源原投料/74 该来源原产物/74 旧批次原产物/74 现投料/74 现产物/74 映射替代/74 旧批次中心 现中心吻合 原HRMS 现HRMS 当前缺口/69",
                comparisons(x),
                2,
                55,
            )

        def parts():
            for k, r in self.rs.items():
                for side in ("reactants", "products", "mapping"):
                    for p in r[side]:
                        v = self.version(p)
                        yield [
                            k,
                            side,
                            p["slot"],
                            p["label"],
                            p["cid"],
                            p["version"],
                            p.get("scope"),
                            p.get("source"),
                            p.get("salt"),
                            v.get("formula"),
                            v.get("smiles"),
                            v.get("inchikey"),
                            p.get("mass"),
                            self.nodes[p["cid"]].get("issues"),
                        ]

        sheet(
            "参与物",
            "反应键/42 角色 槽位/9 标签/26 CID/34 结构版本/29 立体范围 来源 盐 分子式/23 SMILES/87 InChIKey/37 HRMS/22 节点缺口/50",
            parts(),
            1,
        )
        sheet(
            "化合物",
            "CID/36 同篇别名/34 优先版本/31 版本数/12 名称序号/25 关联图框/48 问题/55",
            (
                [
                    k,
                    n["aliases"],
                    n.get("default"),
                    len(n["versions"]),
                    n["names"],
                    n["images"],
                    n["issues"],
                ]
                for k, n in self.nodes.items()
            ),
            1,
        )
        sheet(
            "结构版本",
            "CID/36 版本/30 优先/10 分子式/23 SMILES/84 InChIKey/37 来源证据/65 未定立体位点/29 全局精确对应/20 同结构图框/56",
            (
                [
                    cid,
                    w,
                    w == n.get("default"),
                    v["formula"],
                    v["smiles"],
                    v["inchikey"],
                    v["sources"],
                    v["unspecified"],
                    v.get("global_exact"),
                    v.get("matching_images"),
                ]
                for cid, n in self.nodes.items()
                for w, v in n["versions"].items()
            ),
        )
        sheet(
            "名称",
            "文献ID/19 序号/10 标签/20 CID/32 候选名称/85 OPSIN结构/74 原始名称/82 文件/39 页/9 偏移/11 来源/19 HRMS片段/75",
            (
                [
                    a,
                    i,
                    l,
                    c,
                    n,
                    o,
                    z.get("raw_name"),
                    d,
                    p,
                    z.get("offset"),
                    z["kind"],
                    z.get("mass_evidence"),
                ]
                for a, i, l, c, n, o, d, p, h in self.db.execute(
                    "select paper,idx,label,group_concat(cid),name,opsin,doc,page,data from name_mentions left join compound_names using(paper,idx) group by paper,idx order by paper,idx"
                )
                for z in [json.loads(h)]
            ),
        )
        sheet(
            "图框",
            "图框ID/43 页/9 位置/41 标签/17 关联方式/20 置信值/12 光学候选结构/86 关联CID及理由/61",
            (
                [i, p, z["bbox"], l, z["assignment"], c, m, refs]
                for i, p, l, c, m, b, refs in self.db.execute(
                    "select id,page,label,confidence,smiles,data,group_concat(cid||' '||association) from drawings left join compound_drawings on id=drawing group by id order by id"
                )
                for z in [json.loads(b)]
            ),
            1,
            26,
        )
        sheet(
            "证据",
            "反应键/41 序号/10 PDF/42 物理页/11 方式/17 图框/45 原文片段/120",
            self.db.execute("select * from evidence order by reaction,ordinal"),
            1,
            56,
        )
        sheet(
            "质谱",
            "反应键/41 槽位/10 CID/30 版本/30 结果/21 实测m_z/15 加合物/16 实测式/22 结构离子式/24 计算m_z/16 偏差ppm/14 文献理论值/15 证据来源/17 文件/41 页/9 摘录/101",
            (
                [
                    k,
                    i,
                    a["cid"],
                    a.get("version"),
                    st,
                    m,
                    ad,
                    a.get("observed_formula"),
                    a.get("calc_formula"),
                    a.get("calc_mz"),
                    ppm,
                    a.get("calcd_mz"),
                    a["basis"],
                    d,
                    p,
                    a["evidence"].get("quote"),
                ]
                for k, role, i, d, p, m, ad, st, ppm, h in self.db.execute(
                    "select * from assays order by reaction,slot"
                )
                for a in [json.loads(h)]
            ),
            1,
            44,
        )

        def checks():
            for k, r in self.rs.items():
                for c in r["checks"]:
                    x = self.jobs.get(c.get("job"), {})
                    a = x.get("center", {})
                    b = x.get("step", {})
                    yield [
                        k,
                        c["slot"],
                        c["cid"],
                        c["status"],
                        a.get("family"),
                        a.get("complete_atom_map"),
                        a.get("mapped_atom_count"),
                        a.get("embeddings"),
                        a.get("product_formed_bonds"),
                        a.get("consensus_atom_map"),
                        a.get("mapped_reaction_smiles"),
                        a.get("representative_smiles"),
                        c.get("passed"),
                        c.get("solver"),
                        b.get("failures"),
                        b.get("warnings"),
                        c.get("job"),
                    ]

        sheet(
            "原子映射",
            "反应键/41 槽位/10 产物CID/29 中心状态/23 家族 全共识/12 共识原子/14 嵌入数/12 产物成键/28 共识映射/61 全共识反应式/103 代表反应式仅供核查/103 步骤通过/14 MCS/20 失败项/51 警告/51 任务键/70",
            checks(),
            1,
            54,
        )
        sheet("候选路线", "前反应键/43 后反应键/43 共享CID/34 共享版本/31", self.links)
        sheet(
            "待查提案",
            "文献ID/19 来源/17 提案ID/31 状态/23 原因/41 匹配项/40 左侧/57 右侧/57 数值 文件/40 页/9 证据/90",
            (
                [
                    pid,
                    o,
                    i,
                    a.get("status"),
                    a.get("reason"),
                    a.get("matches"),
                    a.get("left") or a.get("reactants"),
                    a.get("right") or a.get("products"),
                    a.get("yield_raw"),
                    e.get("doc_id"),
                    e.get("page"),
                    e.get("quote"),
                ]
                for pid, o, i, h in self.db.execute("select * from pending")
                for a in [json.loads(h)]
                for e in [a.get("evidence") or {}]
            ),
            2,
            47,
        )
        sheet(
            "缺口",
            "反应键/41 范围/14 问题代码/47 状态/21 文献ID/21",
            self.db.execute(
                "select reaction,case when target then '目标' else '背景' end,code,review,paper from gaps join reactions on id=reaction order by reaction,code"
            ),
            1,
            22,
        )
        sheet(
            "来源文件",
            "PDF/42 文献ID/20 角色 页数/12 SHA256/76",
            self.db.execute("select * from documents order by paper,doc"),
        )
        if self.windows:
            sheet(
                "补图导航",
                "反应键/41 导航理由待核/55 文件/42 页/10 图框/40 页内标题/50 附近结构ID/45 SHA256/70",
                (
                    [
                        k,
                        item["why"],
                        item["doc"],
                        item["page"],
                        item["bbox"],
                        item["headings"],
                        item["drawing"],
                        item["sha256"],
                    ]
                    for k, ls in self.windows.items()
                    for item in ls
                ),
                1,
                35,
            )
        if self.deep:
            sheet(
                "MCS复算",
                "反应键/41 槽位/9 目标/11 复算结果/17 步骤通过/13 失败项/45 警告/55 原任务键/70 复算键/70",
                (
                    [
                        a["id"],
                        a["slot"],
                        a["target"],
                        b["solver"],
                        b["step"]["passed"],
                        b["step"].get("failures"),
                        b["step"].get("warnings"),
                        k,
                        b["deep_job"],
                    ]
                    for k, b in self.deep.items()
                    for a in b["affected"]
                ),
                1,
                35,
            )
        book.close()

    def html(self, assets, scope):
        import pymupdf

        sources = {doc["doc_id"]: doc for p in read(scope) for doc in p["docs"]} if scope else {}
        documents = {d: sha for d, sha in self.db.execute("select doc,sha256 from documents")}

        @lru_cache(maxsize=4)
        def pdf(d):
            f = Path(sources[d]["pdf_path"])
            if digest(f.read_bytes()) != documents[d]:
                raise ValueError("source changed " + d)
            return pymupdf.open(f)

        clips = []

        @lru_cache(maxsize=None)
        def clip(d, i, b):
            if d not in sources or not b:
                return None
            page = pdf(d)[i - 1]
            bb = pymupdf.Rect(*b) & page.rect
            if bb.is_empty or bb.get_area() > 0.78 * page.rect.get_area():
                return None
            zoom = min(2.4, 1250 / bb.width)
            pix = page.get_pixmap(clip=bb, matrix=pymupdf.Matrix(zoom, zoom), alpha=False)
            clips.append(encode(pix.tobytes("jpeg", jpg_quality=85)))
            return len(clips) - 1

        imgs = []
        index = {}
        for sm, v in read(self.root / "drawings.json").items():
            if not (assets / v["path"]).resolve().is_relative_to(assets.resolve()):
                raise ValueError("invalid redraw path")
            raw = (assets / v["path"]).read_bytes()
            if digest(raw) != v["sha256"]:
                raise ValueError("redraw changed")
            index[sm] = len(imgs)
            imgs.append(encode(raw))
        names = {
            p: {j: a for j, a in enumerate(g["names"])} for p, g in zip(self.papers, self.graphs)
        }
        rows = []
        for k, r in self.rs.items():
            pid = k.split(":")[0]
            rec = {
                w: r.get(w)
                for w in (
                    "id_key",
                    "id",
                    "target",
                    "origin",
                    "label",
                    "group",
                    "outcome",
                    "yield_raw",
                    "yield_scope",
                    "conditions",
                    "selectivity",
                    "stereo_scope",
                    "stereo_pass2",
                    "mass",
                    "review",
                    "all_centers_exact",
                    "endpoints_complete",
                    "issues",
                    "notes",
                    "inference",
                    "prior_light",
                    "reaction_type",
                )
            }
            rec.update(
                pid=pid,
                restored=k in self.restored,
                conservative=k in self.conservative,
                complete=k in self.complete,
                links=self.ps[k],
            )
            rec["old"] = [
                {
                    w: c.get(w)
                    for w in ("source", "old_id", "reason", "old_center", "old_mass", "original")
                }
                for c in self.cm[k]
            ]
            for side in ("reactants", "products", "mapping"):
                parts = []
                for p in r[side]:
                    v = self.version(p)
                    n = self.nodes[p["cid"]]
                    sm = v.get("smiles")
                    nm = [names[pid][i] for i in n["names"]]
                    parts.append(
                        dict(
                            label=p["label"],
                            cid=p["cid"],
                            version=p["version"],
                            scope=p.get("scope"),
                            sm=sm,
                            im=index.get(sm),
                            formula=v.get("formula"),
                            key=v.get("inchikey"),
                            assays=p.get("assays"),
                            names=[
                                dict(
                                    name=a["name"],
                                    page=a["page"],
                                    doc=a["doc"],
                                    same=bool(sm and a.get("opsin") == sm),
                                )
                                for a in nm
                            ],
                            flags=n["issues"],
                        )
                    )
                rec[side] = parts
            rec["nav"] = [
                dict(
                    doc=e["doc"],
                    page=e["page"],
                    anchor=" / ".join(e["why"]),
                    box=e["bbox"],
                    clip=clip(e["doc"], e["page"], tuple(e["bbox"])),
                )
                for e in self.windows.get(k, [])
            ]
            rec["ev"] = [
                dict(
                    doc=e["doc_id"],
                    page=e["page"],
                    anchor=e["anchor"],
                    excerpt=e["quote"],
                    box=e["bbox"],
                    clip=clip(e["doc_id"], e["page"], tuple(e["bbox"] or [])),
                )
                for e in r["evidence"]
            ]
            rec["checks"] = [
                dict(
                    status=c["status"],
                    passed=c.get("passed"),
                    solver=c.get("solver"),
                    deep_solver=self.deep.get(c.get("job"), {}).get("solver"),
                    cid=c["cid"],
                    **{
                        a: self.jobs.get(c.get("job"), {}).get("center", {}).get(a)
                        for a in (
                            "product_formed_bonds",
                            "complete_atom_map",
                            "representative_smiles",
                            "mapped_atom_count",
                        )
                    },
                )
                for c in r["checks"]
            ]
            rows.append(rec)
        print("rows, redraws, clips", len(rows), len(imgs), len(clips), flush=True)
        ctx = dict(
            papers=self.papers,
            rows=rows,
            stats=self.stats,
            imgs=imgs,
            clips=clips,
            snap=read(self.root / "manifest.json")["id"][:12],
        )
        raw = Path(__file__).with_name("unified_viewer.html").read_text("utf8")
        self.out.with_suffix(".html").write_text(
            raw.replace("@@PAYLOAD@@", js(ctx).replace("<", r"\u003c")), "utf8"
        )


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("snapshot", type=Path)
    p.add_argument("out", type=Path, help="Base path without a suffix")
    p.add_argument("--assets", type=Path, help="Folder containing redraw/. Enables HTML output.")
    p.add_argument("--scope", type=Path, help="Local scope.json. Enables evidence crops.")
    p.add_argument("--windows", type=Path)
    p.add_argument("--deep", type=Path)
    p.add_argument("--skip-excel", action="store_true")
    a = p.parse_args()
    a.out.parent.mkdir(parents=True, exist_ok=True)
    with closing(
        sqlite3.connect((a.snapshot / "unified.sqlite3").resolve().as_uri() + "?mode=ro", uri=True)
    ) as db:
        x = Export(a.snapshot, a.out, db, a.windows, a.deep)
        if not a.skip_excel:
            x.excel()
        if a.assets:
            x.html(a.assets, a.scope)


if __name__ == "__main__":
    main()
