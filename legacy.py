from __future__ import annotations
import os, sys, warnings
from functools import lru_cache
from pathlib import Path
from types import SimpleNamespace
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
def scripts():
    """Direct legacy chemdata scripts: docindex, normalize, name2structure."""
    _path(root() / "skills" / "chemdata" / "scripts")
    import docindex, name2structure, normalize
    return SimpleNamespace(docindex=docindex, name2structure=name2structure, normalize=normalize)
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
