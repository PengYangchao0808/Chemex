"""In-process MolParser optical chemical structure recognition for ChemEx (Stage 2).

Design constraints (see task-18):

* importing this module is cheap and side-effect free; ``molparser`` / ``torch`` /
  the weights are only loaded on the first recognition call;
* one lazily-built ``MolParser`` per process, guarded by an ``RLock``;
* CUDA is preferred when ``torch.cuda.is_available()``; any CUDA construction or
  inference failure invalidates the instance and retries exactly once on CPU;
* when the provider cannot serve a request it raises :class:`VisionUnavailable`
  (``code == "MODEL_UNAVAILABLE"``) -- it never returns a stub structure;
* no model is downloaded implicitly: weights must already exist under
  ``40_data/cache/molparser`` (override with ``CHEMEX_MOLPARSER_CACHE_DIR``).

Coordinate contract (never mix these up):

* ``scheme["bbox_pdf_points"]`` / ``scheme["bbox_norm"]`` are the page-level crop
  rectangle in the ChemEx DocumentAssets convention: **TOPLEFT origin, y down**,
  PDF points, unrotated page; ``bbox_norm`` is clipped to [0, 1];
* MolParser detection ``bbox`` values are pixel coordinates in the *crop image*
  (also TOPLEFT, y down);
* ``recognize_scheme`` maps a local pixel bbox to page coordinates by linear
  interpolation inside the crop rectangle then clamps to [0, 1]:
  ``page_x = crop_x0 + local_x / image_w * (crop_x1 - crop_x0)``;
* every returned object carries BOTH the local pixel bbox (``bbox`` /
  ``bbox_local_px``) and page-level ``bbox_norm`` + ``bbox_pdf_points``.

Public API
----------

``provider_status()`` -> availability + model/device/digest metadata (never raises).
``recognize_molecule(image_bytes_or_path)`` -> one canonical object dict (rec_only=True).
``recognize_scheme(scheme, page_meta=None)`` -> envelope dict with ``objects`` list
  (rec_only=False, detector + recognizer).
``model_config()`` / ``extraction_model_config()`` -> three-key fingerprint dict
  for ``extract.extraction_key``; ``augment_extraction_model_config(base)`` merges it.
"""
from __future__ import annotations

import hashlib
import importlib
import io
import math
import os
import threading
import time
from collections.abc import Mapping, Sequence
from functools import lru_cache
from pathlib import Path
from typing import Any

PROVIDER = "molparser"
ROOT = Path(__file__).resolve().parents[1]
CACHE_DIR = ROOT / "40_data" / "cache" / "molparser"
MODEL_REPO = "UniParser/MolParser-Mobile-V2"
DETECTOR_REPO = "UniParser/MolDetv2"
RECOGNIZER_WEIGHT = "model.safetensors"
DETECTOR_WEIGHT = "moldet_v2_yolo11n_640_general.pt"
MAX_LENGTH = 384

CAPABILITIES: dict[str, Any] = {
    "single_molecule": True,
    "whole_scheme": True,
    "multi_object": True,
    "markush": True,
    "esmiles": True,
    "bbox": True,
    "role_hint": True,
    "stub": False,
}


class VisionUnavailable(RuntimeError):
    """MolParser cannot produce a real structure (import / weights / inference).

    Deliberately carries ``code == "MODEL_UNAVAILABLE"`` so callers can surface
    a clean 503 instead of inventing a placeholder molecule.
    """

    def __init__(self, message: str, *, code: str = "MODEL_UNAVAILABLE", detail: dict[str, Any] | None = None, cause: BaseException | None = None):
        super().__init__(message)
        self.code = code
        self.detail: dict[str, Any] = dict(detail or {})
        self.cause = cause

    def to_dict(self) -> dict[str, Any]:
        return {"error": str(self), "code": self.code, "provider": PROVIDER, "detail": self.detail}


# ---------------------------------------------------------------------------
# small helpers
# ---------------------------------------------------------------------------

