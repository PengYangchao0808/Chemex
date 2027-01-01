"""Reproducible review workbook. Keep model-free navigation separate from host observations."""

from __future__ import annotations

from collections import Counter
import json
import os
import tempfile

from chemex.engine import host_snapshot, reading
from chemex.tools.util import sha256_json


def _text(value):
    if isinstance(value, (list, tuple)):
        return " | ".join(_text(i) for i in value)
    if isinstance(value, dict):
        return json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    return "" if value is None else str(value)


def _refs(row):
    return " / ".join(dict.fromkeys(f"{e['doc_id']} p.{e['page']}" for e in row.get("evidence", [])))


def _conditions(row):
    v = row.get("conditions") or {}
    return v.get("conditions_raw", v) if isinstance(v, dict) else v


class Tables:
    def __init__(self, book):
        self.book = book
        self.sheets = {}
        self.header = book.add_format(
            dict(bg_color="#16394E", font_color="#FFFFFF", bold=True, valign="vcenter")
        )
        self.colors = [
            book.add_format(dict(bg_color=c, font_color="#153849", valign="vcenter"))
            for c in ("#FFFFFF", "#EBF4F5")
        ]
        self.attention = book.add_format(dict(bg_color="#FFEFCD", font_color="#794407"))

    def create(self, name, headers, widths):
        s = self.book.add_worksheet(name)
        s.hide_gridlines(2)
        s.freeze_panes(1, 1)
        s.set_zoom(85)
        s.set_tab_color("#CD834F" if name in ("SI 补件", "差异复核") else "#16766F")
        s.set_row(0, 30)
        s.write_row(0, 0, headers.split("|"), self.header)
        for k, width in enumerate(widths):
            s.set_column(k, k, width)
        if len(headers.split("|")) != len(widths):
            raise ValueError(name)
        self.sheets[name] = [s, 0, len(widths)]

    def row(self, name, *values):
        table = self.sheets[name]
        table[1] += 1
        s, n, cols = table
        if len(values) != cols:
            raise ValueError("invalid column count: " + name)
        s.set_row(n, 20)
        for j, v in enumerate(values):
            if not isinstance(v, (int, float, bool)):
                v = _text(v)
                if len(v) > 32760:
                    v = v[:32720] + " … 见分篇原始记录"
            s.write(n, j, v, self.colors[n % 2])

    def finish(self):
        for name, (s, n, k) in self.sheets.items():
            if n:
                s.autofilter(0, 0, n, k - 1)
            if name == "文献" and n:
                for j in (8, 9, 12):
                    s.conditional_format(
                        1, j, n, j, dict(type="cell", criteria=">", value=0, format=self.attention)
                    )


def _sheets(t):
    t.create(
        "文献",
        "文献 ID|年份|标题|DOI|阅读顺序|正文页|SI 页|SI 文件|未关联 SI|收率待核|历史行|宿主草稿|结构未齐|二查|目标候选|分篇文件|SI 句柄|实验清单匹配",
        [19, 9, 66, 36, 16, 10, 10, 10, 13, 13, 11, 12, 12, 10, 12, 50, 35, 24],
    )
    t.create(
        "SI 补件",
        "文献 ID|下一步|LitScout 状态|本地校验|补回文档|正文提及补充材料的页|来源线索与上次结果|明确无 SI 证据|正文附件链接候选",
        [18, 24, 20, 29, 26, 25, 80, 48, 72],
    )
    t.create(
        "宿主草稿",
        "文献 ID|修订|实验 ID|反应类别|反应物 CID|产物 CID|结果|收率|口径|选择性|实验条件|实验依据|HRMS|二查|缺口|备注|问题|推断|组别|步号|子步骤|构型范围|HRMS 记录",
        [18, 9, 23, 30, 28, 28, 14, 14, 15, 23, 79, 47, 16, 35, 35, 55, 44, 54, 18, 9, 48, 22, 46],
    )
    t.create(
        "历史记录",
        "文献 ID|行 ID|来源|目标反应|反应类别|反应物|有序产物|结果|收率|口径|选择性|原始条件|证据|候选 SI 编号|中心吻合|质量|二查|缺口",
        [18, 25, 18, 12, 26, 43, 43, 16, 14, 13, 24, 58, 48, 21, 13, 16, 42, 47],
    )
    t.create(
        "SI 实验候选",
        "文献 ID|实验 ID|SI 文档|起始页|类别|编号|标题|产率与选择性等原文|通法候选|关联历史行|首段证据引用",
        [18, 13, 35, 10, 22, 22, 57, 54, 16, 31, 48],
    )
    t.create(
        "通法", "文献 ID|通法 ID|文档|起始页|需回正文|实验段|首段证据引用", [18, 13, 36, 10, 20, 92, 44]
    )
    t.create(
        "差异复核",
        "文献 ID|原因|历史行|历史收率|SI 编号|SI 收率候选|SI 起始页|处理提示",
        [18, 34, 24, 16, 16, 24, 13, 68],
    )
    t.create("化合物", "文献 ID|来源|CID|标签|结构版本|SMILES|问题", [18, 15, 29, 27, 33, 76, 41])
    t.create(
        "质量复算",
        "文献 ID|历史行|产物槽|编号|加合离子|实测质荷比|理论质荷比|偏差 ppm|复算结果|证据",
        [18, 27, 10, 20, 18, 14, 14, 16, 21, 50],
    )
    t.create(
        "正文定位",
        "文献 ID|页码|历史引用|文字稀少|图表提及|实验和补件线索|PDF 相对路径",
        [18, 10, 12, 12, 38, 86, 69],
    )


