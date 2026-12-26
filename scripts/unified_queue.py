"""Select review windows in the same paper. Never update participant, arrow or evidence tables."""

from __future__ import annotations
from collections import defaultdict
from pathlib import Path
import argparse, json, re


def tokens(text):
    return set(
        re.findall(
            r"(?<![A-Za-z0-9])(?:cis-|trans-|exo-|endo-|rac-|ent-)?\d{1,3}[a-zA-Z]{0,4}['′]?(?![A-Za-z0-9])",
            text or "",
        )
    )


def window(g, r, by_page, dims):
    refs = {(e["doc_id"], e["page"]) for e in r["evidence"]}
    labels = {
        k: set().union(*(tokens(a["label"]) for a in r[k])) for k in ("reactants", "products")
    }
    main = {d["doc_id"] for d in g["paper"]["documents"] if d["doc_type"] == "main"}
    ranked = {}
    for p in g["inventory"]:
        doc, page = key = p["doc_id"], p["page"]
        if key not in by_page or (doc not in main and key not in refs):
            continue
        w, h = dims[key]
        # Group neighboring printed structures along a horizontal band. Keep
        # arrows, captions and nearby labels visible when rendering the band.
        if w < 20 or h < 20:
            continue
        boxes = by_page[key]
        for i in boxes:
            a, b, c, d = i["bbox"]
            mid = (b + d) / 2
            if not 0 < mid < h:
                continue
            cluster = [
                v
                for v in boxes
                if abs((v["bbox"][1] + v["bbox"][3]) / 2 - mid) < min(105, 0.145 * h)
            ]
            found = set().union(*(tokens(v["label"]) for v in cluster))
            left = sorted(found & labels["reactants"])
            right = sorted(found & labels["products"])
            agree = int(bool(left)) + int(bool(right))
            h1 = min(max(210, d - b + 115), h * 0.43)
            top = min(max(0, mid - 0.48 * h1), h - h1)
            box = [max(0, w * 0.025), top, w * 0.975, top + h1]
            why = []
            if right:
                why.append("产物编号候选 " + " ".join(right))
            if left:
                why.append("投料编号候选 " + " ".join(left))
            if key in refs:
                why.append("证据同页")
            if not why:
                why.append("同篇图表导航")
            priority = (
                4 * int(bool(right))
                + 2 * int(bool(left))
                + 3 * int(key in refs)
                + int(doc in main),
                int(agree > 0),
                min(6, len(cluster)),
                bool(p["headings"]),
                i["confidence"],
                -page,
            )
            packed = dict(
                doc=doc,
                page=page,
                bbox=[round(t, 2) for t in box],
                sha256=p["sha256"],
                why=why,
                headings=p["headings"],
                drawing=i["visual_id"],
            )
            ranked[i["visual_id"]] = (priority, packed)
    picked = []
    for score, item in sorted(ranked.values(), key=lambda x: x[0], reverse=True):
        if picked and (
            item["why"] == ["同篇图表导航"]
            or any(
                x["doc"] == item["doc"]
                and x["page"] == item["page"]
                and abs(x["bbox"][1] - item["bbox"][1]) < 95
                for x in picked
            )
        ):
            continue
        picked.append(item)
        if len(picked) == 2:
            break
    return picked


def tasks(graphs, scope):
    import pymupdf
    import hashlib

    pdfs = {d["doc_id"]: d for p in scope for d in p["docs"]}
    out = {}
    for g in graphs:
        rows = [r for r in g["rows"] if not any(e["anchor"] == "bbox" for e in r["evidence"])]
        if not rows:
            continue
        by_page = defaultdict(list)
        for v in g["images"]:
            by_page[v["doc_id"], v["page"]].append(v)
        dims = {}
        for d in g["paper"]["documents"]:
            doc = d["doc_id"]
            path = Path(pdfs[doc]["pdf_path"])
            if hashlib.sha256(path.read_bytes()).hexdigest() != d["sha256"]:
                raise ValueError("wrong document " + doc)
            with pymupdf.open(path) as pdf:
                for dd, i in by_page:
                    if dd == doc:
                        frame = pdf[i - 1].rect
                        dims[dd, i] = (frame.width, frame.height)
        for r in rows:
            out[r["id_key"]] = window(g, r, by_page, dims)
    return out


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("snapshot", type=Path)
    p.add_argument("scope", type=Path)
    p.add_argument("output", type=Path)
    a = p.parse_args()
    if a.output.resolve().is_relative_to(a.snapshot.resolve()):
        raise ValueError("choose an external location")

    def load(f):
        return json.loads(f.read_text("utf-8"))

    rows = tasks([load(f) for f in sorted((a.snapshot / "papers").glob("*.json"))], load(a.scope))
    data = dict(
        snapshot=load(a.snapshot / "manifest.json")["id"], role="review_navigation_only", rows=rows
    )
    a.output.write_text(json.dumps(data, ensure_ascii=False, indent=2), "utf-8")
    print(
        len(rows),
        sum(bool(v) for v in rows.values()),
        len({(x["doc"], x["page"], tuple(x["bbox"])) for v in rows.values() for x in v}),
    )


if __name__ == "__main__":
    main()
