"""Match compound-specific names and masses in a bounded heading. Store original offsets."""

from __future__ import annotations
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import shutil, re, unicodedata
from chemex.tools import corpus_identity as ci, hrms, tool_cli
from chemex.tools.util import read_json, write_json_atomic
from chemex.tools.corpus_index import lookup
from .sources import label, structure, SIDES, require

LABEL = r"(?:(?:cis|trans|endo|exo|ent|rac)-)?\d{1,3}[a-zA-Z]{0,4}['′]?"
END = re.compile(r"(?:\((" + LABEL + r")\)|\b(\d{1,3}[a-z]{1,3})(?=[.:]\s))")
NAME = re.compile(
    r"(?<![\w-])((?:(?:(?:di|tri)?(?:methyl|ethyl|butyl|benzyl|propyl|tert-butyl|isopropyl|allyl|phenyl)|tert-butyl|t-butyl) )?[\w±α-ω+\[\](),′'\-]{9,270})\s*$",
    re.I,
)
CHEM = re.compile(
    r"ethyl|propyl|zyl|yne|yl|oxaz|oxy|ylidene|azine|trone|trile|phen|benz|cyclo|imine|amid|acid|anone|enone|oxide|thio|azid|butan|ster|dihydro|fluoro|acetate|enol|pyran|pyrrol|spiro|nitro|azabic|anate|azep|amine",
    re.I,
)


def norm(v):
    return unicodedata.normalize("NFKC", v).translate(str.maketrans("−‐–‑’′", "----''")).strip()


def identifier(v):
    t = norm(v)
    if re.fullmatch(r"\(" + LABEL + r"\)", t):
        return t[1:-1]
    m = re.fullmatch(
        r"(?:cycloadduct|adduct|isoxazolidine|isoxazoline|oxime|compound|nitrone(?: intermediate)?|diene|product|alkene)\s+\(?("
        + LABEL
        + r")\)?",
        t,
        re.I,
    )
    return m[1] if m else t


# The PDF text layer can insert a space inside a chemical stem. Only restore a
# split if the exact joined stem is in this list. Never remove all heading spaces.
_STEMS = (
    "isoxazolidin",
    "isoxazolin",
    "isoxazol",
    "oxazolidin",
    "pyrrolidin",
    "piperidin",
    "carboxylate",
    "carboxamide",
    "methoxyphenyl",
    "phenyl",
    "trifluoromethyl",
    "cyclopropyl",
    "cyclohexyl",
    "dihydroisoxazol",
)
_SPLIT_STEM = re.compile(
    "|".join(s[:i] + r"\s+" + s[i:] for s in _STEMS for i in range(1, len(s))), re.I
)


def tidy(s):
    s = re.sub(r"(?<=-)\s+(?=[A-Za-z\[\(0-9])", "", norm(s))
    s = _SPLIT_STEM.sub(lambda m: "".join(m[0].split()), s)
    return re.sub(r"^\([+±-]\)-", "", s)


def name_candidates(page):
    if page["mode"] != "pdf":
        return
    body = page["body"]
    markers = list(END.finditer(body))
    for i, m in enumerate(markers):
        lbl = m[1] or m[2]
        raw = body[max(0, m.start() - 300) : m.start()].rstrip()
        prefix = tidy(raw)
        got = NAME.search(prefix)
        if not got:
            continue
        name = got[1]
        if not CHEM.search(name) or any(name.count(a) != name.count(b) for a, b in ("()", "[]")):
            continue
        if re.match(r"^(?:[a-zA-Z]{1,4}\s)?(?:iso)?oxazolidines?$", name, re.I):
            continue
        # Save the literal page interval before applying line-break normalization.
        pos = max(0, len(raw) - len(name))
        while pos and len(tidy(raw[pos:])) < len(name):
            pos -= 1
        start = max(0, m.start() - 300) + pos
        row = dict(
            label=lbl,
            name=name,
            doc=page["doc"],
            page=int(page["page"]),
            sha256=page["digest"],
            offset=m.start(),
            name_start=start,
            raw_name=body[start : m.start()].strip(),
            kind="heading",
        )
        stop = min(m.end() + 2600, markers[i + 1].start() if i + 1 < len(markers) else len(body))
        part = body[m.end() : stop]
        assays = list(ci.ASSAY.finditer(part))
        if len(assays) == 1 and len(re.findall(r"\bHR[ -]?MS\b", part, re.I)) == 1:
            clause = assays[0][0]
            found = hrms._scan_hrms(
                hrms._normalise_text(re.sub("^HR[ -]MS", "HRMS", clause, flags=re.I)),
                0.001,
                5,
                "ppm",
            )
            if len(found) == 1:
                a = found[0]
                row.update(
                    mass_offset=m.end() + assays[0].start(),
                    mass_evidence=clause,
                    formula=a["formula"],
                    adduct=a["ion_type"] if a["adduct_known"] else None,
                    found=a["found"],
                    calcd=a["calcd"],
                )
        yield row


