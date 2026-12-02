"""Provider protocol: determinism, honest labelling and structured failures."""

from __future__ import annotations

import hashlib

import pytest

from apps.ocsr import provider as provider_module
from apps.ocsr.errors import OcsrError
from apps.ocsr.provider import (
    CHECKPOINT_ENV,
    STUB_WARNING,
    MolScribeProvider,
    StubProvider,
    get_provider,
    provider_status,
    warmup,
)


def _validate(candidate: dict, schema: dict) -> None:
    import jsonschema

    jsonschema.validate(instance=candidate, schema=schema)


def test_stub_is_deterministic_and_labelled(scheme_png, candidate_schema) -> None:
    stub = StubProvider()
    first = stub.predict(scheme_png)
    second = StubProvider().predict(scheme_png)

    assert first.to_dict() == second.to_dict()
    assert first.input_sha256 == hashlib.sha256(scheme_png).hexdigest()
    assert first.provider == "rdkit"
    assert first.confidence is None
    assert first.warnings[0] == STUB_WARNING
    assert any("no model inference was performed" in warning for warning in first.warnings)
    assert "V3000" in first.structure["molblock_v3000"]
    assert first.structure["coordinate_origin"] == "ocsr"
    assert first.structure["source_crop_id"] is None
    _validate(first.to_dict(), candidate_schema)


def test_stub_depends_on_the_bytes(scheme_png, blank_png) -> None:
    a = StubProvider().predict(scheme_png)
    b = StubProvider().predict(blank_png)
    assert a.input_sha256 != b.input_sha256
    assert a.structure["canonical_smiles"] != b.structure["canonical_smiles"]


def test_stub_never_claims_a_confidence() -> None:
    candidate = StubProvider(unavailable_reason="no checkpoint").predict(b"x")
    assert candidate.confidence is None
    assert any(warning.startswith("molscribe_unavailable:") for warning in candidate.warnings)


def test_factory_falls_back_to_stub_with_the_reason(monkeypatch) -> None:
    monkeypatch.delenv(CHECKPOINT_ENV, raising=False)
    monkeypatch.delenv("CHEMEX_OCSR_STRICT", raising=False)

    active = get_provider("auto")
    assert isinstance(active, StubProvider)
    candidate = active.predict(b"pixels")
    assert candidate.warnings[0] == STUB_WARNING
    assert any(warning.startswith("molscribe_unavailable:") for warning in candidate.warnings)

    assert isinstance(get_provider("stub"), StubProvider)


def test_factory_strict_mode_refuses_the_stub(monkeypatch) -> None:
    monkeypatch.delenv(CHECKPOINT_ENV, raising=False)
    with pytest.raises(OcsrError) as error:
        get_provider("auto", strict=True)
    assert error.value.code == "model_unavailable"
    assert error.value.status == 503

    monkeypatch.setenv("CHEMEX_OCSR_STRICT", "1")
    with pytest.raises(OcsrError):
        get_provider("auto")


def test_unknown_provider_is_a_structured_error() -> None:
    with pytest.raises(OcsrError) as error:
        get_provider("magic-ocsr")
    assert error.value.code == "unknown_provider"
    assert error.value.status == 400


def test_availability_reason_is_precise() -> None:
    usable, reason = MolScribeProvider.availability()
    if usable:  # pragma: no cover - depends on the deployment
        assert "checkpoint" in reason
        return
    assert "molscribe" in reason
    assert ("package is not installed" in reason) or ("checkpoint" in reason)


def test_missing_checkpoint_is_not_a_fake_result(monkeypatch, scheme_png) -> None:
    monkeypatch.delenv(CHECKPOINT_ENV, raising=False)
    usable, _reason = MolScribeProvider.availability()
    if usable:  # pragma: no cover - a deployed checkpoint changes this path
        pytest.skip("molscribe is deployed on this machine; the unavailable path cannot be exercised")
    with pytest.raises(OcsrError) as error:
        MolScribeProvider().predict(scheme_png)
    assert error.value.code == "model_unavailable"


def test_model_is_cached_per_process(monkeypatch) -> None:
    """The checkpoint is loaded once: a cached instance is reused, not rebuilt."""
    sentinel = object()
    monkeypatch.setitem(provider_module._MODEL_CACHE, ("<cached>", "cpu"), sentinel)
    provider = MolScribeProvider(checkpoint="<cached>")
    assert provider.model() is sentinel


def test_provider_status_reports_the_fallback(monkeypatch) -> None:
    monkeypatch.delenv(CHECKPOINT_ENV, raising=False)
    status = provider_status()
    assert status["checkpoint_env"] == CHECKPOINT_ENV
    assert isinstance(status["molscribe"], bool)
    if not status["molscribe"]:
        assert status["fallback"] == "stub"
        assert status["reason"]


def test_inference_queue_allows_one_at_a_time(monkeypatch) -> None:
    """The adapter serializes forward passes; the model instance is reused."""
    import threading
    import time

    molblock = StubProvider().predict(b"seed").structure["molblock_v3000"]

    class FakeModel:
        def __init__(self) -> None:
            self.active = 0
            self.peak = 0
            self.lock = threading.Lock()

        def predict_image_file(self, path, **options):
            with self.lock:
                self.active += 1
                self.peak = max(self.peak, self.active)
            time.sleep(0.02)
            with self.lock:
                self.active -= 1
            return {"molfile": molblock, "confidence": 0.9}

    fake = FakeModel()
    monkeypatch.setitem(provider_module._MODEL_CACHE, ("<fake>", "cpu"), fake)
    monkeypatch.setattr(
        MolScribeProvider, "availability", classmethod(lambda cls, checkpoint=None: (True, "fake"))
    )

    provider = MolScribeProvider(checkpoint="<fake>")
    results: list = []

    def run() -> None:
        results.append(provider.predict(b"same bytes"))

    threads = [threading.Thread(target=run) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert fake.peak == 1, "concurrent forward passes are not allowed"
    assert len(results) == 4
    assert all(result.provider == "molscribe" for result in results)
    assert all(result.confidence == 0.9 for result in results)
    assert len({result.input_sha256 for result in results}) == 1


def test_warmup_reports_without_raising(monkeypatch) -> None:
    monkeypatch.delenv(CHECKPOINT_ENV, raising=False)
    loaded, reason = warmup()
    usable, _reason = MolScribeProvider.availability()
    assert loaded is usable
    assert reason
