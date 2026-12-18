from __future__ import annotations
import importlib, os, re, sys, warnings
from functools import lru_cache
from pathlib import Path
from types import SimpleNamespace
from typing import Any

_CHEMDATA_SCRIPT_NAMES = ("attachment", "rgroup", "reconstruct")


def root() -> Path:
    """Locate the frozen legacy checkout; CHEMEX_LEGACY_DIR overrides the workspace sibling."""
    env = os.environ.get("CHEMEX_LEGACY_DIR"); workspace = Path(__file__).resolve().parent.parent
    for candidate in ([Path(env)] if env else []) + [workspace / "dsh-plugin-chemdata"]:
        if (candidate / "apps" / "local" / "chemex_local").is_dir():
            return candidate.resolve()
    raise RuntimeError("legacy dsh-plugin-chemdata not found; set CHEMEX_LEGACY_DIR")


def _path(p: Path) -> None:
    s = str(p)
    if s not in sys.path: sys.path.insert(0, s)


@lru_cache
def _local():
    _path(root() / "apps" / "local")
    with warnings.catch_warnings():
        warnings.simplefilter("ignore"); import chemex_local  # noqa: F401 - direct legacy package
    return root() / "apps" / "local"


@lru_cache
def _chemdata_script(name: str):
    """Import one legacy chemdata script (attachment/rgroup/reconstruct) on first use."""
    if name not in _CHEMDATA_SCRIPT_NAMES:
        raise AttributeError(name)
    _path(root() / "skills" / "chemdata" / "scripts")
    with warnings.catch_warnings():
        warnings.simplefilter("ignore"); return importlib.import_module(name)


def __getattr__(name: str):
    """Lazily expose legacy chemdata modules: ``legacy.rgroup``, ``legacy.reconstruct``, ``legacy.attachment``."""
    if name in _CHEMDATA_SCRIPT_NAMES:
        module = _chemdata_script(name); globals()[name] = module; return module
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


@lru_cache
def scripts():
    """Direct legacy chemdata scripts: attachment, docindex, name2structure, normalize, reconstruct, rgroup."""
    _path(root() / "skills" / "chemdata" / "scripts")
    import docindex, name2structure, normalize
    return SimpleNamespace(attachment=_chemdata_script("attachment"), docindex=docindex, name2structure=name2structure,
                           normalize=normalize, reconstruct=_chemdata_script("reconstruct"), rgroup=_chemdata_script("rgroup"))


@lru_cache
def _clipboard_mod():
    _local()
    with warnings.catch_warnings():
        warnings.simplefilter("ignore"); import chemex_local.clipboard as clipboard
    return clipboard


@lru_cache
def _document_pdf():
    _local()
    from chemex_local.document import pdf
    return pdf


@lru_cache
def _ocsr_core():
    _local()
    with warnings.catch_warnings():
        warnings.simplefilter("ignore"); from chemex_local.ocsr import load_ocsr_core
    return load_ocsr_core()


def clipboard_native_candidate() -> dict:
    """Read Windows clipboard through the legacy Win32/CDX/MDLCT bridge; raises ClipboardError."""
    return _clipboard_mod().read_native_candidate()


def clipboard_text_candidate(text: str) -> dict:
    """Parse pasted ChemDraw/SMILES/Molfile/CDXML text through the legacy parser."""
    result = _clipboard_mod().parse_clipboard_payload_safe("auto", text.encode("utf-8"))
    if not result.get("ok"):
        error = result.get("error") or {}; raise ValueError(f"{error.get('code','invalid_payload')}: {error.get('message','clipboard parse failed')}")
    return result["value"]


def clipboard_probe() -> dict:
    payload = _clipboard_mod().native_probe()
    return {"available": payload.available, "reason": payload.reason, "platform": payload.platform, "pywin32": payload.pywin32}


def opsin_batch(names: list[str]) -> list[dict]:
    """Batch systematic-name resolution in one legacy OPSIN JVM invocation."""
    if not names: return []
    items = [{"id": str(i), "name": name} for i, name in enumerate(names)]
    return scripts().name2structure._resolve_items(items, False)


