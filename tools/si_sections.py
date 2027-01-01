"""Lossless SI navigation. Offsets refer to unnormalised PDF page text, never to a reflow."""

from __future__ import annotations
from collections import defaultdict
import re
from chemex.tools.util import compact_ws

DASH = str.maketrans("′’−‐‑–—", "''-----")
PREFIX = r"(?:(?:cis|trans|exo|endo|ent|rac|syn|anti|\([+±-]\))-)*"
LABEL = PREFIX + r"S?\d{1,3}[a-zA-Z]{0,4}'*(?:[.·](?:HCl|HBr|TFA))?"
LABELS = rf"{LABEL}(?:\s*(?:and|[,&/+])\s*{LABEL})*"
HEADING = re.compile(
    rf"\((?P<ids>{LABELS})\)\s*[:.]?\s*(?:$|:|(?i:following|according|to a|a solution|using)\b)"
)
EXTRA = re.compile(rf"(?<![\w'-])({LABEL})\s*\((R\d*\s*=\s*[^)]{{1,40}})\)")
TABLE = re.compile(
    r"\b(?:Table\s*|T)(S?\d+)\s*(?:[,;:]?\s*entry\s*|-)\s*0*(\d+[a-z]?)\s*(\[[a-z0-9]+\])?", re.I
)
SCHEME = re.compile(r"\bScheme\s*(S?\d+)\s*[,;:]?\s*(product|starting material)?", re.I)
GP = re.compile(r"(?i:\b(?:general\s+(?:procedure|method)|GP))\s*([A-Z]\d?|\d{1,2})\b")
ACTION = re.compile(
    r"\b(?:stirred|added|yield(?:ed)?|afforded|obtained|furnished|solution|heated|cooled|gave|isolated|no reaction|trace|failed|n\.r\.|mmol|equiv|following|according)\b",
    re.I,
)
STEREO = re.compile(
    r"\b(?:ee|er|dr|NOESY|ROESY|NOE|NOEs|absolute configuration|relative configuration|enantiomer\w*|diastereo\w*|Mosher|X-ray|Flack|CCDC|HPLC|chiral\w*)\b|\[α\]",
    re.I,
)
MASS = re.compile(r"\bfound\s*[:,=]?\s*(\d+\.\d+)", re.I)
OBSERVED = re.compile(
    r"(?P<ee>[<>≥≤−+-]?\s*\d+(?:\.\d+)?\s*%\s*e\.?e\.?)"
    r"|(?P<ratio>\b(?:dr|er|d\.r\.|e\.r\.)\s*[:=]?\s*[<>]?\d+(?:\.\d+)?\s*:\s*\d+(?:\.\d+)?)"
    r"|(?P<yield_raw>(?:yield\s*[:=]?\s*)?[<>≥≤]?\s*\d+(?:\.\d+)?\s*%(?:\s*(?:isolated )?yield)?)(?!\s*(?:ee|de|purity|conversion))"
    r"|(?P<outcome>\b(?:no reaction|trace|not formed|complex mixture)\b|\bn\.r\.)",
    re.I,
)
HIDE = {"nmr", "spectra", "hrms", "coordinates", "metadata", "hplc_data", "references", "ir", "xray"}
SECTION = re.compile(
    r"(?im)^[ \t]*(?:\d+[.)]\s*)?(?:(?P<toc>table of contents)|(?P<general>general information)"
    r"|(?P<procedure>general (?:procedure|method))|(?P<preparation>(?:synthesis|preparation) of (?:the )?starting materials?)"
    r"|(?P<optimization>optimi[zs]ation)|(?P<control>control experiments?)|(?P<experimental>experimental procedures?)"
    r"|(?P<characterization>characteri[sz]ation (?:data|of))|(?P<references>references)"
    r"|(?P<coordinates>computational (?:details|information)|cartesian coordinates|DFT calculations)"
    r"|(?P<xray>crystal data|X-ray (?:structure|crystallographic))|(?P<hplc_data>copies of HPLC|HPLC (?:traces?|charts?))"
    r"|(?P<spectra>copies of .*?NMR|NMR spectra))\b"
)
CUT = re.compile(
    r"(?im)(?P<nmr>\b(?:1\s*H|13\s*C|19\s*F|31\s*P)\s*(?:\{[^}]{1,12}\})?\s*NMR\b)"
    r"|(?P<hrms>\b(?:HR[- ]?MS|HR[- ]?ESI[- ]?MS)\b)|(?P<ir>\bIR\s*(?=\(|:))"
    r"|(?P<stereo>\b(?:NOESY|ROESY|NOE observed|HPLC (?:trace|chromatogram) for|absolute configuration|relative configuration)\b)"
    r"|(?P<experiment>\b(?:[<>]?\d+(?:\.\d+)?\s*%\s*(?:ee|dr|(?:isolated )?yield)|yield\s*[:=]|to a (?:solution|mixture)|the reaction mixture|following (?:the )?general procedure)\b)"
)
COORD = re.compile(r"(?m)^\s*[A-Z][a-z]?\s+[-+]?\d+\.\d+\s+[-+]?\d+\.\d+\s+[-+]?\d+\.\d+")
NOISE = re.compile(r"^(?:Downloaded from |S?\d{1,4}$|©|Electronic Supplementary Material)", re.I)


