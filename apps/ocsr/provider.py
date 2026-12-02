"""OCSR provider protocol, the MolScribe adapter and the deterministic stub (W2-D).

Frozen contract (``contracts/v2/model.ts`` ``StructureCandidate``)::

    predict(image_bytes, *, return_confidence=True) -> StructureCandidate

Honesty rules this module enforces:

* the real adapter (``MolScribeProvider``) imports ``molscribe`` **lazily** and
  loads the checkpoint **once per process** (module-level cache + lock); the
  first caller pays the load, later callers reuse it,
* inference is serialized through a single-slot semaphore, because the local
  service is a single CPU box and a queue of concurrent forward passes only
  makes every reviewer slower,
* every failure is an :class:`~apps.ocsr.errors.OcsrError` with a stable code,
  never a bare exception and never a made-up structure,
* ``StubProvider`` is a *placeholder*, not a model: it is deterministic (the
  molecule is derived from the input digest) and its ``warnings`` always contain
  :data:`STUB_WARNING`, so no downstream consumer can mistake it for a
  recognition result. ``get_provider()`` falls back to it only when the real
  checkpoint is unavailable, and then also records why.
"""

from __future__ import annotations

import hashlib
import importlib.util
import os
import tempfile
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from .errors import OcsrError
from .postprocess import mol_from_molblock

__all__ = [
    "CHECKPOINT_ENV",
    "MolScribeProvider",
    "OcsrProvider",
    "STUB_WARNING",
    "StubProvider",
    "StructureCandidate",
    "get_provider",
    "provider_status",
    "sha256_hex",
]

#: Where the MolScribe checkpoint is expected at deploy time.
CHECKPOINT_ENV = "CHEMEX_OCSR_CHECKPOINT"

#: Mandatory marker in a stub candidate's warnings. Never reword it silently:
#: tests and the review UI both key off this exact string.
STUB_WARNING = "stub_provider: no real model"

#: Frozen ``StructureCandidate.provider`` enum; ``"stub"`` is not expressible in
#: the contract, so a stub reports ``"rdkit"`` (RDKit *did* build it) and the
#: mandatory warning carries the provenance that the enum cannot.
STUB_WIRE_PROVIDER = "rdkit"

#: Deterministic placeholder molecules. Every entry is a legal SMILES; the input
#: digest selects one, so the same picture always yields the same placeholder.
_STUB_SMILES = (
    "c1ccccc1",
    "C1CCCCC1",
    "c1ccncc1",
    "C1CCOCC1",
    "c1ccc2ccccc2c1",
    "CC(=O)Oc1ccccc1C(=O)O",
    "C1CC2CCC1CC2",
    "c1ccsc1",
)


def sha256_hex(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


def _env_flag(name: str, *, default: bool = False) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _installed_version(distribution: str) -> str | None:
    """Installed version without importing the package (torch is huge)."""
    try:
        from importlib.metadata import version

        return version(distribution)
    except Exception:  # noqa: BLE001 - missing metadata is not an error here
        return None


def _missing_package_reason() -> str:
    torch = _installed_version("torch")
    pinned = (
        f"MolScribe 1.1.1 declares torch<2.0 and this environment ships torch {torch}"
        if torch
        else "MolScribe 1.1.1 declares torch<2.0"
    )
    return (
        "molscribe package is not installed (pip install molscribe; "
        f"{pinned}, so its inference environment must be deployed separately)"
    )


@dataclass
class StructureCandidate:
    """One recognition result: the frozen wire shape plus a ``to_dict()``."""

    structure: dict[str, Any]
    provider: str
    input_sha256: str
    confidence: float | None = None
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "structure": dict(self.structure),
            "provider": self.provider,
            "input_sha256": self.input_sha256,
            "confidence": None if self.confidence is None else round(float(self.confidence), 6),
            "warnings": list(self.warnings),
        }


class OcsrProvider(Protocol):
    """What the service needs from a recognition backend."""

    name: str

    def predict(self, image_bytes: bytes, *, return_confidence: bool = True) -> StructureCandidate:
        """Recognize one already-cropped structure image."""