def _populate(t, root, report, queue):
    actions = Counter()
    for meta in report["items"]:
        pid = meta["paper_id"]
        obj = host_snapshot._get(root, "papers", meta["handle"])
        p = obj["paper"]
        task = queue.get(pid, {})
        main = next(d["pdf_path"] for d in obj["documents"] if d["doc_type"] == "main")
        si = reading.get(root, meta["si_handle"], "si", pid)
        spans = {b["ref"]: b for b in si["sections"]}
        xs = {e["id"]: e for e in obj["indexes"]["experiments"]}
        review = meta["action"]
        actions[review] += 1
        t.row(
            "文献",
            pid,
            p.get("year"),
            p["title"],
            p.get("doi"),
            meta["route"],
            meta["main_pages"],
            meta["si_pages"],
            meta["si_files"],
            meta["unlinked_si"],
            meta["differing_yields"],
            meta["base_rows"],
            meta["host_rows"],
            meta["incomplete"],
            meta["pass2"],
            meta["targets"],
            "papers/" + meta["handle"] + ".json",
            meta["si_handle"],
            meta["registration"],
        )
        for page in obj["main_pages"]:
            mentions = [q["quote"] for q in page["mentions"]]
            t.row(
                "正文定位", pid, page["page"], page["cited"], page["thin"], page["anchors"], mentions, main
            )
        t.row(
            "SI 补件",
            pid,
            review,
            task.get("scout_status"),
            task.get("issues"),
            task.get("added"),
            meta["si_references"],
            task.get("findings"),
            task.get("no_si_evidence"),
            meta["source_links"],
        )
        host = obj["host_draft"] or {}
        for r in host.get("items", []):
            t.row(
                "宿主草稿",
                pid,
                host["revision"],
                r["id"],
                r.get("reaction_type"),
                r.get("reactant_cids") or r.get("reactants"),
                r.get("product_cids") or r.get("products"),
                r.get("outcome"),
                r.get("yield_raw"),
                r.get("yield_scope"),
                r.get("selectivity"),
                _conditions(r),
                _refs(r),
                r.get("hrms_status"),
                r.get("pass2_triggers"),
                r.get("gaps"),
                r.get("notes"),
                r.get("issues"),
                r.get("inference"),
                r.get("group"),
                r.get("step"),
                r.get("substeps"),
                r.get("stereo_scope"),
                r.get("hrms"),
            )
        for origin, nodes in (("历史", obj["compounds"]), ("宿主", host.get("compounds", {}))):
            for cid, n in nodes.items():
                for version, d in (n["versions"] or {"": {}}).items():
                    t.row(
                        "化合物", pid, origin, cid, n["aliases"], version, d.get("smiles"), n.get("issues")
                    )
        links = {}
        for r in obj["base_rows"]:
            for candidate in r["si_candidates"]:
                eid = candidate["id"]
                links.setdefault(eid, []).append(r["id"])
                if candidate["flags"]:
                    t.row(
                        "差异复核",
                        pid,
                        candidate["flags"],
                        r["id"],
                        r.get("yield_raw"),
                        eid,
                        candidate["yields"],
                        xs[eid]["page"],
                        "核对投料、条件、产物槽与收率口径。保留独立实验。",
                    )
            t.row(
                "历史记录",
                pid,
                r["id"],
                r["origin"],
                r["target"],
                r.get("reaction_type"),
                r["smiles"]["reactants"],
                r["smiles"]["products"],
                r.get("outcome"),
                r.get("yield_raw"),
                r.get("yield_scope"),
                r.get("selectivity"),
                _conditions(r),
                _refs(r),
                [v["id"] for v in r["si_candidates"]],
                r["all_centers_exact"],
                r.get("mass"),
                r["stereo_pass2"],
                r["issues"],
            )
            for part in r["products"]:
                for a, b in zip(part["assays"], part["mass_replay"], strict=True):
                    t.row(
                        "质量复算",
                        pid,
                        r["id"],
                        part["slot"],
                        part.get("label"),
                        a.get("adduct"),
                        a.get("observed_mz"),
                        b.get("calc_mz"),
                        b.get("delta_ppm"),
                        b["status"],
                        a.get("evidence"),
                    )
        for eid, e in xs.items():
            t.row(
                "SI 实验候选",
                pid,
                eid,
                e["doc_id"],
                e["page"],
                e["kind"],
                e["labels"],
                e["title"],
                [c["raw"] for c in e["candidates"]],
                e["procedure_refs"],
                links.get(eid),
                next(iter(e["refs"]), None),
            )
            if eid not in links:
                t.row(
                    "差异复核",
                    pid,
                    "SI_UNLINKED",
                    None,
                    None,
                    eid,
                    [c["raw"] for c in e["candidates"] if c["field"] == "yield_raw"],
                    e["page"],
                    "查底物合成、优化、对照和表征归属。标题本身不证明存在独立实验。",
                )
        for g in obj["indexes"]["procedures"]:
            text = "".join(
                reading.quote(si, spans[v]) for v in g["refs"] if spans[v]["kind"] == "procedure"
            )
            t.row(
                "通法",
                pid,
                g["id"],
                g["doc_id"],
                g["page"],
                g["see_main"],
                text,
                next(iter(g["refs"]), None),
            )
    return actions