def docindex(pdf_path: str | Path) -> dict:
    return scripts().docindex.build_index(str(pdf_path))


def yield_basis(raw: str, phrase: str) -> dict:
    try: return scripts().normalize.parse_yield(f"{raw} {phrase}")
    except Exception: return {}


def pdf_crop(pdf_path: str | Path, page: int, norm_bbox: list[float]) -> bytes:
    """pypdfium2 page render + normalised crop via the legacy document/pdf.py adapter."""
    result = _document_pdf().crop_png(pdf_path, int(page), norm_bbox)
    return result["png"]


def write_pdf_crop(pdf_path: str | Path, page: int, norm_bbox: list[float], out_path: str | Path) -> str:
    out = Path(out_path); out.parent.mkdir(parents=True, exist_ok=True)
    if out.is_file(): return str(out)
    payload = pdf_crop(pdf_path, page, norm_bbox); tmp = out.with_name(out.name + '.tmp')
    tmp.write_bytes(payload); os.replace(tmp, out); return str(out)


def ocsr_status() -> dict:
    return _ocsr_core().provider_status()


def ocsr_recognize(image_bytes: bytes) -> dict:
    return _ocsr_core().recognize_image(image_bytes).to_dict()


# ---------------------------------------------------------------------------
# Legacy rgroup / reconstruct / attachment adapters
# ---------------------------------------------------------------------------
def rgroup_expand(template_smiles: str, rgroups: dict[str, str]) -> dict:
    """Lazy ``rgroup.expand``: label-keyed (R1/R2/R) dummy replacement in a product or reaction template.

    Bare group SMILES are attached through atom 0 by the legacy convention and carry a
    ``legacy_bare_fragment_atom0`` warning; pass dummy-marked groups (``[*]CC``) or use
    :func:`assemble_core` for semantic attachment binding.
    """
    return scripts().rgroup.expand(template_smiles, rgroups)


def rgroup_assemble_sites(template_smiles: str, site_groups: Any) -> dict:
    """Lazy ``rgroup.assemble_sites``: per-site (template dummy atom index) graph surgery."""
    return scripts().rgroup.assemble_sites(template_smiles, site_groups)


def rgroup_roundtrip(template_smiles: str, site_groups: Any) -> dict:
    """Lazy ``rgroup.roundtrip``: expand a template then exhaustively re-decompose it."""
    return scripts().rgroup.roundtrip(template_smiles, site_groups)


def rgroup_bind_sites(template_smiles: str, groups: dict[str, Any], *, site_hint: Any = None) -> dict:
    """Lazy ``rgroup.bind_sites``: resolve bare substituent attachment atoms by semantic uniqueness."""
    return scripts().rgroup.bind_sites(template_smiles, groups, site_hint=site_hint)


def reconstruct_assemble(template: dict[str, Any], substituents: dict[str, str]) -> dict:
    """Lazy ``reconstruct.assemble`` for a full Markush reaction template (reactants+products)."""
    return scripts().reconstruct.assemble(template, substituents)


_MAP_KEY_RE = re.compile(r"^\[\s*\*:\s*(\d+)\s*\]$")
_ISOTOPE_KEY_RE = re.compile(r"^\[\s*(\d+)\s*\*\s*\]$")
_R_LABEL_RE = re.compile(r"^[Rr](\d+)$")
_DIGITS_RE = re.compile(r"^(\d+)$")


def _core_key_index(key: Any, sites: list[dict[str, Any]]) -> int | None:
    """Resolve one substituent key to a template dummy atom index (or None)."""
    by_index = {int(s["index"]): s for s in sites if s.get("index") is not None}
    by_label: dict[str, int] = {}
    for s in sites:
        label = str(s.get("label") or "")
        if label:
            by_label.setdefault(label, int(s["index"]))
    if isinstance(key, bool):
        return None
    if isinstance(key, int):
        return int(key) if int(key) in by_index else None
    text = str(key).strip()
    if not text:
        return None
    if text.lower().startswith("site_"):
        try: idx = int(text[5:])
        except ValueError: return None
        return idx if idx in by_index else None
    match = _MAP_KEY_RE.match(text) or _ISOTOPE_KEY_RE.match(text)
    if match:
        return by_label.get(f"R{match.group(1)}")
    match = _R_LABEL_RE.match(text)
    if match:
        return by_label.get(f"R{match.group(1)}")
    if text in {"*", "R", "r", "[*]"}:
        return by_label.get("R")
    match = _DIGITS_RE.match(text)
    if match:
        number = int(match.group(1))
        if f"R{number}" in by_label:
            return by_label[f"R{number}"]
        # reconstruct treats the only unlabelled dummy as label 1
        if len(sites) == 1 and str(sites[0].get("label")) == "R" and number == 1:
            return int(sites[0]["index"])
        return number if number in by_index else None
    return by_label.get(text)