# --------------------------------------------------------------------------- #
# Real adapter
# --------------------------------------------------------------------------- #
#: One model instance per (checkpoint, device) for the whole process.
_MODEL_CACHE: dict[tuple[str, str], Any] = {}
_MODEL_LOCK = threading.Lock()
#: Concurrency limit 1: the local service runs one CPU inference at a time.
_INFERENCE_SLOT = threading.BoundedSemaphore(1)


def _first_string(payload: dict[str, Any], keys: tuple[str, ...]) -> str | None:
    for key in keys:
        value = payload.get(key)
        if isinstance(value, str) and value.strip():
            return value
    return None


def _first_number(payload: dict[str, Any], keys: tuple[str, ...]) -> float | None:
    for key in keys:
        value = payload.get(key)
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return float(value)
    return None


class MolScribeProvider:
    """Adapter over the MolScribe package (``predict_image_file``)."""

    name = "molscribe"

    def __init__(self, checkpoint: str | None = None, *, device: str = "cpu") -> None:
        self.checkpoint = checkpoint or os.environ.get(CHECKPOINT_ENV) or None
        self.device = device

    # -- availability --------------------------------------------------------
    @classmethod
    def availability(cls, checkpoint: str | None = None) -> tuple[bool, str]:
        """Return ``(usable, precise_reason)`` without importing torch."""
        try:
            spec = importlib.util.find_spec("molscribe")
        except (ImportError, ValueError) as error:  # pragma: no cover - broken install
            return False, f"molscribe package is not importable: {error}"
        if spec is None:
            return False, _missing_package_reason()
        path = checkpoint or os.environ.get(CHECKPOINT_ENV)
        if not path:
            return False, (
                f"molscribe checkpoint unavailable: {CHECKPOINT_ENV} is not set and no checkpoint "
                "is bundled with this repository"
            )
        candidate = Path(path).expanduser()
        if not candidate.is_file():
            return False, f"molscribe checkpoint unavailable: {candidate} does not exist"
        return True, f"molscribe checkpoint {candidate}"

    # -- model singleton -----------------------------------------------------
    def model(self) -> Any:
        """Load the checkpoint once; concurrent first callers share one load."""
        key = (str(self.checkpoint), self.device)
        cached = _MODEL_CACHE.get(key)
        if cached is not None:
            return cached
        with _MODEL_LOCK:
            cached = _MODEL_CACHE.get(key)
            if cached is not None:
                return cached
            import molscribe  # lazy: importing torch on every worker start is wasteful

            model = molscribe.MolScribe(checkpoint_path=str(self.checkpoint), device=self.device)
            _MODEL_CACHE[key] = model
            return model

    # -- inference -----------------------------------------------------------
    def predict(self, image_bytes: bytes, *, return_confidence: bool = True) -> StructureCandidate:
        usable, reason = self.availability(self.checkpoint)
        if not usable:
            raise OcsrError(
                "model_unavailable",
                reason,
                hint=f"install molscribe and set {CHECKPOINT_ENV} to a local checkpoint file",
            )
        digest = sha256_hex(image_bytes)
        handle = tempfile.NamedTemporaryFile(suffix=".png", delete=False)
        try:
            handle.write(image_bytes)
            handle.close()
            with _INFERENCE_SLOT:
                model = self.model()
                try:
                    raw = model.predict_image_file(
                        handle.name,
                        return_atoms_bonds=True,
                        return_confidence=return_confidence,
                    )
                except OcsrError:
                    raise
                except Exception as error:  # noqa: BLE001 - torch/decoder failures are varied
                    raise OcsrError(
                        "decode_error",
                        f"molscribe inference failed: {error}",
                        hint="the crop may be unreadable by the model; retry with a tighter crop",
                    ) from None
        finally:
            try:
                os.unlink(handle.name)
            except OSError:  # pragma: no cover - Windows file already gone
                pass

        if not isinstance(raw, dict):
            raise OcsrError("decode_error", "molscribe returned a non-mapping result")
        molblock = _first_string(raw, ("molfile", "molblock", "mol"))
        if not molblock:
            raise OcsrError("decode_error", "molscribe returned no Molfile for this image")
        confidence = _first_number(raw, ("confidence", "score", "probability"))
        warnings: list[str] = []
        if return_confidence and confidence is None:
            warnings.append("confidence_unavailable: the model returned no confidence for this image")
        return StructureCandidate(
            structure=mol_from_molblock(molblock),
            provider=self.name,
            input_sha256=digest,
            confidence=confidence,
            warnings=warnings,
        )