def clean(s):
    return compact_ws(s.translate(DASH))


def table_key(match):
    return (
        f"T{match[1].upper()}-{int(re.match('[0-9]+', match[2])[0]):02d}"
        + match[2].lstrip("0123456789").lower()
        + (match[3] or "")
    )


def heading(text):
    """Preserve qualifiers. A multi-label heading is never an individual mass assignment."""
    v = clean(text)
    if len(v) > 400 or re.search(r"\.{3,}|\b(?:NMR|MHz|ppm|Hz)\b", v):
        return []
    if m := EXTRA.search(v):
        return [m[1] + " (" + m[2] + ")"]
    if m := HEADING.search(v):
        pre = v[: m.start()]
        # Crystallographic standard uncertainties, atom names and numeric peak labels.
        if m["ids"].isdigit() and re.search(r"(?:\d|[A-Z][a-z]?)$", pre):
            return []
        if re.search(r"\b(?:stirred|for|heated|time|procedure)\s*$", pre, re.I):
            return []
        # A workup sentence can finish with the product label. Retain its yield
        # and analytical data in the preceding experiment, even after line wrapping.
        if re.search(r"\b(?:was obtained|was isolated|afforded|furnished|yielded|gave)\b", pre, re.I):
            return []
        prefix = re.search(r"((?:cis|trans|exo|endo|rac|ent|syn|anti|\([+±-]\))-)\s*$", pre)
        return [(prefix[1] if prefix else "") + k for k in re.findall(LABEL, m["ids"])]
    m = re.fullmatch(
        rf"(?i:(?:preparation|synthesis|characterization) of|compound|product)\s+(?:.*?\s)?({LABEL})[.:]?", v
    )
    return [m[1]] if m else []


def anchors(text):
    """Map headings to starts, allowing Table and Entry to wrap over lines."""
    starts = {}
    for m in re.finditer(r"[^\n]+", text):
        line = m[0]
        if labs := heading(line):
            starts[m.start()] = ("characterization", labs, clean(line))
        sec = SECTION.match(line)
        if sec and not re.search(r"\.{3,}|…", line):
            starts[m.start()] = (sec.lastgroup, [], clean(line))
    for m in list(TABLE.finditer(text.translate(DASH))) + list(SCHEME.finditer(text)):
        i = text.rfind("\n", 0, m.start()) + 1
        if re.search(r"(?i)\b(?:see|shown in|listed in|according to)\s*$", text[i : m.start()]):
            continue
        if i and (len(text[i : m.start()].strip()) < 12 or text[i : m.start()].strip().startswith("(")):
            prev = text.rfind("\n", 0, i - 1) + 1
            if re.search(
                r"(?i)cycloaddition|synthesis|preparation|using|starting material|reduction", text[prev:i]
            ):
                i = prev
        title = clean(text[i : text.find("\n", m.end()) if "\n" in text[m.end() :] else len(text)])
        if re.search(r"\.{4,}", title):
            continue
        lab = table_key(m) if m.re is TABLE else "Scheme " + m[1]
        role = re.search(
            "starting material|substrate preparation", clean(text[m.start() : m.end() + 32]), re.I
        )
        starts[i] = ("preparation" if role else "experiment", [lab], title)
    return starts


