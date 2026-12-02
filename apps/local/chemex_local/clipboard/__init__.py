"""ChemEx v0.2.0 clipboard layer (W2-C).

One import surface for the clipboard work:

* :mod:`.formats` — structural classification (CDXML -> Molfile -> SMILES, plus
  the binary CDX branch).
* :mod:`.parse` — format -> ``StructureCandidate`` (RDKit; Indigo for CDX/CDXML).
* :mod:`.mdlct` — the MDL clipboard container (Pascal-string records).
* :mod:`.native` / :mod:`.win32_backend` — the pywin32 bridge, lazily imported
  and availability-probed; importing this package never opens the clipboard.
* :mod:`.routes` — ``register_clipboard_routes(app, workspace)``; imported by the
  service only, so FastAPI is not a dependency of the library part.
"""

from __future__ import annotations

from .errors import ClipboardError, ProviderUnavailable, UnsupportedContent
from .formats import (
    CDX,
    CDXML,
    CLIPBOARD_FORMATS,
    MOLFILE,
    SMILES,
    ClassifyResult,
    ClipboardFormat,
    classify_clipboard,
    classify_clipboard_text,
    detect_content_format,
)
from .mdlct import (
    MdlctError,
    MdlctResult,
    is_mdlct,
    pack_mdlct,
    unpack_mdlct,
    unpack_mdlct_detail,
)
from .native import (
    NativeClipboard,
    NativePayload,
    NativeWritePlan,
    build_write_plan,
    native_available,
    native_probe,
    read_native_candidate,
    read_native_payload,
    write_native_structure,
)
from .parse import (
    MAX_CONTENT_BYTES,
    parse_clipboard_payload,
    parse_clipboard_payload_safe,
    parse_mdlct_content,
)
from .providers import MolProvider

__all__ = [
    "CDX",
    "CDXML",
    "CLIPBOARD_FORMATS",
    "MAX_CONTENT_BYTES",
    "MOLFILE",
    "SMILES",
    "ClassifyResult",
    "ClipboardError",
    "ClipboardFormat",
    "MdlctError",
    "MdlctResult",
    "MolProvider",
    "NativeClipboard",
    "NativePayload",
    "NativeWritePlan",
    "ProviderUnavailable",
    "UnsupportedContent",
    "build_write_plan",
    "classify_clipboard",
    "classify_clipboard_text",
    "detect_content_format",
    "is_mdlct",
    "native_available",
    "native_probe",
    "pack_mdlct",
    "parse_clipboard_payload",
    "parse_clipboard_payload_safe",
    "parse_mdlct_content",
    "read_native_candidate",
    "read_native_payload",
    "unpack_mdlct",
    "unpack_mdlct_detail",
    "write_native_structure",
]
