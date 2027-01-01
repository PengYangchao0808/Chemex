"""Host-provided observations stay distinct until a unique, evidence-backed match exists."""

from __future__ import annotations

import re
from collections import defaultdict
from chemex.engine import host_documents, host_verify, reading, step_tools
from chemex.engine.unified.sources import structure
from chemex.tools.util import sha256_json

# These are ranking hints for a human reader. Never resolve contradictory values here.
MAIN_FIRST = {"connectivity", "reaction", "scaffold", "negative", "footnote"}
IDENTITY = {
    "temperature",
    "time",
    "equiv",
    "solvent",
    "catalyst",
    "ligand",
    "conditions_raw",
    "yield_raw",
    "yield_scope",
    "ee",
    "dr",
    "outcome",
    "reactants",
    "product_cids",
    "products",
    "reactant_cids",
    "ratio",
    "additive",
    "loading",
    "solvent_total",
    "pressure",
    "scale",
}
WEAK = {"products", "product_cids", "reactants", "reactant_cids", "reaction", "yield_scope", "outcome"}


def _fields(row):
    fields = {k: row[k] for k in IDENTITY if k in row}
    fields.update(row.get("fields", {}))
    cond = row.get("conditions", {})
    fields.update(cond if isinstance(cond, dict) else {"conditions_raw": cond})
    return {k: v for k, v in fields.items() if v not in (None, "", "SEE_MAIN")}


def _key(row):
    return row.get("product_cids") or row.get("products") or row.get("labels") or row.get("reaction_id")


_SOLVENT_SYNONYMS = {
    "dcm": "ch2cl2",
    "ch2cl2": "ch2cl2",
    "dichloromethane": "ch2cl2",
    "methylene chloride": "ch2cl2",
    "phme": "toluene",
    "toluene": "toluene",
    "etoac": "etoac",
    "ea": "etoac",
    "ethyl acetate": "etoac",
    "mecn": "ch3cn",
    "ch3cn": "ch3cn",
    "acn": "ch3cn",
    "acetonitrile": "ch3cn",
    "meoh": "meoh",
    "ch3oh": "meoh",
    "methanol": "meoh",
    "etoh": "etoh",
    "c2h5oh": "etoh",
    "ethanol": "etoh",
    "et2o": "et2o",
    "diethyl ether": "et2o",
    "chcl3": "chcl3",
    "chloroform": "chcl3",
    "1,4-dioxane": "dioxane",
    "dioxane": "dioxane",
    "dce": "dce",
    "thf": "thf",
    "dmf": "dmf",
    "dmso": "dmso",
}
_DASH_TRANS = str.maketrans({"\u2010": "-", "\u2011": "-", "\u2012": "-", "\u2013": "-", "\u2014": "-", "\u2212": "-", "\u2103": "°c"})


def _norm_num(text: str) -> str:
    try:
        val = float(text)
    except ValueError:
        return text
    return f"{val:g}" if "." in text else str(int(val)) if val.is_integer() else text


def _comparable(key: str, value):
    """Normalize harmless unit/format/solvent spelling differences for comparison only.

    Raw literal strings are always retained untouched in ``sources`` and ``fields``.
    """
    if isinstance(value, bool) or value is None:
        return value
    if isinstance(value, (int, float)):
        if key in {"equiv", "loading", "temperature", "time"}:
            return _norm_num(str(value))
        return value
    if not isinstance(value, str):
        return value
    s = re.sub(r"\s+", " ", value.strip().translate(_DASH_TRANS)).casefold()
    if key == "temperature":
        if re.fullmatch(r"r\.?\s*t\.?|room\s+temp(?:erature)?|ambient", s):
            return "rt"
        s = re.sub(r"\s*(?:°\s*c|deg\.?\s*c)\b", "c", s)
        s = re.sub(r"\s*-\s*", "-", s)
        s = re.sub(r"-?\d+(?:\.\d+)?", lambda m: _norm_num(m.group(0)), s)
        return s.replace(" ", "")
    if key == "time":
        if s == "overnight":
            return "overnight"
        m = re.fullmatch(r"(\d+(?:\.\d+)?)\s*(h|hr|hrs|hour|hours|min|mins|minute|minutes|d|day|days|s|sec|secs)\.?", s)
        if m:
            unit = m.group(2)
            unit = "h" if unit.startswith("h") else "min" if unit.startswith("min") else "d" if unit.startswith("d") else "s"
            return _norm_num(m.group(1)) + unit
        return s
    if key in {"equiv", "loading"}:
        m = re.fullmatch(r"(\d+(?:\.\d+)?)(?:\s*(?:equiv\.?|eq\.?))?", s)
        if m:
            return _norm_num(m.group(1))
        return s
    if key in {"solvent", "solvent_total"}:
        if "/" in s or ":" in s:
            parts = re.split(r"([/:])", s)
            return "".join(
                p if p in "/:" else _SOLVENT_SYNONYMS.get(p.strip(), p.strip())
                for p in parts
            )
        return _SOLVENT_SYNONYMS.get(s, s)
    if key in {"yield_raw", "ee", "dr", "ratio"}:
        return s.replace(" ", "")
    if key == "conditions_raw":
        return s
    return value


