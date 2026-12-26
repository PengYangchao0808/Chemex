"""Read-only clipping and verbatim anchor checks for historical proposals."""
import re,json
from collections import Counter
from chemex.tools.corpus_index import _digest

TARGET = re.compile(
    r"n[iı]tron(?:e|en)|nitril[e ]*[\s\-‐]*oxid|isoxazo(?:lidin|lin|le)|cyclo[ -]?add|dipolar|\[?3\s*\+\s*2\]?",
    re.I,
)
YIELD = re.compile(
    r"\d\s*%|yield|no reaction|no product|trace|failed|afford|gave|furnished|obtained|provided|isolated|\bn\.?r\.?\b",
    re.I,
)
SUBJECT = re.compile(
    r"\b(?:scope|entry|table|scheme|product|cycloadduct|adduct|stereoselect|diastereo|procedure)\b|\d[a-z]\b",
    re.I,
)
def fragments(rows):
    # Keep original substrings for subsequent independent quote verification.
    output = []
    for r in rows:
        txt = r["body"]
        is_si = "-si-" in r["doc"]
        if len(txt) < 40:
            continue
        # Keep table text adjacent. Small overlaps preserve complete chemical names at cuts.
        for pos in range(0, len(txt), 610):
            s = txt[pos : pos + 790].strip()
            target = len(TARGET.findall(s))
            yields = len(YIELD.findall(s))
            subject = len(SUBJECT.findall(s))
            if not (target or (yields and subject)):
                continue
            score = 5 * min(target, 3) + min(yields, 5) * 3 + min(subject, 4)
            if re.search(r"\b(?:yield|entry|table|scope|afforded)\b", s, re.I):
                score += 4
            if re.search(r"\b(?:references|acknowledg|literature cited)\b", s, re.I):
                score -= 12
            if len(re.findall(r"\b(?:J\.|Chem\.|Lett\.|Org\.)", s)) > 7:
                score -= 20
            if re.search(r"\b(?:ppm|NMR|HRMS)\b", s) and not target:
                score -= 7
            if score < 6:
                continue
            output.append(
                dict(
                    doc=r["doc"],
                    page=int(r["page"]),
                    offset=pos,
                    text=s,
                    mode=r["mode"],
                    digest=r["digest"],
                    bbox=json.loads(r["box"]),
                    score=score,
                    si=is_si,
                )
            )
    return output


def select(frags, limit=16, skip=()):
    # Distribute evidence across physical pages before taking secondary passages.
    selected = []
    count = Counter()
    refs = set(skip)
    for remaining in range(limit):
        best = None
        score = -1e9
        for entry in frags:
            k = entry["doc"], entry["page"]
            if (*k, entry["offset"]) in refs:
                continue
            rank = entry["score"] - count[k] * 6 - int(entry["si"]) * 2
            if rank > score:
                best = entry
                score = rank
        if best is None:
            break
        selected.append(best)
        count[best["doc"], best["page"]] += 1
        refs.add((best["doc"], best["page"], best["offset"]))
    return sorted(selected, key=lambda x: (x["doc"], x["page"], x["offset"]))


def _contained(token, s):
    if not token:
        return False
    if not re.search("[a-zA-Z0-9]", token):
        return False
    if re.fullmatch(r"\d+[a-zA-Z]{0,4}['′]?", token):
        return bool(re.search(r"(?<![\w.])" + re.escape(token) + r"(?![\w%′']|\.\d)", s))
    return token in s


