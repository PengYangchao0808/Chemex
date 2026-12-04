"""Build the V0.1.5 data inventory from the raw third-party downloads.

The inventory is the only place that reads the raw archives; every downstream task file and
scorer reads the small derived JSONs written here.

Run::

    python -X utf8 -m benchmark.v015.inventory
"""

from __future__ import annotations

import json
import re
from collections import Counter
from pathlib import Path

from pypdf import PdfReader

from benchmark.v015.common import (
    CHEMEAGLE,
    DATASETS,
    DATA,
    GT_DIR,
    IMAGE_DIR,
    OPENCHMIE,
    PDF_DIR,
    REACTIONSEEK,
    canonical_smiles,
    ensure_dirs,
    sha256_file,
    utc_now,
    write_json,
)

IMAGE_EXT = {".png", ".jpg", ".jpeg", ".gif", ".webp"}


def _dummy_count(smiles: str) -> int:
    from rdkit import Chem, RDLogger  # noqa: PLC0415

    RDLogger.DisableLog("rdApp.*")
    try:
        mol = Chem.MolFromSmiles(smiles)
    except Exception:  # noqa: BLE001
        return -1
    if mol is None:
        return -1
    return sum(1 for atom in mol.GetAtoms() if atom.GetAtomicNum() == 0)


def _doi_from_text(text: str) -> list[str]:
    return sorted(set(re.findall(r"10\.\d{4,9}/[A-Za-z0-9._/()\-]+", text or "")))[:5]


def _doi_from_figure_name(name: str) -> str | None:
    """acs.joc.3c00067 example 1.png -> 10.1021/acs.joc.3c00067"""
    base = Path(name).stem
    match = re.match(r"^(acs\.[a-z]+\.\d+[a-z]\d+|acs\.[a-z]+\.\d+)", base)
    if not match:
        return None
    stem = match.group(1)
    if stem.startswith("acs.joc.") or stem.startswith("acs.orglett."):
        return f"10.1021/{stem}"
    return None


def gt_stats(path: Path) -> dict:
    entries = json.loads(path.read_text(encoding="utf-8"))
    reactions = 0
    with_markush = 0
    condition_roles = Counter()
    with_yield = 0
    with_labels = 0
    role_counts = Counter()
    for entry in entries:
        for rxn in entry.get("reactions") or []:
            reactions += 1
            conds = rxn.get("conditions") or []
            for cond in conds:
                condition_roles[cond.get("role") or "null"] += 1
                if str(cond.get("role")) == "yield":
                    with_yield += 1
            sides = (rxn.get("reactants") or []) + (rxn.get("products") or [])
            if any(_dummy_count(item.get("smiles") or "") > 0 for item in sides):
                with_markush += 1
            if any(item.get("label") for item in sides):
                with_labels += 1
            for side in ("reactants", "products"):
                role_counts[side] += len(rxn.get(side) or [])
    return {
        "file": path.relative_to(CHEMEAGLE).as_posix(),
        "sha256": sha256_file(path),
        "figures": len(entries),
        "reactions": reactions,
        "reactionsWithMarkush": with_markush,
        "reactionsWithLabels": with_labels,
        "reactionsWithYield": with_yield,
        "conditionRoles": dict(sorted(condition_roles.items())),
        "structureSides": dict(role_counts),
        "figureNames": [entry.get("file_name") for entry in entries],
    }


def openchemie_stats() -> dict:
    path = OPENCHMIE / "r_group_resolution_data.json"
    entries = json.loads(path.read_text(encoding="utf-8"))
    instances = 0
    dummy_hist = Counter()
    unresolved = 0
    for entry in entries:
        tmpl = entry.get("reaction_template") or {}
        for side in ("reactants", "products"):
            for smiles in tmpl.get(side) or []:
                dummy_hist[_dummy_count(smiles)] += 1
        for rxn in (entry.get("detailed_reactions") or {}).values():
            instances += 1
            for side in ("reactants", "products"):
                if any(_dummy_count(s) > 0 for s in (rxn.get(side) or [])):
                    unresolved += 1
                    break
    return {
        "file": path.relative_to(DATA).as_posix(),
        "sha256": sha256_file(path),
        "figures": len(entries),
        "detailedReactions": instances,
        "detailedWithDummy": unresolved,
        "templateMoleculeDummyHistogram": {str(k): v for k, v in sorted(dummy_hist.items())},
        "figureNames": [entry.get("file_name") for entry in entries],
    }


