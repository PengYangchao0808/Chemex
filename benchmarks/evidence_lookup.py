"""Offline design probe. Return source candidates only. Never alter any ledger or parsed_raw."""

from __future__ import annotations

import argparse
import json
import re

from chemex import paths
from chemex.engine import recursive, si_index
from chemex.tools import cache, hrms
from chemex.tools.parsers import docling_adapter as da
from chemex.tools.util import read_json, sha256_file, sha256_json, write_json_atomic

PROFILE = "chemex.evidence-probe.v4"
# Intentionally narrow. In particular, 3a, 3aa, 3a' and cis-3a are different keys.
LABEL = r"(?:(?:cis|trans|exo|endo|ent|rac)-)?\d{1,3}[a-z]{0,4}['′]*"
HEADING = rf"\([ \t]*(?P<labels>{LABEL}(?:[ \t]*[&,/][ \t]*{LABEL})*)[ \t]*\)"
BREAK = r"(?im:^[ \t]*(?:general procedure|references|table\s+S?\d+|scheme\s+S?\d+)\b)"
# Require an ion, decimal mass and found token for a candidate without explicit HRMS.
MASS = r"(?i:\bHRMS\b|(?:\(M[+−-]\)|\[M[^\]]{0,16}\][+−-])\s*\d+\.\d+[, ]*\s*found\b)"
TOKEN = re.compile(rf"(?P<break>{BREAK})|{HEADING}|(?P<mass>{MASS})")


def mass_candidates(pages):
    """Use physical pages for both anchors. Never infer individual masses for a shared heading."""
    heading = None
    for page, text in enumerate(pages, 1):
        if heading and page > heading["page"] + 1:
            heading = None
        for match in TOKEN.finditer(text):
            if match["break"]:
                heading = None
            elif match["labels"]:
                if re.search(
                    r"\b(?:time|procedure|stirred|heated|for)\s*$",
                    text[max(0, match.start() - 24) : match.start()],
                    re.I,
                ) and re.fullmatch(r"\d+(?:h|min|s|d)", match["labels"]):
                    continue
                labels = re.split(r"\s*[&,/]\s*", match["labels"])
                heading = {"labels": labels, "page": page, "quote": match[0]}
            elif heading:
                start = match.start()
                window = text[start : start + 240]
                found = si_index._FOUND_RE.search(window)
                if found and not re.search(
                    rf"{HEADING}|{BREAK}|(?i:\bHRMS\b)", window[match.end() - start : found.start()]
                ):
                    flags = ["SHARED_HEADING"] if len(heading["labels"]) > 1 else []
                    if match[0].lower() != "hrms":
                        flags.append("NO_EXPLICIT_HRMS")
                    yield {
                        "heading": heading,
                        "page": page,
                        "flags": flags,
                        "quote": window[: found.end()],
                        "offset": start,
                    }
                heading = None


def found_spans(pages):
    """Local search windows only. No inference of product, formula, adduct or review status."""
    for page, text in enumerate(pages, 1):
        lowered = text.lower()
        for match in si_index._FOUND_RE.finditer(text):
            start = max(0, match.start() - 180)
            anchor = lowered.rfind("hrms", start, match.start())
            start = max(start, anchor)
            yield dict(page=page, quote=text[start : match.end()], offset=start, found=match[1])


def by_structure(indexes, smiles):
    """Five common ion hypotheses for retrieval only. No structure or stereochemical verdict."""
    info = hrms.formula_and_exact_mass(smiles)
    if info["formal_charge"] or "." in smiles:
        raise ValueError("Requires a neutral, single-component candidate")
    hypotheses = {}
    for kind in ("[M+H]+", "[M+Na]+", "[M]+", "[M-H]-", "[M+K]+"):
        ion = hrms.parse_adduct(kind)
        if any(info["atom_counts"].get(el, 0) + n < 0 for el, n in ion["adduct_formula_shift"].items()):
            continue
        hypotheses[kind] = (
            info["neutral_exact_mass"]
            + ion["adduct_mass_shift"]
            - ion["adduct_charge"] * hrms.ELECTRON_MASS
        )
    candidates = []
    for doc, data in indexes:
        for span in data["found"]:
            for kind, mz in hypotheses.items():
                ppm = (float(span["found"]) / mz - 1) * 1e6
                if abs(ppm) <= 10:
                    candidates.append(
                        dict(
                            span,
                            doc_id=doc["doc_id"],
                            ion_hypothesis=kind,
                            delta_ppm=round(ppm, 4),
                            flags=["MASS_ONLY"],
                        )
                    )
    return sorted(candidates, key=lambda h: abs(h["delta_ppm"]))