def _json_safe(value: Any) -> Any:
    """Best-effort JSON-serialisable copy (tuples -> lists, numpy -> python)."""
    if value is None or isinstance(value, (str, int, bool)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, Mapping):
        return {str(k): _json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        return [_json_safe(v) for v in value]
    if isinstance(value, Path):
        return str(value)
    item = getattr(value, "item", None)
    if callable(item):
        try:
            return _json_safe(item())
        except Exception:
            pass
    tolist = getattr(value, "tolist", None)
    if callable(tolist):
        try:
            return _json_safe(tolist())
        except Exception:
            pass
    return repr(value)


def _cache_dir() -> Path:
    raw = os.environ.get("CHEMEX_MOLPARSER_CACHE_DIR", "").strip()
    return Path(raw) if raw else Path(CACHE_DIR)


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


@lru_cache(maxsize=32)
def _sha256_file_cached(resolved: str, size: int, mtime_ns: int) -> str:
    h = hashlib.sha256()
    with open(resolved, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _sha256_file(path: Path) -> str:
    st = path.stat()
    return _sha256_file_cached(str(path.resolve()), int(st.st_size), int(st.st_mtime_ns))


def _repo_cache_dir(repo: str) -> Path:
    return _cache_dir() / ("models--" + repo.replace("/", "--"))


def _find_weight(repo: str, filename: str, alternate_names: Sequence[str] = ()) -> Path | None:
    """Locate a weight file in the local HuggingFace cache (no network access)."""
    base = _repo_cache_dir(repo)
    names = [filename, *alternate_names]
    dirs: list[Path] = []
    ref = base / "refs" / "main"
    try:
        rev = ref.read_text(encoding="utf-8").strip()
    except Exception:
        rev = ""
    if rev:
        dirs.append(base / "snapshots" / rev)
    snap = base / "snapshots"
    if snap.is_dir():
        dirs.extend(sorted((p for p in snap.iterdir() if p.is_dir()), reverse=True))
    dirs.extend([base, _cache_dir(), _cache_dir() / repo, _cache_dir() / repo.split("/")[-1]])
    for directory in dirs:
        for name in names:
            candidate = directory / name
            if candidate.is_file():
                return candidate
    if snap.is_dir():
        suffix = Path(filename).suffix.lower()
        if suffix in {".safetensors", ".pt", ".bin"}:
            matches = sorted(snap.glob(f"*/*{suffix}"), reverse=True)
            if matches:
                return matches[0]
    return None


def _revision_of(repo: str, weight: Path | None) -> str | None:
    ref = _repo_cache_dir(repo) / "refs" / "main"
    try:
        rev = ref.read_text(encoding="utf-8").strip()
        if rev:
            return rev
    except Exception:
        pass
    if weight is not None:
        parent = weight.parent.name
        if len(parent) >= 8:
            return parent
    return None


def _model_version(revision: str | None) -> str:
    return f"{MODEL_REPO}@{revision[:12]}" if revision else MODEL_REPO


def _combine_weight_digest(recognizer_sha: str | None, detector_sha: str | None) -> str | None:
    if not recognizer_sha and not detector_sha:
        return None
    h = hashlib.sha256()
    h.update(b"chemex-vision-molparser-weights-v1\n")
    if recognizer_sha:
        h.update(("recognizer=" + recognizer_sha + "\n").encode("ascii"))
    if detector_sha:
        h.update(("detector=" + detector_sha + "\n").encode("ascii"))
    return h.hexdigest()


def _probe_weights() -> dict[str, Any]:
    """Hash cached weights (stat-cached) and report presence; never raises."""
    try:
        rec = _find_weight(MODEL_REPO, RECOGNIZER_WEIGHT, ("pytorch_model.bin", "model.bin"))
        det = _find_weight(DETECTOR_REPO, DETECTOR_WEIGHT, ("moldet_v2_yolo11n_960_doc.pt",))
        rec_sha = _sha256_file(rec) if rec is not None else None
        det_sha = _sha256_file(det) if det is not None else None
        return {
            "recognizer_path": str(rec) if rec is not None else None,
            "detector_path": str(det) if det is not None else None,
            "recognizer_sha256": rec_sha,
            "detector_sha256": det_sha,
            "weights_digest": _combine_weight_digest(rec_sha, det_sha),
            "model_revision": _revision_of(MODEL_REPO, rec),
            "detector_revision": _revision_of(DETECTOR_REPO, det),
            "recognizer_available": rec is not None,
            "detector_available": det is not None,
            "weights_present": rec is not None and det is not None,
        }
    except Exception as exc:  # provider_status must never blow up
        return {
            "recognizer_path": None, "detector_path": None, "recognizer_sha256": None,
            "detector_sha256": None, "weights_digest": None, "model_revision": None,
            "detector_revision": None, "recognizer_available": False, "detector_available": False,
            "weights_present": False, "probe_error": f"{type(exc).__name__}: {exc}",
        }


def _probe_import() -> tuple[bool, str | None]:
    try:
        importlib.import_module("molparser")
        return True, None
    except Exception as exc:
        return False, f"{type(exc).__name__}: {exc}"


def _cuda_available() -> bool:
    try:
        import torch
        return bool(torch.cuda.is_available() and torch.cuda.device_count() > 0)
    except Exception:
        return False


# ---------------------------------------------------------------------------
# lazy singleton + CUDA -> CPU fallback
# ---------------------------------------------------------------------------

_LOCK = threading.RLock()
_STATE: dict[str, Any] = {
    "parser": None,
    "device": None,
    "load_seconds": None,
    "last_error": None,
    "last_error_detail": None,
    "force_cpu": False,
    "loaded_at": None,
}


def reset_provider_state() -> None:
    """Drop the cached parser / error state (tests and explicit reloads only)."""
    with _LOCK:
        _STATE.update({"parser": None, "device": None, "load_seconds": None, "last_error": None,
                       "last_error_detail": None, "force_cpu": False, "loaded_at": None})
    try:
        _sha256_file_cached.cache_clear()
    except Exception:
        pass


def _configure_hf_env() -> None:
    """Point transformers' dynamic-module cache at the writable workspace cache.

    ``transformers`` writes remote-code modules below ``HF_MODULES_CACHE``
    (default ``~/.cache/huggingface/modules``), which is not writable in this
    workspace.  The preflight already populated the workspace HF home under
    ``40_data/cache/docling_hf``; reuse it unless the caller set HF env vars.
    """
    hf_home = ROOT / "40_data" / "cache" / "docling_hf"
    os.environ.setdefault("HF_HOME", str(hf_home))
    os.environ.setdefault("HF_MODULES_CACHE", str(hf_home / "modules"))
    # A GUI (pythonw.exe) server has no stdout/stderr; huggingface_hub's tqdm
    # bars would raise AttributeError on None.write.  Disable progress bars and
    # prefer the locally cached snapshots (resolved below) instead of the Hub.
    os.environ.setdefault("HF_HUB_DISABLE_PROGRESS_BARS", "1")
    os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")


def _load_molparser_class():
    _configure_hf_env()
    module = importlib.import_module("molparser")
    cls = getattr(module, "MolParser", None)
    if cls is None:
        raise ImportError("molparser.MolParser is not exported by the installed package")
    return cls


def _construct_parser(device: str):
    """Instantiate MolParser with the pinned cache/max_length settings."""
    _configure_hf_env()
    cls = _load_molparser_class()
    kwargs = {"cache_dir": str(_cache_dir()), "max_length": MAX_LENGTH, "device": device}
    # Resolve cached snapshots locally.  This avoids Hugging Face Hub calls (and
    # their progress bars, which fail under pythonw.exe) when weights are already
    # present in 40_data/cache/molparser; a missing snapshot still falls through
    # to the normal HF/ModelScope resolution error (no stub is ever returned).
    try:
        weights = _probe_weights()
        rec = Path(weights["recognizer_path"]) if weights.get("recognizer_available") else None
        det = Path(weights["detector_path"]) if weights.get("detector_available") else None
        if rec is not None and rec.is_file():
            kwargs["molparser_model_path"] = str(rec.parent)
        if det is not None and det.is_file():
            kwargs["moldet_image_model_path"] = str(det)
    except Exception:
        pass
    return cls(**kwargs)


def _preferred_device() -> str:
    if _STATE.get("force_cpu"):
        return "cpu"
    override = os.environ.get("CHEMEX_MOLPARSER_DEVICE", "auto").strip().lower()
    if override == "cpu":
        return "cpu"
    return "cuda" if _cuda_available() else "cpu"


def _get_parser(*, require_detector: bool = False):
    with _LOCK:
        if _STATE["parser"] is not None:
            return _STATE["parser"]
        import_ok, import_error = _probe_import()
        if not import_ok:
            raise VisionUnavailable(
                f"MolParser import failed: {import_error}",
                detail={"stage": "import", "import_error": import_error},
            )
        weights = _probe_weights()
        if not weights["recognizer_available"]:
            raise VisionUnavailable(
                "MolParser recognition weights are missing from the local cache; no stub structure was produced",
                detail={"stage": "weights", "cache_dir": str(_cache_dir()), "missing": "recognizer", "probe": weights},
            )
        if require_detector and not weights["detector_available"]:
            raise VisionUnavailable(
                "MolParser detector weights are missing from the local cache; no stub structure was produced",
                detail={"stage": "weights", "cache_dir": str(_cache_dir()), "missing": "detector", "probe": weights},
            )
        attempts = ["cuda", "cpu"] if _preferred_device() == "cuda" else ["cpu"]
        errors: list[dict[str, str]] = []
        for device in attempts:
            try:
                t0 = time.perf_counter()
                parser = _construct_parser(device)
                _STATE.update({"parser": parser, "device": device,
                               "load_seconds": round(time.perf_counter() - t0, 4),
                               "loaded_at": time.time(), "last_error": None,
                               "last_error_detail": None})
                return parser
            except VisionUnavailable:
                raise
            except Exception as exc:
                message = f"{type(exc).__name__}: {exc}"
                errors.append({"device": device, "error": message})
                _STATE["last_error"] = message
                _STATE["last_error_detail"] = {"stage": "construct", "attempts": list(errors)}
                if device == "cuda":
                    _STATE["force_cpu"] = True
        raise VisionUnavailable(
            "MolParser failed to initialise on " + ", ".join(e["device"] for e in errors) + ": " + errors[-1]["error"],
            detail={"stage": "construct", "attempts": errors, "cache_dir": str(_cache_dir())},
        )


def _record_inference_failure(exc: BaseException, device: str | None) -> None:
    _STATE["last_error"] = f"{type(exc).__name__}: {exc}"
    _STATE["last_error_detail"] = {"stage": "inference", "device": device}


def _run_parser(action, *, require_detector: bool):
    """Run ``action(parser)``; on CUDA failure invalidate and retry once on CPU."""
    parser = _get_parser(require_detector=require_detector)
    device = _STATE.get("device")
    try:
        return action(parser)
    except VisionUnavailable:
        raise
    except Exception as exc:
        if device != "cuda":
            _record_inference_failure(exc, device)
            raise VisionUnavailable(
                f"MolParser inference failed on {device}: {type(exc).__name__}: {exc}",
                detail={"stage": "inference", "device": device, "error": f"{type(exc).__name__}: {exc}"},
                cause=exc,
            ) from exc
        _record_inference_failure(exc, "cuda")
        with _LOCK:
            _STATE["parser"] = None
            _STATE["device"] = None
            _STATE["force_cpu"] = True
        try:
            try:
                import torch  # type: ignore
                torch.cuda.empty_cache()
            except Exception:
                pass
            parser = _get_parser(require_detector=require_detector)
            return action(parser)
        except VisionUnavailable:
            raise
        except Exception as exc2:
            _record_inference_failure(exc2, "cpu")
            raise VisionUnavailable(
                f"MolParser inference failed on CUDA ({type(exc).__name__}: {exc}) and on CPU retry ({type(exc2).__name__}: {exc2})",
                detail={"stage": "inference", "device": "cpu", "cuda_error": f"{type(exc).__name__}: {exc}",
                        "cpu_error": f"{type(exc2).__name__}: {exc2}"},
                cause=exc2,
            ) from exc2


# ---------------------------------------------------------------------------
# provider_status / model fingerprints
# ---------------------------------------------------------------------------

def _model_identity() -> dict[str, Any]:
    weights = _probe_weights()
    return {
        "vision_provider": PROVIDER,
        "model_version": _model_version(weights.get("model_revision")),
        "weights_digest": weights.get("weights_digest"),
    }


def model_config() -> dict[str, Any]:
    """Stable three-key fingerprint for ``extraction_key(model_config=...)``."""
    return _model_identity()


def extraction_model_config() -> dict[str, Any]:
    """Alias of :func:`model_config` used by the extraction-key integration helper."""
    return _model_identity()


def augment_extraction_model_config(base: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Return ``{**base, **model_config()}`` so the vision fingerprint joins the key."""
    merged: dict[str, Any] = dict(base or {})
    merged.update(model_config())
    return merged


def provider_status() -> dict[str, Any]:
    """Cheap availability + model fingerprint; never raises (available False instead)."""
    cache = _cache_dir()
    try:
        import_ok, import_error = _probe_import()
        weights = _probe_weights()
        cuda = _cuda_available()
        with _LOCK:
            loaded = _STATE["parser"] is not None
            loaded_device = _STATE["device"] if loaded else None
            load_seconds = _STATE["load_seconds"]
            last_error = _STATE["last_error"]
            last_error_detail = _STATE["last_error_detail"]
            force_cpu = bool(_STATE["force_cpu"])
        errors: list[str] = []
        if not import_ok:
            errors.append(f"molparser import failed: {import_error}")
        if not weights["recognizer_available"]:
            errors.append("recognition weights missing from local cache")
        if not weights["detector_available"]:
            errors.append("detector weights missing from local cache")
        available = bool(import_ok and weights["recognizer_available"] and weights["detector_available"])
        if loaded and loaded_device:
            device = loaded_device
        elif force_cpu or not cuda:
            device = "cpu"
        else:
            device = "cuda"
        return {
            "provider": PROVIDER,
            "available": available,
            "model_version": _model_version(weights.get("model_revision")),
            "model_repo": MODEL_REPO,
            "model_revision": weights.get("model_revision"),
            "detector_repo": DETECTOR_REPO,
            "detector_revision": weights.get("detector_revision"),
            "device": device,
            "cuda": bool(cuda),
            "weights_digest": weights.get("weights_digest"),
            "recognizer_weights_sha256": weights.get("recognizer_sha256"),
            "detector_weights_sha256": weights.get("detector_sha256"),
            "recognizer_weights_path": weights.get("recognizer_path"),
            "detector_weights_path": weights.get("detector_path"),
            "cache_dir": str(cache),
            "max_length": MAX_LENGTH,
            "import_available": bool(import_ok),
            "weights_present": bool(weights["weights_present"]),
            "recognizer_available": bool(weights["recognizer_available"]),
            "detector_available": bool(weights["detector_available"]),
            "loaded": bool(loaded),
            "loaded_device": loaded_device,
            "load_seconds": load_seconds,
            "last_error": last_error,
            "last_error_detail": _json_safe(last_error_detail),
            "reason": "; ".join(errors) if errors else None,
            "errors": errors,
            "capabilities": dict(CAPABILITIES),
        }
    except Exception as exc:  # defensive: provider_status must never raise
        return {
            "provider": PROVIDER, "available": False, "model_version": None, "model_repo": MODEL_REPO,
            "model_revision": None, "detector_repo": DETECTOR_REPO, "detector_revision": None,
            "device": "cpu", "cuda": False, "weights_digest": None, "cache_dir": str(cache),
            "max_length": MAX_LENGTH, "import_available": False, "weights_present": False,
            "recognizer_available": False, "detector_available": False, "loaded": False,
            "loaded_device": None, "load_seconds": None, "last_error": None, "last_error_detail": None,
            "reason": f"provider_status failed: {type(exc).__name__}: {exc}",
            "errors": [f"{type(exc).__name__}: {exc}"], "capabilities": dict(CAPABILITIES),
        }


# ---------------------------------------------------------------------------
# image input helpers
# ---------------------------------------------------------------------------

def _read_image_input(value: Any) -> tuple[bytes, Any, str | None, str]:
    """Return (original bytes, PIL image or None, source path or None, input kind)."""
    from PIL import Image

    if isinstance(value, Image.Image):
        buf = io.BytesIO()
        value.save(buf, format="PNG")
        data = buf.getvalue()
        return data, value.copy(), None, "pil"
    if isinstance(value, (bytes, bytearray, memoryview)):
        data = bytes(value)
        if not data:
            raise ValueError("image bytes are empty")
        return data, None, None, "bytes"
    if isinstance(value, (str, os.PathLike)):
        path = Path(value).expanduser()
        if not path.is_file():
            raise FileNotFoundError(f"image path does not exist: {path}")
        data = path.read_bytes()
        if not data:
            raise ValueError(f"image file is empty: {path}")
        return data, None, str(path), "path"
    raise TypeError(f"unsupported image input type: {type(value).__name__}")


def _open_image(data: bytes):
    from PIL import Image
    image = Image.open(io.BytesIO(data))
    image.load()
    return image


# ---------------------------------------------------------------------------
# result normalisation
# ---------------------------------------------------------------------------

def _capabilities(rec_only: bool) -> dict[str, Any]:
    if rec_only:
        return {"mode": "single_molecule", "rec_only": True, "single_molecule": True, "multi_object": False,
                "bbox": False, "page_bbox": False, "role_hint": False, "markush": True, "esmiles": True, "stub": False}
    return {"mode": "scheme", "rec_only": False, "single_molecule": False, "multi_object": True,
            "bbox": True, "page_bbox": True, "role_hint": True, "markush": True, "esmiles": True, "stub": False}


def _field(result: Any, key: str, default: Any = None) -> Any:
    if isinstance(result, Mapping):
        return result.get(key, default)
    return getattr(result, key, default)


def _raw_of(result: Any) -> dict[str, Any]:
    to_dict = getattr(result, "to_dict", None)
    if callable(to_dict):
        try:
            raw = to_dict()
            if isinstance(raw, Mapping):
                return _json_safe(dict(raw))
        except Exception:
            pass
    if isinstance(result, Mapping):
        return _json_safe(dict(result))
    fields = ("source", "input_index", "page_index", "bbox", "confidence", "raw_caption", "caption",
              "smi", "esmi", "cxsmiles", "markush", "sru", "groups")
    raw = {name: getattr(result, name) for name in fields if hasattr(result, name)}
    return _json_safe(raw)


def _float_or_none(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except Exception:
        return None
    return number if math.isfinite(number) else None


def _bbox_list(value: Any) -> list[float] | None:
    if value is None:
        return None
    try:
        seq = list(value)
    except Exception:
        return None
    if len(seq) != 4:
        return None
    try:
        nums = [float(v) for v in seq]
    except Exception:
        return None
    if not all(math.isfinite(v) for v in nums):
        return None
    if nums[2] <= nums[0] or nums[3] <= nums[1]:
        return None
    return nums


def _object_base(result: Any, *, index: int, identity: Mapping[str, Any], input_sha256: str, rec_only: bool) -> dict[str, Any]:
    smi = _field(result, "smi")
    esmi = _field(result, "esmi")
    if smi in (None, ""):
        smi = _field(result, "smiles") or ""
    if esmi in (None, ""):
        esmi = _field(result, "esmiles") or ""
    confidence = _float_or_none(_field(result, "confidence"))
    return {
        "object_index": index,
        "provider": PROVIDER,
        "model_version": identity.get("model_version"),
        "weights_digest": identity.get("weights_digest"),
        "input_sha256": input_sha256,
        "smiles": str(smi or ""),
        "esmiles": str(esmi or ""),
        "confidence": confidence,
        "markush": bool(_field(result, "markush", False)),
        "sru": bool(_field(result, "sru", False)),
        "groups": _json_safe(_field(result, "groups")),
        "cxsmiles": _field(result, "cxsmiles") or "",
        "caption": _field(result, "caption") or "",
        "raw_caption": _field(result, "raw_caption") or "",
        "raw": _raw_of(result),
        "capabilities": _capabilities(rec_only),
    }


# ---------------------------------------------------------------------------
# recognize_molecule (rec_only=True)
# ---------------------------------------------------------------------------

def recognize_molecule(image_bytes_or_path: Any) -> dict[str, Any]:
    """Recognise ONE molecule from a clean crop (MolParser ``rec_only=True``).

    Accepts raw image bytes or a local path.  Returns a self-contained canonical
    result dict.  Any import / weights / inference failure raises
    :class:`VisionUnavailable` with ``code="MODEL_UNAVAILABLE"`` -- never a stub.
    """
    data, pil_image, source_path, input_kind = _read_image_input(image_bytes_or_path)
    image = pil_image if pil_image is not None else _open_image(data)
    width, height = image.size
    input_sha256 = _sha256_bytes(data)

    def action(parser):
        return list(parser.parse_image(image, rec_only=True) or [])

    results = _run_parser(action, require_detector=False)
    if not results:
        raise VisionUnavailable(
            "MolParser returned no structure for this image; no stub structure was produced",
            detail={"stage": "inference", "reason": "empty_result", "input_sha256": input_sha256},
        )
    identity = _model_identity()
    result = results[0]
    payload = _object_base(result, index=0, identity=identity, input_sha256=input_sha256, rec_only=True)
    if not payload["smiles"]:
        raise VisionUnavailable(
            "MolParser returned an empty SMILES for this image; no stub structure was produced",
            detail={"stage": "inference", "reason": "empty_smiles", "input_sha256": input_sha256},
        )
    payload.update({
        "input_kind": input_kind,
        "image_width": int(width),
        "image_height": int(height),
        "bbox": None,
        "bbox_local_px": None,
        "bbox_local_norm": None,
        "bbox_norm": None,
        "bbox_pdf_points": None,
        "role_hint": None,
        "result_count": len(results),
        "warnings": ([] if len(results) == 1 else [f"MolParser returned {len(results)} results; first one used"]),
    })
    if source_path is not None:
        payload["input_path"] = source_path
    return payload


# ---------------------------------------------------------------------------
# recognize_scheme (rec_only=False, detector + recognizer + bbox mapping)
# ---------------------------------------------------------------------------

def _dims_from(obj: Any) -> tuple[float, float] | None:
    if not isinstance(obj, Mapping):
        return None
    for wk, hk in (("width", "height"), ("page_width", "page_height"), ("width_pt", "height_pt")):
        w = _float_or_none(obj.get(wk))
        h = _float_or_none(obj.get(hk))
        if w and h and w > 0 and h > 0:
            return w, h
    return None


def _page_matches(a: Any, b: Any) -> bool:
    if a is None or b is None:
        return False
    if a == b:
        return True
    try:
        return int(a) == int(b)
    except Exception:
        return str(a).strip() == str(b).strip()


def _resolve_page_dims(scheme: Mapping[str, Any], page_meta: Any) -> tuple[float, float] | None:
    """Best-effort lookup of page width/height (PDF points) from caller metadata."""
    page_no = scheme.get("page")
    candidates: list[tuple[float, float]] = []
    if isinstance(page_meta, Mapping):
        d = _dims_from(page_meta)
        if d: candidates.append(d)
        pages = page_meta.get("pages")
        if isinstance(pages, (list, tuple)):
            matched = [p for p in pages if isinstance(p, Mapping) and _page_matches(p.get("page"), page_no)]
            for p in matched:
                d = _dims_from(p)
                if d: candidates.append(d)
        nested = page_meta.get("page")
        if isinstance(nested, Mapping):
            d = _dims_from(nested)
            if d: candidates.append(d)
    elif isinstance(page_meta, (list, tuple)):
        for p in page_meta:
            if isinstance(p, Mapping) and _page_matches(p.get("page"), page_no):
                d = _dims_from(p)
                if d: candidates.append(d)
                break
    d = _dims_from(scheme)
    if d: candidates.append(d)
    if candidates:
        return candidates[0]
    # derive page size from crop points <-> crop norm (both TOPLEFT page coords)
    pts = _bbox_list(scheme.get("bbox_pdf_points"))
    norm = _bbox_list(scheme.get("bbox_norm"))
    if pts and norm:
        span_x = norm[2] - norm[0]
        span_y = norm[3] - norm[1]
        if span_x > 1e-9 and span_y > 1e-9:
            return (pts[2] - pts[0]) / span_x, (pts[3] - pts[1]) / span_y
    return None


def _resolve_scheme_image_path(scheme: Mapping[str, Any], page_meta: Any) -> Path:
    raw = scheme.get("image_path") or scheme.get("image") or scheme.get("path")
    if not raw:
        raise ValueError("scheme['image_path'] is required")
    path = Path(str(raw)).expanduser()
    if path.is_absolute():
        return path
    bases: list[Path] = []
    for source in (page_meta, scheme):
        if not isinstance(source, Mapping):
            continue
        for key in ("doc_dir", "document_dir", "parse_dir", "assets_dir", "asset_dir", "base_dir",
                    "root_dir", "image_root", "image_dir", "root"):
            value = source.get(key)
            if isinstance(value, (str, os.PathLike)) and str(value).strip():
                bases.append(Path(str(value)).expanduser())
        for key in ("document_assets_path", "assets_path", "doc_assets_path"):
            value = source.get(key)
            if isinstance(value, (str, os.PathLike)) and str(value).strip():
                bases.append(Path(str(value)).expanduser().parent)
    bases.append(Path.cwd())
    seen: set[str] = set()
    for base in bases:
        key = str(base)
        if key in seen:
            continue
        seen.add(key)
        candidate = base / path
        if candidate.is_file():
            return candidate
    return path


def _clamp(value: float, lo: float, hi: float) -> float:
    return lo if value < lo else hi if value > hi else value


def _clamp_bbox(bbox: Sequence[float], xmax: float, ymax: float) -> list[float]:
    x0 = _clamp(float(bbox[0]), 0.0, xmax)
    y0 = _clamp(float(bbox[1]), 0.0, ymax)
    x1 = _clamp(float(bbox[2]), 0.0, xmax)
    y1 = _clamp(float(bbox[3]), 0.0, ymax)
    if x1 < x0: x0, x1 = x1, x0
    if y1 < y0: y0, y1 = y1, y0
    return [x0, y0, x1, y1]


def _crop_geometry(scheme: Mapping[str, Any], page_dims: tuple[float, float] | None, warnings: list[str]):
    """Return (crop_pts, crop_norm) in page TOPLEFT coordinates; fill missing side if possible."""
    pts = _bbox_list(scheme.get("bbox_pdf_points"))
    norm = _bbox_list(scheme.get("bbox_norm"))
    if pts is None and norm is not None and page_dims is not None:
        pw, ph = page_dims
        pts = [norm[0] * pw, norm[1] * ph, norm[2] * pw, norm[3] * ph]
    if norm is None and pts is not None and page_dims is not None:
        pw, ph = page_dims
        norm = [pts[0] / pw, pts[1] / ph, pts[2] / pw, pts[3] / ph]
    if norm is not None:
        norm = [_clamp(v, 0.0, 1.0) for v in norm]
        if norm[2] <= norm[0] or norm[3] <= norm[1]:
            warnings.append("scheme_bbox_norm_degenerate")
            norm = None
    if pts is not None and page_dims is not None:
        pw, ph = page_dims
        if pts[0] < 0 or pts[1] < 0 or pts[2] > pw + 1e-6 or pts[3] > ph + 1e-6:
            warnings.append("scheme_bbox_pdf_points_outside_page")
        pts = [_clamp(pts[0], 0.0, pw), _clamp(pts[1], 0.0, ph), _clamp(pts[2], 0.0, pw), _clamp(pts[3], 0.0, ph)]
    if pts is None and norm is None:
        warnings.append("scheme_crop_bbox_missing")
    return pts, norm


def _map_bbox(local_px: Sequence[float], width: float, height: float,
              crop_pts: Sequence[float] | None, crop_norm: Sequence[float] | None,
              page_dims: tuple[float, float] | None) -> dict[str, Any]:
    """Map a local pixel bbox (TOPLEFT) into page-level TOPLEFT norm + points."""
    local = _clamp_bbox(local_px, width, height)
    local_norm = [round(local[0] / width, 6), round(local[1] / height, 6),
                  round(local[2] / width, 6), round(local[3] / height, 6)]
    page_norm = None
    page_pts = None
    if crop_norm is not None:
        cx0, cy0, cx1, cy1 = (float(v) for v in crop_norm)
        page_norm = [round(_clamp(cx0 + local_norm[0] * (cx1 - cx0), 0.0, 1.0), 6),
                     round(_clamp(cy0 + local_norm[1] * (cy1 - cy0), 0.0, 1.0), 6),
                     round(_clamp(cx0 + local_norm[2] * (cx1 - cx0), 0.0, 1.0), 6),
                     round(_clamp(cy0 + local_norm[3] * (cy1 - cy0), 0.0, 1.0), 6)]
    if crop_pts is not None:
        px0, py0, px1, py1 = (float(v) for v in crop_pts)
        page_pts = [round(px0 + local_norm[0] * (px1 - px0), 4),
                    round(py0 + local_norm[1] * (py1 - py0), 4),
                    round(px0 + local_norm[2] * (px1 - px0), 4),
                    round(py0 + local_norm[3] * (py1 - py0), 4)]
        if page_dims is not None:
            pw, ph = page_dims
            page_pts = [_clamp(page_pts[0], 0.0, pw), _clamp(page_pts[1], 0.0, ph),
                        _clamp(page_pts[2], 0.0, pw), _clamp(page_pts[3], 0.0, ph)]
    if page_norm is None and page_pts is not None and page_dims is not None:
        pw, ph = page_dims
        page_norm = [round(_clamp(page_pts[0] / pw, 0.0, 1.0), 6), round(_clamp(page_pts[1] / ph, 0.0, 1.0), 6),
                     round(_clamp(page_pts[2] / pw, 0.0, 1.0), 6), round(_clamp(page_pts[3] / ph, 0.0, 1.0), 6)]
    if page_pts is None and page_norm is not None and page_dims is not None:
        pw, ph = page_dims
        page_pts = [round(page_norm[0] * pw, 4), round(page_norm[1] * ph, 4),
                    round(page_norm[2] * pw, 4), round(page_norm[3] * ph, 4)]
    return {"bbox": local, "bbox_local_px": list(local), "bbox_local_norm": local_norm,
            "bbox_norm": page_norm, "bbox_pdf_points": page_pts}


def assign_role_hints(bboxes: Sequence[Sequence[float] | None], image_size: tuple[float, float]) -> list[str]:
    """Provisional geometric role hint: reactant / product / reagent.

    This is NOT a chemistry classifier.  Small label-sized detections are
    ``reagent``; within a horizontal row (clustered by y-centre) the right-most
    large object is ``product`` and the rest are ``reactant``.  It is meant to
    seed a reviewer-facing candidate list, never to write payload directly.
    """
    width, height = float(image_size[0]), float(image_size[1])
    n = len(bboxes)
    hints = ["reactant"] * n
    valid = [(i, b) for i, b in enumerate(bboxes) if b is not None and len(b) == 4]
    if not valid:
        return hints
    areas = {i: max(0.0, (b[2] - b[0]) * (b[3] - b[1])) for i, b in valid}
    image_area = max(width * height, 1.0)
    # row clustering by y-centre, then left-to-right inside each row
    rows: list[list[tuple[int, Sequence[float]]]] = []
    for i, b in sorted(valid, key=lambda item: (item[1][1] + item[1][3]) / 2.0):
        cy = (b[1] + b[3]) / 2.0
        if rows:
            prev = rows[-1]
            prev_cy = sum((pb[1] + pb[3]) / 2.0 for _, pb in prev) / len(prev)
            if abs(cy - prev_cy) <= 0.22 * height:
                prev.append((i, b))
                continue
        rows.append([(i, b)])
    for row in rows:
        row.sort(key=lambda item: (item[1][0] + item[1][2]) / 2.0)
        for pos, (i, b) in enumerate(row):
            area_frac = areas[i] / image_area
            if area_frac < 0.012:
                hints[i] = "reagent"
            elif pos == len(row) - 1 and len(row) >= 2:
                hints[i] = "product"
            elif (b[0] + b[2]) / 2.0 >= 0.62 * width:
                hints[i] = "product"
            else:
                hints[i] = "reactant"
    return hints


def recognize_scheme(scheme: Mapping[str, Any], page_meta: Any = None) -> dict[str, Any]:
    """Recognise all molecules in one Scheme crop (MolParser ``rec_only=False``).

    ``scheme`` needs ``image_path`` plus (ideally) ``bbox_pdf_points`` /
    ``bbox_norm`` / ``page`` from ``document_assets.json``.  Relative
    ``image_path`` values are resolved against ``page_meta`` directory hints
    (``doc_dir`` / ``parse_dir`` / ``document_assets_path`` ...) and then cwd.

    Returns an envelope dict; ``result["objects"]`` is the list of objects, each
    carrying local pixel bbox + page-level TOPLEFT ``bbox_norm`` /
    ``bbox_pdf_points``, ``role_hint``, SMILES/E-SMILES, confidence, provenance.
    Zero detections is a valid empty result (``objects == []``), never a stub.
    """
    if not isinstance(scheme, Mapping):
        raise TypeError("scheme must be a mapping (one item from document_assets['schemes'])")
    path = _resolve_scheme_image_path(scheme, page_meta)
    if not path.is_file():
        raise FileNotFoundError(f"scheme image not found: {path}")
    data = path.read_bytes()
    if not data:
        raise ValueError(f"scheme image is empty: {path}")
    image = _open_image(data)
    width, height = image.size
    input_sha256 = _sha256_bytes(data)
    page = scheme.get("page")
    try:
        page = int(page) if page is not None else None
    except Exception:
        pass

    warnings: list[str] = []
    page_dims = _resolve_page_dims(scheme, page_meta)
    crop_pts, crop_norm = _crop_geometry(scheme, page_dims, warnings)
    declared_w = _float_or_none(scheme.get("width_px"))
    declared_h = _float_or_none(scheme.get("height_px"))
    if declared_w and declared_h and (abs(declared_w - width) > 0.5 or abs(declared_h - height) > 0.5):
        warnings.append(f"scheme_metadata_size_mismatch: metadata={int(declared_w)}x{int(declared_h)} image={width}x{height}")

    def action(parser):
        return list(parser.parse_image(image, rec_only=False) or [])

    raw_results = _run_parser(action, require_detector=True)
    identity = _model_identity()

    parsed: list[tuple[int, Any, list[float] | None]] = []
    for raw_index, result in enumerate(raw_results):
        local = _bbox_list(_field(result, "bbox"))
        if local is not None:
            local = _clamp_bbox(local, float(width), float(height))
        parsed.append((raw_index, result, local))
    hints = assign_role_hints([item[2] for item in parsed], (width, height))

    objects: list[dict[str, Any]] = []
    for pos, (raw_index, result, local) in enumerate(parsed):
        base = _object_base(result, index=len(objects), identity=identity, input_sha256=input_sha256, rec_only=False)
        if not base["smiles"]:
            warnings.append(f"dropped_empty_smiles_detection: raw_index={raw_index}")
            continue
        base["page"] = page
        base["role_hint"] = hints[pos] if pos < len(hints) else "reactant"
        base["role_hint_source"] = "heuristic_bbox_layout_v1"
        if local is None:
            base.update({"bbox": None, "bbox_local_px": None, "bbox_local_norm": None,
                         "bbox_norm": None, "bbox_pdf_points": None})
            warnings.append(f"detection_without_bbox: raw_index={raw_index}")
        else:
            mapped = _map_bbox(local, float(width), float(height), crop_pts, crop_norm, page_dims)
            base.update(mapped)
            if mapped["bbox_norm"] is None:
                warnings.append(f"page_bbox_norm_unavailable: raw_index={raw_index}")
            if mapped["bbox_pdf_points"] is None:
                warnings.append(f"page_bbox_pdf_points_unavailable: raw_index={raw_index}")
        objects.append(base)

    role_counts: dict[str, int] = {}
    for obj in objects:
        role_counts[obj["role_hint"]] = role_counts.get(obj["role_hint"], 0) + 1

    return {
        "provider": PROVIDER,
        "model_version": identity.get("model_version"),
        "weights_digest": identity.get("weights_digest"),
        "input_sha256": input_sha256,
        "scheme_id": scheme.get("scheme_id"),
        "picture_id": scheme.get("picture_id"),
        "page": page,
        "image_path": str(path),
        "image_width": int(width),
        "image_height": int(height),
        "page_width": page_dims[0] if page_dims else None,
        "page_height": page_dims[1] if page_dims else None,
        "crop_bbox_pdf_points": crop_pts,
        "crop_bbox_norm": crop_norm,
        "objects": objects,
        "count": len(objects),
        "detected_count": len(raw_results),
        "role_counts": role_counts,
        "warnings": warnings,
        "capabilities": _capabilities(False),
    }


def recognize_scheme_objects(scheme: Mapping[str, Any], page_meta: Any = None) -> list[dict[str, Any]]:
    """Convenience wrapper returning just ``recognize_scheme(...)["objects"]``."""
    return recognize_scheme(scheme, page_meta)["objects"]