def validate(row, entries):
    if not isinstance(row, list) or len(row) != 8:
        raise ValueError("bad_schema")
    i, *fields = row
    if type(i) is not int or i < 0 or i >= len(entries) or not all(isinstance(v, str) for v in fields):
        raise ValueError("bad_anchor")
    left, right, y, cond, sel, outcome, family = [x.strip() for x in fields]
    if outcome not in ("formed", "trace", "not_formed") or family not in ("nitrone", "nitrile_oxide"):
        raise ValueError("bad_kind")
    e = entries[i]
    text = e["text"]
    if not YIELD.search(text) and not TARGET.search(text):
        raise ValueError("no_reaction_context")
    flags = ["TEXT_ONLY", "CHECK_ENTRY_ALIGNMENT"]
    reactants = [x.strip() for x in left.split("|") if len(x) <= 140 and _contained(x.strip(), text)]
    if not _contained(right, text) or len(right) > 145:
        right = ""
    if outcome == "not_formed":
        if not re.search(
            r"no reaction|no (?:desired )?product|fail|did not|not (?:observed|obtained|formed)|\bn\.?\s*r\.?\b|(?<!\d)0\s*%",
            text,
            re.I,
        ):
            raise ValueError("negative_unsubstantiated")
        right = ""
    if outcome == "trace" and not re.search("trace", text, re.I):
        raise ValueError("trace_unsubstantiated")
    if not right and not reactants:
        raise ValueError("no_participant_anchor")
    if outcome == "formed" and not right:
        raise ValueError("missing_product")
    if y:
        ymatch = re.search(
            r"(?<![.\d<>±–−-])" + re.escape(y) + r"(?!\s*(?:ee|de|conversion|conv\b|mol|dr\b))",
            text,
            re.I,
        )
        val = re.fullmatch(r"[<>~≤≥]?\s*(\d{1,3}(?:\.\d+)?)\s*%", y)
        if (
            not ymatch
            or not val
            or float(val[1]) > 100
            or y not in text
            or (outcome != "formed" and float(val[1]) != 0)
        ):
            flags.append("CHECK_YIELD")
            y = ""
        elif re.search(r"(?:over|in|for|across) (?:two|three|\d+) steps|overall yield", text, re.I):
            flags.append("CHECK_SEQUENCE_YIELD")
            y = ""
        elif float(val[1]) == 0 and outcome == "formed":
            raise ValueError("zero_yield_formed")
        elif re.search(
            r"(?:ee|de|dr|conversion|conv\.?|mol)\s*(?:of|[=:])?\s*$",
            text[max(0, ymatch.start() - 18) : ymatch.start()],
            re.I,
        ):
            flags.append("CHECK_YIELD")
            y = ""
    if not y and outcome == "formed" and not reactants and not TARGET.search(text):
        raise ValueError("weak_product_only")
    if (
        cond not in text
        or len(cond) > 180
        or re.search(r"chromatogra|petroleum|elu[ae]nt|silica gel|purifi|^\s*\d+\s*:\s*\d+", cond, re.I)
    ):
        if cond:
            flags.append("CHECK_CONDITIONS")
        cond = ""
    if re.search(r"sarcosine|azomethine ylide", left + " " + cond, re.I):
        raise ValueError("other_dipole")
    if not reactants and outcome != "not_formed":
        flags.append("CHECK_REACTANTS")
    if sel not in text or len(sel) > 100:
        sel = ""
    if e["mode"] == "ocr":
        flags.append("OCR_REQUIRES_VISUAL")
    ref = dict(doc_id=e["doc"], page=e["page"])
    if e["mode"] == "ocr":
        ref["bbox"] = e["bbox"]
    else:
        ref["quote"] = text
    if sel and not re.search(
        r"[:/]|\b(?:ee|de|dr|er|cis|trans|anti|syn|exo|endo|diastereo\w*)\b", sel, re.I
    ):
        sel = ""
    row = dict(
        reactants=reactants,
        products=[right] if right else [],
        yield_raw=y or None,
        conditions={"conditions_raw": cond} if cond else {},
        selectivity=sel or None,
        reaction_type=family + " [3+2] cycloaddition",
        outcome=outcome,
        issues=flags,
        evidence=[ref],
        inference="Text candidate, verify row, reaction center and stereo from original drawing.",
    )
    row["id"] = "txt-" + _digest([e["doc"], e["page"], left, right, y, cond, sel, outcome])[:18]
    return row