def _conflicts(a, b):
    return sorted(k for k in a.keys() & b.keys() if _comparable(k, a[k]) != _comparable(k, b[k]))


def _combine(a, b, procedures):
    left, right = _fields(a), _fields(b)
    gp = procedures.get(a.get("procedure_id"), {})
    defaults = _fields(gp)
    fields = {}
    for name in sorted(left.keys() | right.keys() | defaults.keys()):
        order = [("si", left), ("main", right), ("procedure", defaults)]
        if name in MAIN_FIRST:
            order[0], order[1] = order[1], order[0]
        if name in {"addition_order", "quantities", "amounts"}:
            order[1], order[2] = order[2], order[1]
        fields[name] = [dict(source=s, value=d[name]) for s, d in order if name in d]
    return fields


def reconcile(args):
    sources = {}
    for side in ("si", "main", "procedures"):
        rows = {}
        for r in args.get(side, []):
            if not r.get("id") or r["id"] in rows:
                raise ValueError("provide a distinct observation id per source")
            rows[r["id"]] = r
        sources[side] = rows
    si, main = sources["si"], sources["main"]
    procedures = sources["procedures"]
    links, reverse = defaultdict(list), defaultdict(list)
    gaps = []
    for i, a in si.items():
        for j, b in main.items():
            shared = a.get("experiment_id") and a["experiment_id"] == b.get("experiment_id")
            if not shared and (not _key(a) or _key(a) != _key(b)):
                continue
            left, right = _fields(a), _fields(b)
            different = _conflicts(left, right)
            defaults = _fields(procedures.get(a.get("procedure_id"), {}))
            # A specific SI measurement overrides its procedure. Otherwise a conflict
            # with the procedure needs review even when the reported yields agree.
            different.extend("procedure." + k for k in _conflicts(defaults, right) if k not in left)
            if a.get("reaction_id") and b.get("reaction_id") and a["reaction_id"] != b["reaction_id"]:
                different.append("reaction_id")
            if a.get("experiment_id") and b.get("experiment_id") and not shared:
                different.append("experiment_id")
            if different:
                gaps.append(dict(si=i, main=j, reason="CHECK_SEPARATE_EXPERIMENTS", fields=different))
                continue
            evidence = all(x.get("evidence") or x.get("refs") for x in (a, b))
            common = (left.keys() & right.keys()) - WEAK
            if not evidence or (not shared and (not common & IDENTITY or a.get("shared_heading"))):
                gaps.append(dict(si=i, main=j, reason="INSUFFICIENT_EVIDENCE"))
                continue
            links[i].append(j)
            reverse[j].append(i)
    pairs = {i: v[0] for i, v in links.items() if len(v) == 1 and len(reverse[v[0]]) == 1}
    for i, choices in links.items():
        if i not in pairs:
            gaps.append(dict(si=i, main=choices, reason="AMBIGUOUS_ASSIGNMENT"))
    structures = defaultdict(dict)
    for compound in args.get("compounds", []):
        if compound.get("smiles"):
            sm = structure(compound["smiles"])
            if not sm:
                raise ValueError("invalid compound structure")
            key = (compound["label"], compound.get("salt_form"))
            structures[key].setdefault(sm, []).append(compound)
    for (label, salt), versions in structures.items():
        if len(versions) > 1:
            gaps.append(dict(reason="RECONCILE_COMPOUND", label=label, salt=salt, versions=versions))
    observations = [(i, pairs.get(i)) for i in si] + [(None, j) for j in main if j not in pairs.values()]
    results = []
    for i, j in observations:
        a, b = si.get(i, {}), main.get(j, {})
        inputs = [row for row in (a, b) if row]
        if a.get("procedure_id") and a["procedure_id"] not in procedures:
            gaps.append(dict(si=i, reason="UNKNOWN_PROCEDURE"))
        products = next((r[k] for r in inputs for k in ("product_cids", "products") if k in r), [])
        if not isinstance(products, list):
            raise ValueError("products must be ordered arrays")
        results.append(
            dict(
                id=sha256_json([args["paper_id"], i, j]),
                si=i,
                main=j,
                state="aligned" if i and j else "si_only" if i else "main_only",
                sources=inputs,
                fields=_combine(a, b, procedures),
                slots=[dict(slot=n, product=p) for n, p in enumerate(products)],
            )
        )
    return results, gaps