def names_for_paper(src, p, plan, extra):
    pid = p["paper_id"]
    pages = {(r["doc"], int(r["page"])): r for r in lookup(src, pid)}
    out = {}
    for page in pages.values():
        for x in name_candidates(page):
            out[(x["doc"], x["page"], x["offset"], x["name"])] = x
    for i in extra:
        if i["type"] != "name":
            continue
        pg = pages[i["doc_id"], i["page"]]
        start = pg["body"].find(i["name"], i["offset"])
        if start == -1 or not CHEM.search(i["name"]):
            continue
        name = tidy(i["name"])
        off = start + len(i["name"])
        if any(
            v["page"] == i["page"]
            and v["doc"] == pg["doc"]
            and v["name"] == name
            and v["label"] == i["label"]
            for v in out.values()
        ):
            continue
        out[(pg["doc"], i["page"], off, name)] = dict(
            label=i["label"],
            name=name,
            raw_name=i["name"],
            doc=pg["doc"],
            page=i["page"],
            name_start=start,
            offset=off,
            sha256=pg["digest"],
            kind="context_heading",
        )
    for item in plan["items"]:
        for side in SIDES:
            for v in item[side]:
                raw = label(v)
                if (
                    isinstance(v, dict)
                    or len(raw) < 5
                    or not CHEM.search(raw)
                    or len(raw) > 170
                    or re.fullmatch(LABEL, raw)
                ):
                    continue
                for ref in item.get("evidence", []):
                    pg = pages[ref["doc_id"], ref["page"]]
                    quote = ref.get("quote") or ""
                    pos = pg["body"].find(quote)
                    if pos < 0 or raw not in quote:
                        continue
                    start = pos + quote.index(raw)
                    name = tidy(raw)
                    out[(pg["doc"], ref["page"], start, raw)] = dict(
                        label=raw,
                        name=name,
                        raw_name=raw,
                        doc=pg["doc"],
                        page=ref["page"],
                        name_start=start,
                        offset=start,
                        sha256=pg["digest"],
                        kind="literal_reagent",
                    )
                    break
    return list(out.values())


def inventory(src, dest, papers, plans, extra, jar, workers):
    import subprocess

    with ThreadPoolExecutor(max_workers=workers) as pool:
        pending = {
            p["paper_id"]: pool.submit(
                names_for_paper, src, p, plans[p["paper_id"]], extra.get(p["paper_id"], [])
            )
            for p in papers
        }
        records = {k: v.result() for k, v in pending.items()}
    prev = src / "identity.json"
    if prev.exists():
        for v in read_json(prev)["records"]:
            pid = v["paper"]
            if pid not in records:
                continue
            if not any(
                (x["name"], x["doc"], x["page"], x["offset"])
                == (v["name"], v["doc"], v["page"], v["offset"])
                for x in records[pid]
            ):
                records[pid].append(
                    dict(
                        {
                            k: v[k]
                            for k in (
                                "label",
                                "name",
                                "doc",
                                "page",
                                "offset",
                                "sha256",
                                "mass_offset",
                                "mass_evidence",
                                "formula",
                                "adduct",
                                "found",
                                "calcd",
                            )
                            if k in v
                        },
                        kind="prior_heading",
                    )
                )
    names = sorted({v["name"] for rows in records.values() for v in rows})
    (dest / "opsin").mkdir(exist_ok=True, parents=True)
    for f in (src / "opsin").glob("*.json"):
        target = dest / "opsin" / f.name
        if not target.exists():
            shutil.copyfile(f, target)
    chunks = [names[i : i + 600] for i in range(0, len(names), 600)]
    with ThreadPoolExecutor(max_workers=min(4, workers)) as pool:
        jobs = [pool.submit(ci.parse_names, dest, c, jar) for c in chunks]
        values = {}
        hits = 0
        for j in jobs:
            chunk, n = j.result()
            values.update(chunk)
            hits += n
    stats = dict(requests=len(names), hits=hits, parsed=sum(map(bool, values.values())))
    for rows in records.values():
        for v in rows:
            v["opsin"] = structure(values.get(v["name"]))
    return records, stats


def mass_check(sm, a):
    if not sm or not a.get("adduct") or not a.get("observed_mz"):
        return {"status": "UNBOUND"}
    try:
        v = tool_cli._check_hrms_one(
            sm,
            a["observed_mz"],
            a["adduct"],
            a.get("observed_formula"),
            5,
            True,
            calcd_mz=a.get("calcd_mz"),
        )
    except (tool_cli.CliError, ValueError, TypeError):
        return {"status": "UNBOUND"}
    return {
        k: v.get(k)
        for k in (
            "status",
            "calc_formula",
            "delta_ppm",
            "calcd_delta_ppm",
            "isotope_peak",
            "formula_match",
            "calc_mz",
        )
    }
