"""ChemEx v0.2.0 OCSR core (W2-D).

Public surface used by the local service, the V1 CLI adapter and the tests::

    from apps.ocsr import get_provider, recognize_image, recognize_crop
    from apps.ocsr import OcsrError, StructureCandidate, STUB_WARNING

The package is importable both as ``apps.ocsr`` (repository root on
``sys.path``) and through the helpers in ``chemex_local.ocsr`` /
``skills/chemdata/scripts/ocsr.py``, which locate the repository root from
``__file__``. It is deliberately *not* named ``ocsr`` at top level: the V1
``skills/chemdata/scripts/ocsr.py`` module owns that name.
"""

from __future__ import annotations

from .errors import OCSR_ERROR_HTTP, OCSR_ERROR_V1, OcsrError
from .imaging import canonical_png, crop_pixels, decode_image, normalize_bbox
from .postprocess import mol_from_molblock
from .provider import (
    CHECKPOINT_ENV,
    STUB_WARNING,
    MolScribeProvider,
    OcsrProvider,
    StructureCandidate,
    StubProvider,
    get_provider,
    provider_status,
    sha256_hex,
    warmup,
)
from .service import recognize_crop, recognize_image

__all__ = [
    "CHECKPOINT_ENV",
    "MolScribeProvider",
    "OCSR_ERROR_HTTP",
    "OCSR_ERROR_V1",
    "OcsrError",
    "OcsrProvider",
    "STUB_WARNING",
    "StructureCandidate",
    "StubProvider",
    "canonical_png",
    "crop_pixels",
    "decode_image",
    "get_provider",
    "mol_from_molblock",
    "normalize_bbox",
    "provider_status",
    "recognize_crop",
    "recognize_image",
    "sha256_hex",
    "warmup",
]