def _panel(row, root, docs, workers, drawing):
    """Use existing 4x crop, Ketcher and image caches. Keep missing views explicit."""
    from PIL import Image

    requests = []
    keys = []
    for key in ("main", "si"):
        for ref in row.get(key, []):
            if not ref.get("bbox"):
                continue
            if any(k in ref for k in ("pdf_path", "input")):
                raise ValueError("supply document ID, page and bbox")
            requests.append({k: ref[k] for k in ("doc_id", "page", "bbox")})
            keys.append(key)
    images = {"main": [], "si": [], "ketcher": []}
    errors = []
    payload = dict(crops=requests, limit=500)
    if drawing.get("drawing_path"):
        images["ketcher"].append(drawing["drawing_path"])
    elif drawing.get("error"):
        errors.append(drawing["error"])
    if len(keys) > 500:
        raise ValueError("split large comparison batches")
    response = host_documents._render(payload, root, docs, workers)
    for key, item in zip(keys, response["items"], strict=True):
        if "error" in item:
            errors.append(item["error"])
        else:
            images[key].append(item.get("crop_path") or item["drawing_path"])
    result = dict(views=images, missing=[k for k, v in images.items() if not v], errors=errors)
    if not result["missing"]:

        def join():
            pictures = []
            for key in ("main", "ketcher", "si"):
                with Image.open(images[key][0]) as im:
                    pictures.append(im.convert("RGB"))
            frame = Image.new(
                "RGB", (sum(im.width for im in pictures) + 24, max(im.height for im in pictures)), "white"
            )
            x = 0
            for im in pictures:
                frame.paste(im, (x, (frame.height - im.height) // 2))
                x += im.width + 12
            return frame

        result["panel"], _ = host_documents._image(root, ["stereo-panel-v1", images], join)
    return result


def _new_sites(item, sm, checks, slot):
    """Count only unambiguous mapped sites. An incomplete map is not a zero."""
    if slot >= len(checks) or not checks[slot]["center"]["complete_atom_map"]:
        return None
    before = dict(step_tools._centers(".".join(host_verify._smiles(item["reactants"]))))
    after = dict(step_tools._centers(sm))
    mapping = checks[slot]["center"]["consensus_atom_map"]
    return sum(i not in before and j in after for i, j in mapping)


def stereo(args, root):
    rows = args["items"]
    for item in rows:
        for key in ("products", "product_cids", "reactants"):
            if key in item and not isinstance(item[key], list):
                raise ValueError(f"{key} must be an ordered array")
    workers = min(16, max(1, int(args.get("workers", 4))))
    checked = host_verify.run(
        "verify-batch",
        dict(items=rows, workers=workers, limit=len(rows), compact=False, cache=args.get("cache", True)),
        root,
    )
    cards = {}
    gaps = []
    for n, (item, check) in enumerate(zip(rows, checked["results"], strict=True)):
        if not check.get("ok"):
            gaps.append(dict(id=item.get("id", n), error=check.get("message", "INVALID_ENDPOINT")))
        products = item.get("products") or []
        ids = item.get("product_cids") or []
        if ids and len(products) != len(ids):
            raise ValueError("CID count must match product slots")
        rounds = int(item.get("pass2_round", 0))
        if not 0 <= rounds <= 2:
            raise ValueError("pass2_round must be 0..2")
        flags = set(check.get("pass2_triggers") or [])
        if not check.get("ok"):
            flags.add("INVALID_ENDPOINT")
        if not products and flags:
            gaps.append(dict(id=item.get("id", n), flags=sorted(flags)))
        for slot, p in enumerate(products):
            sm = p.get("smiles") if isinstance(p, dict) else p
            cid = ids[slot] if ids else f"{n}#{slot}"
            key = (cid, sm)
            card = cards.setdefault(
                key,
                dict(
                    cid=cid,
                    smiles=sm,
                    main=[],
                    si=[],
                    slots=[],
                    flags=set(),
                    stereo=step_tools.stereo_completeness_check(sm, stereo_scope=item.get("stereo_scope")),
                ),
            )
            card["flags"].update(flags)
            card["slots"].append(
                dict(
                    id=item.get("id", n),
                    slot=slot,
                    round=rounds,
                    new_centers=_new_sites(item, sm, check.get("checks", []), slot),
                    state="UNRESOLVED" if flags and rounds == 2 else "VISUAL_CHECK",
                )
            )
            for source in ("main", "si"):
                for ref in item.get(source, []):
                    if ref.get("cid", cid) == cid and ref not in card[source]:
                        card[source].append(ref)
    for (cid, _), card in cards.items():
        if sum(k[0] == cid for k in cards) > 1:
            card["flags"].add("RECONCILE_COMPOUND")
            for slot in card["slots"]:
                if slot["round"] == 2:
                    slot["state"] = "UNRESOLVED"
        card["flags"] = sorted(card["flags"])
    selected = [r for r in cards.values() if r["flags"] or args.get("all")]
    if args.get("render", True) and selected:
        docs = {}
        if any(r["main"] or r["si"] for r in selected):
            docs[args["paper_id"]] = reading._documents(args)
        # One Ketcher pool per batch, not a new browser for every compound.
        for start in range(0, len(selected), 500):
            group = selected[start : start + 500]
            payload = dict(structures=[dict(smiles=r["smiles"]) for r in group], limit=500)
            drawings = host_documents._render(payload, root, docs, workers)["items"]
            for card, drawing in zip(group, drawings, strict=True):
                card.update(_panel(card, root, docs, workers, drawing))
    return selected, gaps, checked["handle"]


def run(command, args, root):
    pid = args["paper_id"]
    reading.cache_dir(root)
    info = {}
    if args.get("handle"):
        if set(args) - {"paper_id", "handle", "since", "cursor", "limit", "compact"}:
            raise ValueError("use since, not handle, to recompute with changed observations")
        full = reading.get(root, args["handle"], command, pid)
        gaps = [r for r in full if r.get("type") == "gap"]
        rows = full[len(gaps) :]
    elif command == "reconcile":
        if args.get("si_handle"):
            source = reading.get(root, args["si_handle"], "si", pid)
            overrides = {r["id"]: r for r in args.get("si", [])}
            if len(overrides) != len(args.get("si", [])):
                raise ValueError("duplicate SI observation")
            rows = [dict(row, **overrides.pop(row["id"], {})) for row in source["indexes"]["experiments"]]
            args = dict(args, si=rows + list(overrides.values()))
        rows, gaps = reconcile(args)
    else:
        rows, gaps, info["verification_handle"] = stereo(args, root)
    full = [dict(type="gap", **gap) for gap in gaps] + rows
    handle = reading.put(root, command, pid, full)
    old = reading.get(root, args["since"], command, pid) if args.get("since") else []
    seen = {sha256_json(r) for r in old}
    now = {sha256_json(r) for r in full}
    delta = [r for r in full if sha256_json(r) not in seen]
    if args.get("compact"):
        delta = [{k: v for k, v in r.items() if k not in {"sources", "views"}} for r in delta]
    return dict(
        paper_id=pid,
        proposal_only=True,
        handle=handle,
        unchanged=len(full) - len(delta),
        removed=sorted(seen - now),
        gaps=len(gaps),
        records=len(rows),
        **info,
        **reading.page(delta, args),
    )