def partition(doc, pages):
    """Every character belongs to exactly one span. Keep the original pages separately."""
    blocks, groups = [], []
    state = "general"
    group = None
    signal = 0
    for page, text in enumerate(pages, 1):
        spans = []
        starts = anchors(text)
        if len(COORD.findall(text)) >= 3 and not ACTION.search(text):
            state = "coordinates"
        if len(re.findall(r"\d\(\d+\)", text)) > 8 and not ACTION.search(text):
            state = "xray"
        for line in re.finditer(r"[^\n]*\n|[^\n]+$", text):
            raw = line[0]
            pos = line.start()
            if pos in starts and not (
                state in {"coordinates", "xray", "spectra", "hplc_data"}
                and starts[pos][0] == "characterization"
                and not ACTION.search(text)
            ):
                state, labs, title = starts[pos]
                group = None
                if labs or state == "procedure":
                    group = dict(doc_id=doc, page=page, title=title, kind=state, labels=labs, refs=[])
                    groups.append(group)
            meta = not raw.strip() or NOISE.match(raw.strip())
            if re.match(r"(?i)^\s*(?:1H|13C|19F)[ -]NMR\s+(?:spectr\w*|of)\b", raw):
                state = "spectra"
                group = None
            if meta or re.search(r"\.{4,}|…{2,}", raw):
                splits = [(0, "metadata" if meta else "toc")]
            else:
                if state in HIDE and ACTION.search(raw) and not re.search(r"\b(?:MHz|NMR|HRMS)\b", raw):
                    state = "experiment"
                if state in {"nmr", "ir", "hrms"} and STEREO.search(raw):
                    state = "stereo"
                if state == "stereo" and re.match(r"^\s*(?:Index|Ret\. Time)", raw):
                    state = "hplc_data"
                splits = [(0, state)]
                if state not in {"coordinates", "spectra", "references", "hplc_data"}:
                    for cut in CUT.finditer(raw):
                        if cut.lastgroup == "experiment" and state not in HIDE:
                            continue
                        state = cut.lastgroup
                        splits.append((cut.start(), state))
                if ACTION.search(raw) and len(raw.strip()) >= 15:
                    signal += 1
            for j, (at, kind) in enumerate(splits):
                end = pos + (splits[j + 1][0] if j + 1 < len(splits) else len(raw))
                at += pos
                if end <= at:
                    continue
                if spans and spans[-1]["kind"] == kind and pos not in starts and spans[-1]["end"] == at:
                    spans[-1]["end"] = end
                    continue
                ref = f"{doc}:{page}:{at}"
                spans.append(dict(ref=ref, doc_id=doc, page=page, start=at, end=end, kind=kind))
                if group is not None and kind != "metadata":
                    group["refs"].append(ref)
        blocks.extend(spans)
    return blocks, groups, signal


def observations(g, quotes, kinds):
    for ref in g["refs"]:
        if kinds[ref] in HIDE:
            continue
        text = quotes[ref]
        for match in OBSERVED.finditer(text):
            value = match[0].strip()
            if match.lastgroup == "yield_raw" and not re.search("yield", value, re.I):
                # An unqualified percentage might be a loading, concentration or conversion.
                if not re.search(
                    r"\b(?:afforded|obtained|yielded|gave|furnished)\b",
                    text[max(0, match.start() - 160) : match.start()],
                    re.I,
                ):
                    continue
            yield dict(field=match.lastgroup, raw=value, ref=ref)


def indexes(groups, quotes, kinds):
    """Index occurrences, not chemical identities. No GP inference from proximity."""
    compounds, procedures, experiments = [], [], []
    by_name = defaultdict(list)
    for g in groups:
        if g["kind"] != "procedure":
            continue
        pid = f"GP{len(procedures) + 1:03}"
        body = " ".join(quotes[r] for r in g["refs"])
        link = GP.search(g["title"])
        if link:
            by_name[g["doc_id"], link[1]].append(pid)
        gaps = (
            [v for v in ("temperature", "time") if re.search(r"\b" + v + r"\b", body, re.I)]
            if re.search("main (text|article)|see (the )?paper", body, re.I)
            else []
        )
        procedures.append(dict(id=pid, **g, see_main=gaps))
    for g in groups:
        if not g["labels"]:
            continue
        ids = []
        for label in g["labels"]:
            if label.startswith(("Scheme ", "T")):
                continue
            cid = f"C{len(compounds) + 1:04}"
            compounds.append(
                dict(
                    id=cid,
                    label=label,
                    doc_id=g["doc_id"],
                    page=g["page"],
                    heading=g["title"],
                    ref=g["refs"][0],
                    role="unassigned",
                )
            )
            ids.append(cid)
        body = " ".join(quotes[r] for r in g["refs"])
        gp = sorted({p for m in GP.finditer(body) for p in by_name[g["doc_id"], m[1]]})
        experiments.append(
            dict(
                id=f"E{len(experiments) + 1:04}",
                **g,
                compound_refs=ids,
                procedure_refs=gp,
                shared_heading=len(ids) > 1,
                candidates=list(observations(g, quotes, kinds)),
            )
        )
    return dict(compounds=compounds, procedures=procedures, experiments=experiments)