def load_index(doc, root):
    """Only derived files under the probe directory. Validate source SHA in _documents first."""
    pdf = recursive._pdf()
    key = sha256_json([PROFILE, cache.parse_key(doc["sha256"]), pdf.VersionBind, "text-unsorted"])
    target = root / (key + ".json")
    try:
        obj = read_json(target)
        payload = obj["payload"]
        if (
            obj["key"] == key
            and all(isinstance(payload[k], list) for k in ("pages", "mass", "found"))
            and len(payload["pages"]) == doc["page_count"]
            and obj["checksum"] == sha256_json(payload)
        ):
            return payload, "hit"
    except (OSError, ValueError, KeyError, TypeError):
        pass
    # Reuse validated block cache where available without opening a writable database.
    digest = doc["sha256"]
    parsed_key = cache.parse_key(digest)
    folder = paths.ROOT / "data/reactions/parsed_raw" / parsed_key
    valid, _, _ = cache._valid_cache(
        folder, parsed_key, digest, cache.PARSER_VERSION, cache.PARSER_CONFIG_HASH
    )
    if valid:
        pages = [p["text"] for p in cache.load_layout(folder)["pages"]]
        source = "parsed_raw"
    else:
        with pdf.open(doc["pdf_path"]) as handle:
            pages = [p.get_text().strip() for p in handle]
        source = "pdf"
    if len(pages) != doc["page_count"]:
        raise ValueError("PAGE_COUNT_CONFLICT")
    payload = {"pages": pages, "mass": list(mass_candidates(pages)), "found": list(found_spans(pages))}
    write_json_atomic(target, {"key": key, "checksum": sha256_json(payload), "payload": payload})
    return payload, source


def lookup(indexes, label, field="hrms"):
    if not label.strip():
        raise ValueError("EMPTY_LABEL")
    boundary = r"[\w'′\-]"
    pattern = re.compile(r"(?<!" + boundary + ")" + re.escape(label) + r"(?!" + boundary + ")")
    for doc, data in indexes:
        if field == "hrms":
            for hit in data["mass"]:
                if label in hit["heading"]["labels"]:
                    yield dict(hit, doc_id=doc["doc_id"])
        elif field == "line":
            for page, text in enumerate(data["pages"], 1):
                for match in pattern.finditer(text):
                    start = max(text.rfind("\n", 0, match.start()) + 1, match.start() - 100)
                    end = text.find("\n", match.end())
                    end = min(end if end >= 0 else len(text), match.end() + 140)
                    yield dict(doc_id=doc["doc_id"], page=page, quote=text[start:end], offset=start)
        else:
            raise ValueError("INVALID_FIELD")


def table_rows(table, indices):
    rows = []
    for i in dict.fromkeys(indices):
        if not 0 <= i < len(table["grid"]):
            raise ValueError("ROW_OUT_OF_RANGE")
        values = table["grid"][i]
        cells = [c for c in table["cells"] if c["row"] <= i < c["row"] + c["row_span"]]
        flags = []
        if any(c["row_span"] > 1 or c["col_span"] > 1 for c in cells):
            flags.append("SPANNING_CELL")
        if not values or not values[0].strip():
            flags.append("POSSIBLE_CONTINUATION")
        if any(re.search(r"\d\s+[-+]?\d", value) for value in values):
            flags.append("POSSIBLE_PACKED_VALUES")
        rows.append(
            dict(
                row_index=i,
                values=values,
                flags=flags,
                cells=[
                    {k: c.get(k) for k in ("row", "col", "row_span", "col_span", "bbox_pdf_points")}
                    for c in cells
                ],
            )
        )
    return {
        "table_id": table["table_id"],
        "page": table["page"],
        "bbox": table["bbox_pdf_points"],
        "caption": table["caption"],
        "headers": table["headers"],
        "rows": rows,
        "footnotes": table["footnotes"],
    }