# --------------------------------------------------------------------------- #
# Deterministic stub (never a model result)
# --------------------------------------------------------------------------- #
def _stub_molblock(smiles: str) -> str:
    from rdkit import Chem
    from rdkit.Chem import AllChem

    mol = Chem.MolFromSmiles(smiles)
    if mol is None:  # pragma: no cover - the table is fixed and valid
        raise OcsrError("decode_error", f"internal stub SMILES is invalid: {smiles}")
    AllChem.Compute2DCoords(mol)
    return Chem.MolToMolBlock(mol)


class StubProvider:
    """Deterministic placeholder: *not* a recognition result.

    The structure is a legal molecule picked by the SHA-256 of the image bytes,
    so the pipeline can be exercised end to end without a checkpoint. Its
    warnings always start with :data:`STUB_WARNING`.
    """

    name = "stub"

    def __init__(self, *, unavailable_reason: str | None = None) -> None:
        self.unavailable_reason = unavailable_reason

    def predict(self, image_bytes: bytes, *, return_confidence: bool = True) -> StructureCandidate:
        digest = sha256_hex(image_bytes)
        smiles = _STUB_SMILES[int(digest[:8], 16) % len(_STUB_SMILES)]
        warnings = [
            STUB_WARNING,
            "no model inference was performed; the structure is a deterministic placeholder",
            f"stub_seed: {digest[:16]}",
        ]
        if self.unavailable_reason:
            warnings.append(f"molscribe_unavailable: {self.unavailable_reason}")
        return StructureCandidate(
            structure=mol_from_molblock(_stub_molblock(smiles)),
            provider=STUB_WIRE_PROVIDER,
            input_sha256=digest,
            confidence=None,
            warnings=warnings,
        )


# --------------------------------------------------------------------------- #
# Factory
# --------------------------------------------------------------------------- #
def provider_status() -> dict[str, Any]:
    """Honest capability report for ``/session`` and diagnostics."""
    usable, reason = MolScribeProvider.availability()
    return {
        "molscribe": usable,
        "reason": reason,
        "checkpoint_env": CHECKPOINT_ENV,
        "fallback": None if usable else "stub",
    }


def warmup(checkpoint: str | None = None) -> tuple[bool, str]:
    """Load the checkpoint once at service startup (optional, never fatal).

    The first prediction would load it anyway; calling this from the app factory
    moves that cost off the reviewer's first click. It reports ``(loaded, reason)``
    instead of raising so a missing checkpoint degrades to the stub fallback.
    """
    usable, reason = MolScribeProvider.availability(checkpoint)
    if not usable:
        return False, reason
    try:
        MolScribeProvider(checkpoint=checkpoint).model()
    except Exception as error:  # noqa: BLE001 - a broken deployment must not crash startup
        return False, f"molscribe checkpoint failed to load: {error}"
    return True, reason


def get_provider(
    name: str = "auto",
    *,
    checkpoint: str | None = None,
    strict: bool | None = None,
) -> OcsrProvider:
    """Resolve a provider by name.

    ``"auto"`` (the default) uses MolScribe when it is deployed and otherwise
    falls back to :class:`StubProvider` **with the exact reason recorded in the
    candidate warnings**. ``CHEMEX_OCSR_STRICT=1`` disables the fallback so a
    deployment that must never answer with a placeholder raises
    ``model_unavailable`` instead.
    """
    if strict is None:
        strict = _env_flag("CHEMEX_OCSR_STRICT")
    key = (name or "auto").strip().lower()
    if key in {"auto", "default", "molscribe"}:
        usable, reason = MolScribeProvider.availability(checkpoint)
        if usable:
            return MolScribeProvider(checkpoint=checkpoint)
        if strict:
            raise OcsrError(
                "model_unavailable",
                reason,
                hint=f"install molscribe, set {CHECKPOINT_ENV}, or unset CHEMEX_OCSR_STRICT",
            )
        return StubProvider(unavailable_reason=reason)
    if key == "stub":
        return StubProvider()
    raise OcsrError(
        "unknown_provider",
        f"unknown OCSR provider {name!r}",
        hint="supported providers: molscribe, stub",
    )