def export(root, report, queue):
    import xlsxwriter

    name = "ChemEx-review-" + sha256_json([report["snapshot"], report["items"]])[:12] + ".xlsx"
    target = root / name
    with tempfile.NamedTemporaryFile(dir=root, suffix=".xlsx", delete=False) as f:
        stage = f.name
    try:
        with xlsxwriter.Workbook(stage, dict(strings_to_formulas=False, strings_to_urls=False)) as book:
            board = book.add_worksheet("阅读说明")
            board.hide_gridlines(2)
            board.set_column("A:A", 28)
            board.set_column("B:B", 18)
            board.set_column("C:C", 83)
            board.set_row(0, 40)
            board.merge_range(
                "A1:C1",
                "ChemEx  ·  文献补件与实验核对     /     仅供审核",
                book.add_format(
                    dict(font_size=18, bold=True, font_color="white", bg_color="#16394E", valign="vcenter")
                ),
            )
            t = Tables(book)
            _sheets(t)
            actions = _populate(t, root, report, queue)
            t.finish()
            m = report["totals"]
            overview = [
                ("论文", report["papers"], "按原始编号保留。文献和各数据页均可筛选。"),
                (
                    "仅导航",
                    report["registrations"].get("navigation_only", 0),
                    "未匹配正式实验清单和文档哈希。由 LitScout 核实登记后再提交。",
                ),
                (
                    "SI 优先",
                    report["routes"].get("si_first", 0),
                    "先看 SI 实验候选和通法，再对照正文图表。",
                ),
                ("待找 SI", actions["FIND_SI"], "缺失、链接失败和确认无 SI 分开记录。"),
                ("需看扫描页", actions["CHECK_SCAN"], "已有附件但文本层不足。转读正文并查原图。"),
                ("历史记录", m["base_rows"], "含反应、背景步骤与正文提及。不能直接当作独立成功反应数。"),
                ("宿主草稿", m["host_rows"], "与历史记录可能重叠。不得相加。每个实验总收率只记录一次。"),
                ("未关联 SI 候选", m["unlinked_si"], "按篇、按标签定位。未关联项目需回看原文。"),
                (
                    "收率待核历史行",
                    m["differing_yields"],
                    "关联为核对线索。相同产物的条件变化和不同收率需分别确认。",
                ),
                ("结构尚缺", m["incomplete"], "有产物记录但端点未齐。检查正文定位、母核和取代位置。"),
                ("历史行二查", m["pass2"], "检查手性、结构冲突、质量与多产物。各类缺口可重叠。"),
                ("人审入口", "8765", "本工作簿无签字权限。仅人工确认后可进入发布流程。"),
                ("基线快照", "SHA-256", report["snapshot"]),
            ]
            for i, row in enumerate(overview, 2):
                board.set_row(i, 31)
                board.write_row(i, 0, row, t.colors[i % 2])
        os.replace(stage, target)
    finally:
        if os.path.exists(stage):
            os.unlink(stage)
    return name