def pdf_stats() -> dict:
    papers = []
    for path in sorted(PDF_DIR.glob("*.pdf")):
        reader = PdfReader(str(path))
        pages = len(reader.pages)
        text = []
        for page in reader.pages[:3]:
            try:
                text.append(page.extract_text() or "")
            except Exception:  # noqa: BLE001
                text.append("")
        head = "\n".join(text)
        papers.append(
            {
                "file": path.name,
                "sha256": sha256_file(path),
                "bytes": path.stat().st_size,
                "pages": pages,
                "doiCandidates": _doi_from_text(head),
                "hasSupportingInfoHeading": bool(
                    re.search(r"supporting information", head, re.I)
                ),
            }
        )
    return {"count": len(papers), "papers": papers}


def reaxys_stats() -> dict:
    path = PDF_DIR / "reaxys_data.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    per_paper = {}
    all_rxns = []
    dummy = 0
    for paper, reactions in data.items():
        per_paper[paper] = len(reactions)
        all_rxns.extend(reactions)
        for rxn in reactions:
            left, _, right = rxn.partition(">>")
            if "*" in left or "*" in right:
                dummy += 1
    return {
        "file": path.relative_to(CHEMEAGLE).as_posix(),
        "sha256": sha256_file(path),
        "papers": len(data),
        "reactions": len(all_rxns),
        "uniqueReactions": len(set(all_rxns)),
        "reactionsWithDummy": dummy,
        "perPaper": dict(sorted(per_paper.items(), key=lambda kv: -kv[1])),
    }


def reactionseek_stats() -> dict:
    path = REACTIONSEEK / "evaluate_raw.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    cite = REACTIONSEEK / "OrgS_cite.csv"
    image_refs = Counter()
    articles = 0
    for article in data.values():
        articles += 1
        for image in article.get("ReactionImages") or []:
            image_refs[Path(image).suffix.lower()] += 1
    # Are the referenced reaction images actually shipped in the public repo?
    shipped = {p.name for p in REACTIONSEEK.rglob("*") if p.is_file()}
    present = 0
    missing = 0
    for article in data.values():
        for image in article.get("ReactionImages") or []:
            if image in shipped:
                present += 1
            else:
                missing += 1
    return {
        "evaluateRaw": path.relative_to(DATA).as_posix(),
        "evaluateRawSha256": sha256_file(path),
        "OrgSCiteSha256": sha256_file(cite) if cite.is_file() else None,
        "articles": articles,
        "reactionImageRefs": dict(sorted(image_refs.items())),
        "reactionImagesShippedInRepo": present,
        "reactionImagesMissingFromRepo": missing,
        "goldStatus": "reference_missing",
        "goldNote": (
            "evaluate_raw.json ships the 50-article extraction input (procedures, compound "
            "names, reaction-image references) but no per-reaction answer key; the repo's "
            "derived CSVs are the authors' pipeline outputs, not an independent human gold."
        ),
    }


def overlap(name_lists: dict, pdfs: dict, reaxys: dict) -> dict:
    gt_oc = set(name_lists["GT_openchemie"])
    oc = set(name_lists["openchemie"])
    pdf_papers = {p["file"] for p in pdfs["papers"]}
    reaxys_papers = set(reaxys["perPaper"])
    # figure name -> paper pdf when the file name encodes the DOI slug
    figure_papers = {}
    for source in ("GT_openchemie", "GT_research", "GT_review"):
        for name in name_lists[source]:
            doi = _doi_from_figure_name(name)
            if not doi:
                continue
            slug = doi.split("/", 1)[1]
            pdf = f"{slug}.pdf"
            if pdf in pdf_papers:
                figure_papers[name] = pdf
    return {
        "openchemieFiguresInChemEagleGT": len(gt_oc & oc),
        "openchemieFiguresNotInChemEagleGT": len(oc - gt_oc),
        "chemeagleGTFiguresNotInOpenChemIE": len(gt_oc - oc),
        "pdfs": len(pdf_papers),
        "reaxysPapers": len(reaxys_papers),
        "pdfsWithoutReaxys": sorted(pdf_papers - reaxys_papers),
        "reaxysWithoutPdf": sorted(reaxys_papers - pdf_papers),
        "figuresWithPaperPdf": len(figure_papers),
        "figureToPdf": dict(sorted(figure_papers.items())),
    }


