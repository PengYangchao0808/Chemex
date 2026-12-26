"""Offline navigation and source checks. Only the host interprets the excerpts."""
import re
from collections import Counter
from chemex.tools import corpus_evidence as evidence

ANCHOR = re.compile(
    r"(?<![\w.])(?:\(?[±+−-]\)?-?|cis-|trans-|endo-|exo-|ent-|rac-)?\d{1,3}[a-zA-Z]{0,4}['′]?(?![\w%]|\.\d)"
)
EVENT = re.compile(
    r"gave|yielded|afforded|furnished|obtained|converted|treated|underwent|provided|isolated|formation of|to give|synthesis of|corresponding|prepared|oxidation|reduction|resulted",
    re.I,
)
PRIVATE = re.compile(
    r"(?i)(?:downloaded (?:by|via|from)|access provided by|licensed to|copyrighted material|subscription access)[^\n]{0,185}|[\w.+-]+@[\w.-]+|https?://\S+"
)


def segments(pages):
    chosen = []
    for r in pages:
        body = r["body"]
        for j in range(0, len(body), 510):
            t = body[j : j + 690]
            if len(ANCHOR.findall(t)) < 2 or len(t) < 85:
                continue
            events = len(EVENT.findall(t))
            if not events:
                continue
            score = 3 * min(4, events) + min(t.count("%"), 3) * 2 + bool(evidence.TARGET.search(t)) * 4
            if len(re.findall(r"\b(?:J\.|Chem\.|Lett\.|Org\.)", t)) >= 5:
                continue
            if score < 7:
                continue
            chosen.append((score, r["doc"], int(r["page"]), j, PRIVATE.sub(" ", t)))
    selected = []
    counts = Counter()
    for _, doc, pg, offset, t in sorted(chosen, key=lambda v: -v[0]):
        if counts[doc, pg] >= 3:
            continue
        selected.append((doc, pg, offset, t))
        counts[doc, pg] += 1
        if len(selected) >= 24:
            break
    return sorted(selected)


def validate(response, clips, pages):
    for typ in ["names", "steps"]:
        for row in response[typ]:
            if (
                not isinstance(row, list)
                or len(row) != (3 if typ == "names" else 7)
                or type(row[0]) != int
                or not 0 <= row[0] < len(clips)
                or not all(isinstance(v, str) for v in row[1:])
            ):
                continue
            doc, pg, offset, t = clips[row[0]]
            source = pages[doc, pg]
            # A redaction or a failed quote check cannot be repaired by approximate matching.
            if t != source["body"][offset : offset + len(t)]:
                continue
            base = dict(
                doc_id=doc, page=pg, offset=offset, source=response["key"], digest=source["digest"]
            )
            if typ == "names":
                _, lbl, name = row
                if not ANCHOR.fullmatch(lbl) or not 6 <= len(name) <= 270 or name not in t:
                    continue
                near = t[t.index(name) + len(name) : t.index(name) + len(name) + len(lbl) + 9]
                if not re.match(r"^[,.:\s(\[]*" + re.escape(lbl) + r"(?![\w′'])", near):
                    continue
                yield dict(base, type="name", label=lbl, name=name)
            else:
                _, a, b, y, c, kind, scope = row
                left, right = ([s.strip() for s in x.split("|")] for x in [a, b])
                if set(left) & set(right) or not all(
                    ANCHOR.fullmatch(v) and evidence._contained(v, t) for v in left + right
                ):
                    continue
                if kind not in {"target", "upstream", "downstream", "other"} or scope not in {
                    "combined",
                    "sequence",
                    "unknown",
                    "single",
                }:
                    continue
                if y and (
                    y not in t
                    or not re.fullmatch(r"[<>~]?\d{1,3}(?:\.\d+)?\s*%", y)
                    or re.search(re.escape(y) + r"\s*(?:ee|de|mol|conversion|dr)", t, re.I)
                ):
                    y = ""
                if c not in t or len(c) > 180:
                    c = ""
                yield dict(
                    base,
                    type="step",
                    reactants=left,
                    products=right,
                    yield_raw=y or None,
                    conditions=c,
                    kind=kind,
                    scope=scope,
                )


