"""The two OCSR entry paths, reduced to one candidate-producing function (W2-D).

``recognize_image`` is the pasted-screenshot path; ``recognize_crop`` is the
"select a box on a stored crop" path. Both end in :func:`_recognize_pixels`, so
they cannot drift: the only difference is *how* the pixels were obtained.

Neither path writes anything. A recognition result is a *candidate* for the
reviewer; it becomes a structure edit only when a human saves it in Ketcher
(``POST .../review``), which is what keeps the reaction version unchanged here.
"""

from __future__ import annotations

from typing import Any

from .errors import OcsrError
from .imaging import canonical_png, crop_pixels, decode_image, is_blank
from .provider import OcsrProvider, StructureCandidate, get_provider, sha256_hex

__all__ = ["recognize_crop", "recognize_image"]


def _recognize_pixels(
    image: Any,
    *,
    provider: OcsrProvider | None,
    source_crop_id: str | None,
    return_confidence: bool,
    origin: str,
) -> StructureCandidate:
    if is_blank(image):
        raise OcsrError(
            "blank_image",
            "the selected region contains no drawing (every pixel has the same colour)",
            hint="select the box around the structure, or paste a screenshot that contains it",
        )
    canonical = canonical_png(image)
    active = provider if provider is not None else get_provider()
    candidate = active.predict(canonical, return_confidence=return_confidence)
    if not isinstance(candidate, StructureCandidate):  # pragma: no cover - protocol guard
        raise OcsrError("decode_error", "the provider returned an unusable candidate")
    candidate.input_sha256 = sha256_hex(canonical)
    candidate.structure["source_crop_id"] = source_crop_id
    if not candidate.structure.get("molblock_v3000") and not candidate.structure.get("canonical_smiles"):
        raise OcsrError("no_structure", "the provider returned neither a Molfile nor a SMILES")
    candidate.warnings.append(f"ocsr_input: {origin}")
    if source_crop_id is None:
        candidate.warnings.append("source_crop_id: null (pasted image, not a stored crop)")
    return candidate


def recognize_image(
    image_bytes: bytes,
    *,
    provider: OcsrProvider | None = None,
    source_crop_id: str | None = None,
    return_confidence: bool = True,
) -> StructureCandidate:
    """Recognize a pasted screenshot (multipart ``image``)."""
    image = decode_image(image_bytes)
    return _recognize_pixels(
        image,
        provider=provider,
        source_crop_id=source_crop_id,
        return_confidence=return_confidence,
        origin="image",
    )


def recognize_crop(
    crop_bytes: bytes,
    bbox_in_crop: Any,
    *,
    provider: OcsrProvider | None = None,
    source_crop_id: str | None = None,
    return_confidence: bool = True,
) -> StructureCandidate:
    """Recognize the real pixels selected by a normalized bbox on a stored crop."""
    image = decode_image(crop_bytes)
    cropped, _box = crop_pixels(image, bbox_in_crop)
    return _recognize_pixels(
        cropped,
        provider=provider,
        source_crop_id=source_crop_id,
        return_confidence=return_confidence,
        origin="crop",
    )
