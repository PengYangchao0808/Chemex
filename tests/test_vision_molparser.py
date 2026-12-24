"""Unit tests for chemex.vision_molparser (fake parser, no weights loaded by default).

The real W440 smoke lives at the bottom behind CHEMEX_RUN_VISION_INTEGRATION=1.
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from PIL import Image

from chemex import vision_molparser as vm

WORKSPACE = Path(__file__).resolve().parents[3]
W440_MAIN = WORKSPACE / "data" / "reactions" / "parsed_raw" / "b28a0b5f7a78617818e95c01384541b0322d72d9604bd0f31522b7da2d85f2b2"


@pytest.fixture(autouse=True)
def _clean_state(monkeypatch):
    monkeypatch.delenv("CHEMEX_MOLPARSER_CACHE_DIR", raising=False)
    monkeypatch.delenv("CHEMEX_MOLPARSER_DEVICE", raising=False)
    vm.reset_provider_state()
    yield
    vm.reset_provider_state()


def _png_bytes(w=64, h=32, color="white"):
    img = Image.new("RGB", (w, h), color)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


@pytest.fixture
def fake_cache(tmp_path, monkeypatch):
    """Tiny on-disk HF cache layout; no real weights are read."""
    cache = tmp_path / "molparser"
    entries = [
        ("UniParser/MolParser-Mobile-V2", "a" * 40, "model.safetensors", b"fake-recognizer-weights"),
        ("UniParser/MolDetv2", "b" * 40, "moldet_v2_yolo11n_640_general.pt", b"fake-detector-weights"),
    ]
    for repo, rev, filename, payload in entries:
        base = cache / ("models--" + repo.replace("/", "--"))
        snap = base / "snapshots" / rev
        snap.mkdir(parents=True)
        (snap / filename).write_bytes(payload)
        (base / "refs").mkdir()
        (base / "refs" / "main").write_text(rev, encoding="utf-8")
    monkeypatch.setattr(vm, "CACHE_DIR", cache)
    monkeypatch.setattr(vm, "_cuda_available", lambda: False)
    monkeypatch.setattr(vm, "_probe_import", lambda: (True, None))
    return cache


class FakeResult:
    def __init__(self, smi="CCO", esmi="CCO", bbox=None, confidence=None, markush=False, sru=False, groups="", **extra):
        self.smi = smi
        self.esmi = esmi
        self.bbox = bbox
        self.confidence = confidence
        self.markush = markush
        self.sru = sru
        self.groups = groups
        self.cxsmiles = extra.pop("cxsmiles", "")
        self.caption = extra.pop("caption", "")
        self.raw_caption = extra.pop("raw_caption", "")
        self.source = "PIL.Image"
        self.input_index = 0
        self.page_index = None
        self.extra = extra

    def to_dict(self):
        return {"source": self.source, "input_index": 0, "page_index": None, "bbox": self.bbox,
                "confidence": self.confidence, "raw_caption": self.raw_caption, "caption": self.caption,
                "smi": self.smi, "esmi": self.esmi, "cxsmiles": self.cxsmiles, "markush": self.markush,
                "sru": self.sru, "groups": self.groups}


class FakeParser:
    def __init__(self, results=None, error=None, delay=0.0):
        self.results = [] if results is None else results
        self.error = error
        self.delay = delay
        self.calls = []

    def parse_image(self, image, *, rec_only=True):
        if self.delay:
            time.sleep(self.delay)
        self.calls.append({"size": image.size, "rec_only": rec_only})
        if self.error is not None:
            raise self.error
        return list(self.results) if not rec_only else list(self.results)[:1]


def _install(monkeypatch, parser, devices=None):
    construct_calls = []
    if devices is None:
        devices = {"cuda": parser, "cpu": parser}
    def construct(device):
        construct_calls.append(device)
        value = devices.get(device, parser)
        if isinstance(value, Exception):
            raise value
        return value
    monkeypatch.setattr(vm, "_construct_parser", construct)
    return construct_calls


def _scheme(image_path, **overrides):
    scheme = {"scheme_id": "scheme-003", "picture_id": "picture-003", "page": 3,
              "bbox_pdf_points": [250.0, 100.0, 750.0, 350.0],
              "bbox_norm": [0.25, 0.2, 0.75, 0.7],
              "image_path": str(image_path), "width_px": 1000, "height_px": 500}
    scheme.update(overrides)
    return scheme


def _write_scheme_image(tmp_path, w=1000, h=500):
    path = tmp_path / "schemes" / "picture-003.png"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(_png_bytes(w, h))
    return path


# ---------------------------------------------------------------------------
# provider_status / model_config
# ---------------------------------------------------------------------------

def test_import_is_lazy_and_provider_status_reports_model_identity(fake_cache, monkeypatch):
    def boom(*args, **kwargs):
        raise AssertionError("provider_status/model_config must not construct MolParser")
    monkeypatch.setattr(vm, "_construct_parser", boom)
    status = vm.provider_status()
    for key in ("available", "model_version", "device", "cuda", "weights_digest", "model_repo", "cache_dir"):
        assert key in status
    assert status["available"] is True
    assert status["cuda"] is False and status["device"] == "cpu"
    assert status["model_repo"] == "UniParser/MolParser-Mobile-V2"
    assert status["model_version"] == "UniParser/MolParser-Mobile-V2@" + "a" * 12
    assert status["cache_dir"] == str(fake_cache)
    assert status["loaded"] is False
    assert len(status["weights_digest"]) == 64
    assert vm._STATE["parser"] is None
    # model_config must not construct the parser either
    cfg = vm.model_config()
    assert set(cfg) == {"vision_provider", "model_version", "weights_digest"}
    assert cfg["vision_provider"] == "molparser"
    assert cfg["model_version"] == status["model_version"]
    assert cfg["weights_digest"] == status["weights_digest"]
    assert vm.extraction_model_config() == cfg
    merged = vm.augment_extraction_model_config({"provider": "heuristic", "m": 1})
    assert merged["provider"] == "heuristic" and merged["m"] == 1
    assert merged["vision_provider"] == "molparser"


def test_weights_digest_is_content_addressed(fake_cache):
    first = vm.model_config()
    weight = fake_cache / "models--UniParser--MolParser-Mobile-V2" / "snapshots" / ("a" * 40) / "model.safetensors"
    weight.write_bytes(b"fake-recognizer-weights-CHANGED")
    second = vm.model_config()
    assert first["weights_digest"] != second["weights_digest"]
    assert first["model_version"] == second["model_version"]
    rec_sha = hashlib.sha256(b"fake-recognizer-weights").hexdigest()
    det_sha = hashlib.sha256(b"fake-detector-weights").hexdigest()
    expected = hashlib.sha256(("chemex-vision-molparser-weights-v1\nrecognizer=" + rec_sha + "\ndetector=" + det_sha + "\n").encode("ascii")).hexdigest()
    assert first["weights_digest"] == expected


def test_provider_status_never_raises_when_cache_missing_or_import_fails(tmp_path, monkeypatch):
    monkeypatch.setattr(vm, "CACHE_DIR", tmp_path / "empty-cache")
    monkeypatch.setattr(vm, "_cuda_available", lambda: False)
    monkeypatch.setattr(vm, "_probe_import", lambda: (True, None))
    status = vm.provider_status()
    assert status["available"] is False
    assert status["weights_digest"] is None
    assert status["recognizer_available"] is False
    assert "weights" in (status["reason"] or "")
    with pytest.raises(vm.VisionUnavailable) as excinfo:
        vm.recognize_molecule(_png_bytes())
    assert excinfo.value.code == "MODEL_UNAVAILABLE"
    assert "stub" in str(excinfo.value).lower()
    # import failure is also non-fatal for provider_status
    monkeypatch.setattr(vm, "_probe_import", lambda: (False, "ImportError: simulated"))
    status2 = vm.provider_status()
    assert status2["available"] is False
    assert status2["import_available"] is False
    assert "import" in (status2["reason"] or "")
    with pytest.raises(vm.VisionUnavailable) as excinfo2:
        vm.recognize_molecule(_png_bytes())
    assert excinfo2.value.code == "MODEL_UNAVAILABLE"


# ---------------------------------------------------------------------------
# recognize_molecule (rec_only=True)
# ---------------------------------------------------------------------------

def test_recognize_molecule_returns_canonical_result(fake_cache, monkeypatch):
    result = FakeResult(smi="CCO", esmi="CCO", confidence=0.93, markush=False,
                        groups="<a>0:R</a>", caption="ethanol", raw_caption="CCO")
    parser = FakeParser([result])
    calls = _install(monkeypatch, parser)
    png = _png_bytes(64, 32)
    out = vm.recognize_molecule(png)
    assert out["provider"] == "molparser"
    assert out["smiles"] == "CCO" and out["esmiles"] == "CCO"
    assert out["confidence"] == 0.93
    assert out["model_version"] == "UniParser/MolParser-Mobile-V2@" + "a" * 12
    assert out["input_sha256"] == hashlib.sha256(png).hexdigest()
    assert out["raw"]["smi"] == "CCO" and out["raw"]["confidence"] == 0.93
    assert out["capabilities"]["stub"] is False
    assert out["capabilities"]["single_molecule"] is True
    assert out["capabilities"]["mode"] == "single_molecule"
    assert out["image_width"] == 64 and out["image_height"] == 32
    assert out["bbox"] is None and out["role_hint"] is None
    assert parser.calls == [{"size": (64, 32), "rec_only": True}]
    assert calls == ["cpu"]
    assert out["result_count"] == 1
    # path input yields the same content hash and kind marker
    path = fake_cache.parent / "molecule.png"
    path.write_bytes(png)
    out2 = vm.recognize_molecule(str(path))
    assert out2["input_sha256"] == out["input_sha256"]
    assert out2["input_kind"] == "path"
    assert out2["smiles"] == "CCO"


def test_recognize_molecule_empty_or_broken_never_returns_stub(fake_cache, monkeypatch):
    parser = FakeParser([])
    _install(monkeypatch, parser)
    with pytest.raises(vm.VisionUnavailable) as excinfo:
        vm.recognize_molecule(_png_bytes())
    assert excinfo.value.code == "MODEL_UNAVAILABLE"
    assert excinfo.value.detail["reason"] == "empty_result"
    assert "stub" in str(excinfo.value).lower()
    # an empty SMILES from the model is also treated as unavailable, not a stub
    parser.results = [FakeResult(smi="", esmi="")]
    with pytest.raises(vm.VisionUnavailable) as excinfo2:
        vm.recognize_molecule(_png_bytes())
    assert excinfo2.value.code == "MODEL_UNAVAILABLE"
    assert excinfo2.value.detail["reason"] == "empty_smiles"


def test_recognize_molecule_parser_error_is_wrapped(fake_cache, monkeypatch):
    _install(monkeypatch, FakeParser(error=RuntimeError("boom-inference")))
    with pytest.raises(vm.VisionUnavailable) as excinfo:
        vm.recognize_molecule(_png_bytes())
    assert excinfo.value.code == "MODEL_UNAVAILABLE"
    assert "boom-inference" in str(excinfo.value)
    assert excinfo.value.detail["stage"] == "inference"


def test_recognize_molecule_validates_input_without_calling_model(fake_cache, monkeypatch):
    called = _install(monkeypatch, FakeParser([FakeResult()]))
    with pytest.raises(ValueError):
        vm.recognize_molecule(b"")
    with pytest.raises(FileNotFoundError):
        vm.recognize_molecule("definitely-missing-image.png")
    with pytest.raises(TypeError):
        vm.recognize_molecule(None)
    assert called == []


def test_cuda_inference_failure_falls_back_to_cpu(fake_cache, monkeypatch):
    monkeypatch.setattr(vm, "_cuda_available", lambda: True)
    cuda_parser = FakeParser(error=RuntimeError("CUDA out of memory"))
    cpu_parser = FakeParser([FakeResult(smi="CCN")])
    calls = _install(monkeypatch, cpu_parser, devices={"cuda": cuda_parser, "cpu": cpu_parser})
    out = vm.recognize_molecule(_png_bytes())
    assert out["smiles"] == "CCN"
    assert calls == ["cuda", "cpu"]
    status = vm.provider_status()
    assert status["device"] == "cpu" and status["loaded"] is True
    assert status["loaded_device"] == "cpu"


def test_cuda_construction_failure_falls_back_to_cpu(fake_cache, monkeypatch):
    monkeypatch.setattr(vm, "_cuda_available", lambda: True)
    cpu_parser = FakeParser([FakeResult(smi="CCCl")])
    calls = _install(monkeypatch, cpu_parser, devices={"cuda": RuntimeError("no CUDA driver"), "cpu": cpu_parser})
    out = vm.recognize_molecule(_png_bytes())
    assert out["smiles"] == "CCCl"
    assert calls == ["cuda", "cpu"]


def test_both_cuda_and_cpu_fail_raises_vision_unavailable(fake_cache, monkeypatch):
    monkeypatch.setattr(vm, "_cuda_available", lambda: True)
    bad = FakeParser(error=RuntimeError("inference dead"))
    calls = _install(monkeypatch, bad)
    with pytest.raises(vm.VisionUnavailable) as excinfo:
        vm.recognize_molecule(_png_bytes())
    assert excinfo.value.code == "MODEL_UNAVAILABLE"
    assert calls == ["cuda", "cpu"]
    assert "CUDA" in str(excinfo.value) and "CPU" in str(excinfo.value)


def test_singleton_is_thread_safe(fake_cache, monkeypatch):
    parser = FakeParser([FakeResult(smi="CCO")], delay=0.01)
    constructions = []
    lock = threading.Lock()
    def construct(device):
        time.sleep(0.05)
        with lock:
            constructions.append(device)
        return parser
    monkeypatch.setattr(vm, "_construct_parser", construct)
    png = _png_bytes()
    with ThreadPoolExecutor(max_workers=8) as pool:
        outs = list(pool.map(lambda _: vm.recognize_molecule(png), range(16)))
    assert len(outs) == 16 and all(o["smiles"] == "CCO" for o in outs)
    assert constructions == ["cpu"]
    assert vm._STATE["parser"] is parser


# ---------------------------------------------------------------------------
# recognize_scheme (rec_only=False) + bbox mapping
# ---------------------------------------------------------------------------

def test_recognize_scheme_maps_local_px_to_page_top_left_bbox(fake_cache, monkeypatch, tmp_path):
    image_path = _write_scheme_image(tmp_path)
    results = [
        FakeResult(smi="CCO", esmi="CCO", bbox=[100, 50, 300, 200], confidence=0.91),
        FakeResult(smi="CCN", esmi="CCN", bbox=[790, 100, 990, 250], confidence=0.81),
        FakeResult(smi="CCCl", esmi="CCCl", bbox=[450, 10, 500, 40], confidence=0.52),
    ]
    parser = FakeParser(results)
    calls = _install(monkeypatch, parser)
    scheme = _scheme(image_path)
    page_meta = {"page": 3, "width": 1000.0, "height": 500.0}
    out = vm.recognize_scheme(scheme, page_meta=page_meta)
    assert out["provider"] == "molparser"
    assert out["count"] == 3 and len(out["objects"]) == 3 == out["detected_count"]
    assert out["page"] == 3 and out["scheme_id"] == "scheme-003"
    assert out["image_width"] == 1000 and out["image_height"] == 500
    assert out["page_width"] == 1000.0 and out["page_height"] == 500.0
    assert out["crop_bbox_pdf_points"] == [250.0, 100.0, 750.0, 350.0]
    assert out["crop_bbox_norm"] == [0.25, 0.2, 0.75, 0.7]
    assert out["input_sha256"] == hashlib.sha256(image_path.read_bytes()).hexdigest()
    assert out["capabilities"]["stub"] is False
    assert out["capabilities"]["mode"] == "scheme"
    assert parser.calls == [{"size": (1000, 500), "rec_only": False}]
    assert calls == ["cpu"]

    first = out["objects"][0]
    assert first["bbox"] == [100.0, 50.0, 300.0, 200.0]
    assert first["bbox_local_px"] == [100.0, 50.0, 300.0, 200.0]
    assert first["bbox_local_norm"] == [0.1, 0.1, 0.3, 0.4]
    # page_x = crop_x0 + local_x / w * (crop_x1 - crop_x0), TOPLEFT (no y flip)
    assert first["bbox_norm"] == [0.3, 0.25, 0.4, 0.4]
    assert first["bbox_pdf_points"] == [300.0, 125.0, 400.0, 200.0]
    assert first["smiles"] == "CCO" and first["esmiles"] == "CCO"
    assert first["confidence"] == 0.91
    assert first["model_version"] == out["model_version"]
    assert first["input_sha256"] == out["input_sha256"]
    assert first["raw"]["bbox"] == [100, 50, 300, 200]
    assert first["page"] == 3
    assert first["provider"] == "molparser"
    assert first["capabilities"]["mode"] == "scheme"
    # geometric role hints: left = reactant, right = product, tiny top = reagent
    assert [o["role_hint"] for o in out["objects"]] == ["reactant", "product", "reagent"]
    assert out["role_counts"] == {"reactant": 1, "product": 1, "reagent": 1}


def test_bbox_mapping_clamps_to_image_and_page(fake_cache, monkeypatch, tmp_path):
    image_path = _write_scheme_image(tmp_path)
    _install(monkeypatch, FakeParser([FakeResult(smi="CCO", bbox=[-20, -10, 1200, 600])]))
    out = vm.recognize_scheme(_scheme(image_path), page_meta={"pages": [{"page": 3, "width": 1000, "height": 500}]})
    obj = out["objects"][0]
    assert obj["bbox"] == [0.0, 0.0, 1000.0, 500.0]
    assert obj["bbox_local_norm"] == [0.0, 0.0, 1.0, 1.0]
    assert obj["bbox_norm"] == [0.25, 0.2, 0.75, 0.7]
    assert obj["bbox_pdf_points"] == [250.0, 100.0, 750.0, 350.0]
    assert all(0.0 <= v <= 1.0 for v in obj["bbox_norm"])


def test_recognize_scheme_without_page_meta_derives_page_dims(fake_cache, monkeypatch, tmp_path):
    image_path = _write_scheme_image(tmp_path)
    _install(monkeypatch, FakeParser([FakeResult(smi="CCO", bbox=[100, 50, 300, 200])]))
    out = vm.recognize_scheme(_scheme(image_path))  # derive page 1000x500 from pts<->norm
    assert out["page_width"] == pytest.approx(1000.0)
    assert out["page_height"] == pytest.approx(500.0)
    assert out["objects"][0]["bbox_pdf_points"] == [300.0, 125.0, 400.0, 200.0]


def test_recognize_scheme_resolves_relative_image_path_from_page_meta(fake_cache, monkeypatch, tmp_path):
    image_path = _write_scheme_image(tmp_path)
    _install(monkeypatch, FakeParser([FakeResult(smi="CCO", bbox=[100, 50, 300, 200])]))
    scheme = _scheme("schemes/picture-003.png")
    page_meta = {"doc_dir": str(tmp_path), "pages": [{"page": 3, "width": 1000, "height": 500}]}
    out = vm.recognize_scheme(scheme, page_meta=page_meta)
    assert out["image_path"] == str(image_path)
    assert out["count"] == 1
    assert out["objects"][0]["bbox_norm"] == [0.3, 0.25, 0.4, 0.4]


def test_recognize_scheme_missing_bbox_still_returns_local_bbox_with_warnings(fake_cache, monkeypatch, tmp_path):
    image_path = _write_scheme_image(tmp_path)
    _install(monkeypatch, FakeParser([FakeResult(smi="CCO", bbox=[100, 50, 300, 200])]))
    scheme = _scheme(image_path)
    scheme.pop("bbox_pdf_points"); scheme.pop("bbox_norm")
    out = vm.recognize_scheme(scheme)
    obj = out["objects"][0]
    assert obj["bbox"] == [100.0, 50.0, 300.0, 200.0]
    assert obj["bbox_local_norm"] == [0.1, 0.1, 0.3, 0.4]
    assert obj["bbox_norm"] is None and obj["bbox_pdf_points"] is None
    assert "scheme_crop_bbox_missing" in out["warnings"]


def test_recognize_scheme_zero_detections_is_empty_not_stub(fake_cache, monkeypatch, tmp_path):
    image_path = _write_scheme_image(tmp_path)
    _install(monkeypatch, FakeParser([]))
    out = vm.recognize_scheme(_scheme(image_path))
    assert out["objects"] == [] and out["count"] == 0 and out["detected_count"] == 0
    assert out["capabilities"]["stub"] is False
    assert out["provider"] == "molparser" and out["input_sha256"]


def test_recognize_scheme_drops_empty_smiles_and_warns(fake_cache, monkeypatch, tmp_path):
    image_path = _write_scheme_image(tmp_path)
    _install(monkeypatch, FakeParser([FakeResult(smi="", bbox=[1, 1, 20, 20]),
                                       FakeResult(smi="CCO", bbox=[100, 50, 300, 200])]))
    out = vm.recognize_scheme(_scheme(image_path))
    assert out["count"] == 1 and out["detected_count"] == 2
    assert out["objects"][0]["smiles"] == "CCO"
    assert any("dropped_empty_smiles_detection" in w for w in out["warnings"])


def test_recognize_scheme_parser_error_raises_vision_unavailable(fake_cache, monkeypatch, tmp_path):
    image_path = _write_scheme_image(tmp_path)
    _install(monkeypatch, FakeParser(error=RuntimeError("detector crash")))
    with pytest.raises(vm.VisionUnavailable) as excinfo:
        vm.recognize_scheme(_scheme(image_path))
    assert excinfo.value.code == "MODEL_UNAVAILABLE"
    assert "detector crash" in str(excinfo.value)


def test_recognize_scheme_missing_image_raises_file_not_found(fake_cache, monkeypatch, tmp_path):
    called = _install(monkeypatch, FakeParser([]))
    with pytest.raises(FileNotFoundError):
        vm.recognize_scheme(_scheme(tmp_path / "nope.png"))
    assert called == []


# ---------------------------------------------------------------------------
# optional real-model smoke (never loads weights by default)
# ---------------------------------------------------------------------------

@pytest.mark.skipif(os.environ.get("CHEMEX_RUN_VISION_INTEGRATION") != "1",
                    reason="set CHEMEX_RUN_VISION_INTEGRATION=1 to run the real MolParser smoke")
def test_real_w440_main_scheme_picture_003_rec_only_false_and_crop_rec_only_true():
    assets_path = W440_MAIN / "document_assets.json"
    if not assets_path.is_file():
        pytest.skip("W440 parsed_raw assets not present in this workspace")
    assets = json.loads(assets_path.read_text(encoding="utf-8"))
    scheme = next(s for s in assets["schemes"] if s.get("picture_id") == "picture-003")
    vm.reset_provider_state()
    out = vm.recognize_scheme(scheme, page_meta={"doc_dir": str(W440_MAIN), "pages": assets["pages"]})
    assert out["count"] == 7, out["count"]
    assert len(out["objects"]) == 7
    assert all(obj["smiles"] for obj in out["objects"])
    assert all(obj["bbox_norm"] is not None for obj in out["objects"])
    assert all(0.0 <= v <= 1.0 for obj in out["objects"] for v in obj["bbox_norm"])
    assert out["provider"] == "molparser" and out["model_version"]
    assert out["weights_digest"] and len(out["weights_digest"]) == 64

    # rec_only=True on the first detected local crop
    image = Image.open(W440_MAIN / "schemes" / "picture-003.png")
    x0, y0, x1, y1 = [int(round(v)) for v in out["objects"][0]["bbox"]]
    buf = io.BytesIO()
    image.crop((x0, y0, x1, y1)).save(buf, format="PNG")
    one = vm.recognize_molecule(buf.getvalue())
    assert one["provider"] == "molparser"
    assert isinstance(one["smiles"], str) and one["smiles"]
    assert one["input_sha256"] == hashlib.sha256(buf.getvalue()).hexdigest()
    assert one["confidence"] is None  # rec_only=True has no detector confidence
    assert one["capabilities"]["mode"] == "single_molecule"
    print("INTEGRATION_RESULT", json.dumps({"count": out["count"], "model_version": out["model_version"],
          "weights_digest": out["weights_digest"], "crop_smiles": one["smiles"],
          "object_smiles": [o["smiles"] for o in out["objects"]]}, ensure_ascii=False))