def main() -> int:
    ensure_dirs()
    chemeagle = {
        "GT_openchemie": gt_stats(GT_DIR / "GT_openchemie.json"),
        "GT_research": gt_stats(GT_DIR / "GT_research.json"),
        "GT_review": gt_stats(GT_DIR / "GT_review.json"),
    }
    # drop the big name lists from the per-file stat blocks; they are used only for the mapping
    name_lists = {key: value.pop("figureNames") for key, value in chemeagle.items()}
    openchemie = openchemie_stats()
    oc_names = openchemie.pop("figureNames")
    name_lists["openchemie"] = oc_names
    pdfs = pdf_stats()
    reaxys = reaxys_stats()
    reactionseek = reactionseek_stats()

    images = sorted(p.name for p in IMAGE_DIR.iterdir() if p.suffix.lower() in IMAGE_EXT)
    mapping = overlap(name_lists, pdfs, reaxys)

    inventory = {
        "schema": "chemex.v015.data-inventory/1",
        "generatedAt": utc_now(),
        "sources": {
            "chemeagle": {
                "origin": "https://huggingface.co/datasets/CYF200127/ChemEagle",
                "archives": [
                    {
                        "name": name,
                        "sha256": sha256_file(DATA / "chemeagle" / name),
                        "bytes": (DATA / "chemeagle" / name).stat().st_size,
                    }
                    for name in ("Benchmark.zip", "PDF_groundtruth.zip")
                ],
                "benchmarkImages": len(images),
                "imageExtensions": dict(
                    sorted(Counter(Path(n).suffix.lower() for n in images).items())
                ),
                "gt": chemeagle,
                "pdfs": pdfs,
                "reaxys": reaxys,
            },
            "openchemie": {
                "origin": "https://huggingface.co/datasets/Ozymandias314/OpenChemIEData",
                "annotations": openchemie,
                "diagramsZipSha256": (
                    sha256_file(OPENCHMIE / "r_group_resolution_diagrams.zip")
                    if (OPENCHMIE / "r_group_resolution_diagrams.zip").is_file()
                    else None
                ),
            },
            "reactionseek": reactionseek,
        },
        "crossMapping": mapping,
        "totals": {
            "figureLevelFigures": sum(v["figures"] for v in chemeagle.values()),
            "figureLevelReactions": sum(v["reactions"] for v in chemeagle.values()),
            "documentLevelPapers": pdfs["count"],
            "documentLevelReaxysReactions": reaxys["reactions"],
            "rgroupFigures": openchemie["figures"],
            "rgroupReactions": openchemie["detailedReactions"],
        },
    }
    write_json(DATASETS / "INVENTORY.json", inventory)
    print(json.dumps(inventory["totals"], indent=2))
    print(json.dumps(
        {
            "gt": {k: {kk: v[kk] for kk in ("figures", "reactions", "reactionsWithMarkush", "reactionsWithYield")} for k, v in chemeagle.items()},
            "pdfs": pdfs["count"],
            "reaxys": {k: reaxys[k] for k in ("papers", "reactions", "uniqueReactions")},
            "openchemie": {k: openchemie[k] for k in ("figures", "detailedReactions", "detailedWithDummy")},
            "reactionseek": {k: reactionseek[k] for k in ("articles", "goldStatus", "reactionImagesMissingFromRepo")},
            "mapping": {k: mapping[k] for k in ("openchemieFiguresInChemEagleGT", "figuresWithPaperPdf", "pdfsWithoutReaxys", "reaxysWithoutPdf")},
        },
        indent=2,
    ))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