def read_table(doc, table_id, indices):
    digest = doc["sha256"]
    key = da.docling_parse_key(digest)
    folder = paths.ROOT / "data/reactions/parsed_raw" / key
    if not folder.is_dir():
        return {"status": "NO_DOCLING_CACHE"}
    valid, _, _ = cache._valid_cache(
        folder, key, digest, da.DOCLING_PARSER_VERSION, da.DOCLING_PARSER_CONFIG_HASH
    )
    if not valid:
        raise ValueError("INVALID_DOCLING_CACHE")
    source = folder / "document_assets.json"
    assets = read_json(source)
    if (
        assets["pdf_sha256"] != digest
        or assets["config_hash"] != da.DOCLING_PARSER_CONFIG_HASH
        or assets["parser_version"] != da.DOCLING_PARSER_VERSION
        or assets["schema"] != da.ASSET_SCHEMA
    ):
        raise ValueError("ASSET_MISMATCH")
    matches = [t for t in assets["tables"] if t["table_id"] == table_id]
    if len(matches) != 1:
        return {"status": "TABLE_MISSING_OR_AMBIGUOUS"}
    table = matches[0]
    grid_text = "\n".join(" | ".join(row) for row in table["grid"])
    if not any(
        b.get("block_id") == table_id and b["text"] == grid_text
        for p in cache.load_layout(folder)["pages"]
        if p["page"] == table["page"]
        for b in p["blocks"]
    ):
        raise ValueError("LAYOUT_MISMATCH")
    return {
        "status": "CANDIDATE",
        "doc_id": doc["doc_id"],
        "assets_sha256": sha256_file(source),
        **table_rows(table, indices),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--paper", required=True)
    parser.add_argument("--doc-id", help="Exact recursive doc_id. Required for --table.")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--label", nargs="+")
    group.add_argument("--table")
    group.add_argument("--smiles", help="Look up measured mass candidates for a neutral molecule")
    parser.add_argument(
        "--rows", type=int, nargs="+", help="Zero-based grid row indices including headers"
    )
    parser.add_argument("--field", choices=["hrms", "line"], default="hrms")
    parser.add_argument("--limit", type=int, default=3)
    args = parser.parse_args()
    if not 1 <= args.limit <= 20:
        parser.error("--limit must be in 1..20")
    if args.rows and not args.table:
        parser.error("--rows needs --table")
    if args.table and not (args.doc_id and args.rows):
        parser.error("--table needs --doc-id and --rows")
    docs = recursive._documents(paths.ROOT, args.paper)
    if args.doc_id:
        docs = [d for d in docs if d["doc_id"] == args.doc_id]
        if len(docs) != 1:
            parser.error("Missing or ambiguous doc_id for this paper")
    result = {
        "paper_id": args.paper,
        "authority": "candidate_only",
        "docs": [{k: d[k] for k in ("doc_id", "sha256", "page_count")} for d in docs],
    }
    if args.table:
        result["table"] = read_table(docs[0], args.table, args.rows)
    if args.label or args.smiles:
        root = paths.ROOT / ".cache/chemex/evidence_probe"
        indexes = []
        for d, meta in zip(docs, result["docs"]):
            data, meta["source"] = load_index(d, root)
            indexes.append((d, data))
        results = {}
        for label in args.label or [args.smiles]:
            hits = (
                by_structure(indexes, label) if args.smiles else list(lookup(indexes, label, args.field))
            )
            results[label] = {
                "count": len(hits),
                "hits": hits[: args.limit],
                "truncated": len(hits) > args.limit,
            }
        result["results"] = results
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
