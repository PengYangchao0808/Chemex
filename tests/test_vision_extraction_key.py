from __future__ import annotations

from chemex import vision_molparser
from chemex.extract import extraction_key


def test_extraction_key_includes_vision_provider_model_and_weights_digest(monkeypatch):
    infos = [{"doc_id": "d1", "content_sha256": "c1", "layout_sha256": "l1"}]
    monkeypatch.setattr(vision_molparser, "model_config", lambda: {
        "vision_provider": "molparser", "model_version": "molparser-a", "weights_digest": "digest-a"})
    key_a = extraction_key(infos, "tier-1", "p1", {"provider": "base"})
    monkeypatch.setattr(vision_molparser, "model_config", lambda: {
        "vision_provider": "molparser", "model_version": "molparser-b", "weights_digest": "digest-b"})
    key_b = extraction_key(infos, "tier-1", "p1", {"provider": "base"})
    assert key_a != key_b


def test_vision_model_fingerprint_has_required_three_keys_if_provider_loaded():
    cfg = vision_molparser.model_config()
    assert set(cfg) == {"vision_provider", "model_version", "weights_digest"}
    assert cfg["vision_provider"] == "molparser"