def _rdkit_canonical_roundtrip(smiles: str | None) -> tuple[bool, str | None]:
    """Parse SMILES with RDKit, canonicalise it, parse again, and compare."""
    if not smiles:
        return False, None
    from rdkit import Chem
    mol = Chem.MolFromSmiles(smiles)
    if mol is None:
        return False, None
    canonical = Chem.MolToSmiles(mol, isomericSmiles=True)
    again = Chem.MolFromSmiles(canonical)
    return (again is not None and Chem.MolToSmiles(again, isomericSmiles=True) == canonical), canonical


def assemble_core(core_smiles: str, substituents: dict[str, Any]) -> dict[str, Any]:
    """Core SMILES + substituent dict -> deterministic product SMILES with RDKit roundtrip proof.

    ``core_smiles`` is a product/core SMILES carrying dummy atoms (``[*:1]``, ``[*:2]``,
    ``[1*]`` or one unlabelled ``*``).  ``substituents`` maps a dummy label (``R1``,
    ``1``, ``[*:1]``, ``[1*]``, or ``R``/``*``) or a site key (``site_<atomIndex>`` /
    int atom index) to a SMILES string or an explicit ``{"smiles": ..., "attachAtom": k}``
    assignment.  Bare fragments are bound semantically (never assumed to attach at
    atom 0): ambiguous fragments return ``status == "ambiguous"`` with every
    candidate product in ``candidate_products``; the bound attachment atoms are then passed explicitly to
    ``rgroup.assemble_sites``, re-decomposed by ``rgroup.roundtrip`` and the product
    SMILES is parsed/canonicalised again with RDKit.  ``valid`` is true only when all
    three checks agree.
    """
    script = scripts()
    failure: dict[str, Any] = {"valid": False, "status": "invalid_core", "product_smiles": None,
                               "canonical_smiles": None, "rdkit_roundtrip": False, "consistent": False,
                               "ambiguous": False, "problems": [], "site_groups": None, "binding": None,
                               "roundtrip": None, "assembly": None, "expansions": [], "candidate_products": [],
                               "method": "legacy-rgroup-bind-sites+assemble-sites+roundtrip"}
    if not isinstance(core_smiles, str) or not core_smiles.strip():
        return {**failure, "problems": ["core_smiles must be a non-empty SMILES string"]}
    if not isinstance(substituents, dict):
        return {**failure, "status": "unusable_substituents",
                "problems": ["substituents must be a dict mapping labels to SMILES"]}
    core = core_smiles.strip()
    info = script.attachment.template_info(core)
    if info.get("status") != "ok":
        return {**failure, "status": str(info.get("status") or "invalid_core"),
                "problems": list(info.get("problems") or [info.get("status") or "invalid core SMILES"])}
    sites = info.get("sites") or []
    if not sites:
        return {**failure, "status": "no_sites", "problems": ["template has no dummy attachment sites"]}
    chosen: dict[int, Any] = {}
    problems: list[str] = []
    for key, value in substituents.items():
        idx = _core_key_index(key, sites)
        if idx is None:
            problems.append(f"substituent key {key!r} does not match a template dummy site")
            continue
        if idx in chosen and chosen[idx] != value:
            problems.append(f"conflicting substituents for dummy site {idx}")
            continue
        chosen[idx] = value
    missing = [int(s["index"]) for s in sites if int(s["index"]) not in chosen]
    if missing:
        problems.append("missing substituent for dummy site(s): " + ", ".join(str(i) for i in missing))
    if problems:
        return {**failure, "status": "unusable_substituents", "problems": sorted(set(problems))}
    site_by_index = {int(s["index"]): s for s in sites}
    label_groups = {str(site_by_index[idx].get("label") or f"R{idx}"): value for idx, value in chosen.items()}
    try:
        bound = script.rgroup.bind_sites(core, label_groups)
    except Exception as exc:
        return {**failure, "status": "binding_error", "problems": [f"bind_sites raised {type(exc).__name__}: {exc}"]}
    if bound.get("status") != "ok" or bound.get("ambiguous"):
        candidates = list(bound.get("problems") or [])
        candidate_products: set[str] = set()
        for site in (bound.get("sites") or {}).values():
            candidates.extend(site.get("problems") or [])
            candidate_products.update(str(c["assembled"]) for c in (site.get("candidates") or []) if c.get("assembled"))
        return {**failure, "status": str(bound.get("status") or "unmappable"),
                "ambiguous": bool(bound.get("ambiguous")),
                "problems": sorted(set(str(p) for p in candidates)),
                "binding": bound, "expansions": list(bound.get("expansions") or []),
                "candidate_products": sorted(candidate_products)}
    explicit: dict[int, dict[str, Any]] = {}
    for site_key, site in (bound.get("sites") or {}).items():
        try: idx = int(str(site_key).rsplit("_", 1)[-1])
        except ValueError: continue
        explicit[idx] = {"smiles": site.get("smiles"), "attachAtom": site.get("attachAtom")}
    if set(explicit) != set(site_by_index):
        return {**failure, "status": "binding_incomplete", "binding": bound, "site_groups": explicit,
                "problems": ["bind_sites did not resolve every template dummy site"]}
    try:
        assembly = script.rgroup.assemble_sites(core, explicit)
    except Exception as exc:
        return {**failure, "status": "assembly_error", "binding": bound, "site_groups": explicit,
                "problems": [f"assemble_sites raised {type(exc).__name__}: {exc}"]}
    product = assembly.get("smiles") if assembly.get("valid") else None
    if not product:
        return {**failure, "status": "assembly_failed", "binding": bound, "site_groups": explicit,
                "assembly": assembly, "problems": list(assembly.get("problems") or ["assemble_sites returned no product"])}
    try:
        roundtrip = script.rgroup.roundtrip(core, explicit)
    except Exception as exc:
        return {**failure, "status": "roundtrip_error", "binding": bound, "site_groups": explicit,
                "assembly": assembly, "problems": [f"roundtrip raised {type(exc).__name__}: {exc}"]}
    rdkit_ok, canonical = _rdkit_canonical_roundtrip(product)
    verification: list[str] = []
    if not rdkit_ok:
        verification.append(f"RDKit roundtrip failed for product SMILES {product!r}")
    elif canonical != product:
        verification.append(f"product SMILES is not RDKit-canonical: {product!r} != {canonical!r}")
        rdkit_ok = False
    consistent = bool(roundtrip.get("consistent") and roundtrip.get("status") == "ok" and roundtrip.get("assembled") == product)
    if not consistent:
        verification.append(f"legacy rgroup.roundtrip not consistent (status={roundtrip.get('status')!r}, assembled={roundtrip.get('assembled')!r}, differences={roundtrip.get('differences')!r})")
    valid = rdkit_ok and consistent and not verification
    return {"valid": valid, "status": "ok" if valid else "verification_failed",
            "product_smiles": product, "canonical_smiles": canonical,
            "rdkit_roundtrip": bool(rdkit_ok), "consistent": consistent, "ambiguous": False,
            "problems": verification, "site_groups": explicit, "binding": bound,
            "roundtrip": roundtrip, "assembly": assembly,
            "expansions": list(bound.get("expansions") or []),
            "candidate_products": sorted({str(c["assembled"]) for site in (bound.get("sites") or {}).values()
                                           for c in (site.get("candidates") or []) if c.get("assembled")}),
            "method": "legacy-rgroup-bind-sites+assemble-sites+roundtrip"}
