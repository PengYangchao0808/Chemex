"""Contract tests for the V0.1.6 deterministic cache (``skills/chemdata/scripts/cache.py``).

These tests exercise the agreed API that the lead wiring and the document-index module
call::

    value, cache_hit = get_or_compute(namespace, version, key, builder)
    stats() -> dict
    clear(namespace=None) -> dict

and the two tool wirings owned by Agent C: ``render.render_molecule`` (SVG documents)
and ``_common.crop_image`` (PNG crops).  Every test points ``CHEMDATA_CACHE`` at
``tmp_path`` so the repository cache is never read or written.

The scripts directory is added to ``sys.path`` the same way ``tests/chemistry`` does, so
the tests exercise the exact import API the host tools use.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
SCRIPTS_DIR = REPO / "skills" / "chemdata" / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import cache  # noqa: E402
import render  # noqa: E402


@pytest.fixture()
def cache_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Isolate the cache under tmp_path and reset the per-process counters."""
    root = tmp_path / "cache"
    monkeypatch.setenv("CHEMDATA_CACHE", str(root))
    monkeypatch.delenv("CHEMDATA_CACHE_DISABLE", raising=False)
    cache.reset_process_stats()
    return root


# ---------------------------------------------------------------------------
# Keys and layout
# ---------------------------------------------------------------------------
def test_key_is_deterministic_and_order_independent(cache_root: Path) -> None:
    first = cache.cache_key("ns", "v1", {"b": 2, "a": [1, 2, {"z": 3}]})
    second = cache.cache_key("ns", "v1", {"a": [1, 2, {"z": 3}], "b": 2})
    assert first == second
    assert len(first) == 64
    int(first, 16)


def test_key_changes_with_namespace_version_and_input(cache_root: Path) -> None:
    base = cache.cache_key("ns", "v1", {"a": 1})
    assert base != cache.cache_key("other", "v1", {"a": 1})
    assert base != cache.cache_key("ns", "v2", {"a": 1})
    assert base != cache.cache_key("ns", "v1", {"a": 2})


def test_version_is_required(cache_root: Path) -> None:
    with pytest.raises(ValueError):
        cache.cache_key("ns", "", {"a": 1})
    with pytest.raises(ValueError):
        cache.get_or_compute("ns", "", {"a": 1}, lambda: 1)


def test_namespace_is_a_safe_path_segment(cache_root: Path) -> None:
    with pytest.raises(ValueError):
        cache.cache_key("..", "v1", {"a": 1})
    with pytest.raises(ValueError):
        cache.cache_key("a/b", "v1", {"a": 1})


def test_layout_is_namespace_key_prefix_json(cache_root: Path) -> None:
    path = cache.cache_path("render.molecule", "render-v1", {"smiles": "CCO"})
    digest = cache.cache_key("render.molecule", "render-v1", {"smiles": "CCO"})
    assert path == cache_root / "render.molecule" / digest[:2] / f"{digest}.json"


def test_entry_file_is_valid_json_with_envelope(cache_root: Path) -> None:
    value, hit = cache.get_or_compute("ns", "v1", {"a": 1}, lambda: {"answer": 42})
    assert hit is False
    assert value == {"answer": 42}
    digest = cache.cache_key("ns", "v1", {"a": 1})
    path = cache_root / "ns" / digest[:2] / f"{digest}.json"
    entry = json.loads(path.read_text(encoding="utf-8"))
    assert entry["schema"] == cache.SCHEMA
    assert entry["namespace"] == "ns"
    assert entry["version"] == "v1"
    assert entry["key"] == digest
    assert entry["value"] == {"answer": 42}
    # Atomic write: no temp files are left behind.
    assert not list(path.parent.glob("*.tmp"))


# ---------------------------------------------------------------------------
# get_or_compute semantics
# ---------------------------------------------------------------------------
def test_get_or_compute_cold_then_warm(cache_root: Path) -> None:
    calls = {"count": 0}

    def builder() -> dict:
        calls["count"] += 1
        return {"payload": "x" * 100, "n": calls["count"]}

    cold_value, cold_hit = cache.get_or_compute("ns", "v1", {"id": 7}, builder)
    warm_value, warm_hit = cache.get_or_compute("ns", "v1", {"id": 7}, builder)
    assert calls["count"] == 1, "builder must run exactly once for one key"
    assert cold_hit is False and warm_hit is True
    assert cold_value == warm_value
    stats = cache.stats()
    assert stats["process"]["writes"] == 1
    assert stats["process"]["hits"] == 1
    assert stats["entries"] >= 1
    assert stats["process"]["misses"] == 1


def test_put_and_get_roundtrip(cache_root: Path) -> None:
    digest = cache.put("ns", "v1", {"a": 1}, {"value": [1, 2, 3]})
    assert len(digest) == 64
    assert cache.get("ns", "v1", {"a": 1}) == {"value": [1, 2, 3]}
    assert cache.get("ns", "v1", {"a": 2}) is None


def test_builder_failure_caches_nothing(cache_root: Path) -> None:
    def explode() -> None:
        raise RuntimeError("boom")

    with pytest.raises(RuntimeError):
        cache.get_or_compute("ns", "v1", {"a": 1}, explode)
    assert cache.stats()["entries"] == 0


def test_non_json_value_rejected_before_writing(cache_root: Path) -> None:
    with pytest.raises(TypeError):
        cache.get_or_compute("ns", "v1", {"a": 1}, lambda: {b"bytes": b"not json"})


# ---------------------------------------------------------------------------
# stats / clear / corruption / disable
# ---------------------------------------------------------------------------
def test_clear_is_namespace_scoped(cache_root: Path) -> None:
    cache.get_or_compute("ns.one", "v1", {"a": 1}, lambda: "one")
    cache.get_or_compute("ns.two", "v1", {"a": 1}, lambda: "two")
    assert cache.stats()["entries"] == 2
    removed = cache.clear("ns.one")
    assert removed["removedEntries"] == 1
    stats = cache.stats()
    assert stats["entries"] == 1
    assert "ns.two" in stats["namespaces"] and "ns.one" not in stats["namespaces"]
    assert cache.clear()["removedEntries"] == 1
    assert cache.stats()["entries"] == 0


def test_corrupt_entry_is_a_miss_and_is_rebuilt(cache_root: Path) -> None:
    cache.get_or_compute("ns", "v1", {"a": 1}, lambda: {"ok": True})
    digest = cache.cache_key("ns", "v1", {"a": 1})
    path = cache_root / "ns" / digest[:2] / f"{digest}.json"
    path.write_text("{not json", encoding="utf-8")
    value, hit = cache.get_or_compute("ns", "v1", {"a": 1}, lambda: {"ok": True, "rebuilt": True})
    assert hit is False
    assert value["rebuilt"] is True
    assert cache.stats()["process"]["corrupt"] == 1


def test_disable_env_always_runs_the_builder(cache_root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CHEMDATA_CACHE_DISABLE", "1")
    calls = {"count": 0}

    def builder() -> int:
        calls["count"] += 1
        return calls["count"]

    first, first_hit = cache.get_or_compute("ns", "v1", {"a": 1}, builder)
    second, second_hit = cache.get_or_compute("ns", "v1", {"a": 1}, builder)
    assert (first, first_hit) == (1, False)
    assert (second, second_hit) == (2, False)
    assert cache.stats()["entries"] == 0
    assert cache.get("ns", "v1", {"a": 1}) is None


# ---------------------------------------------------------------------------
# Determinism across processes
# ---------------------------------------------------------------------------
def test_key_is_stable_across_processes(cache_root: Path) -> None:
    key_input = {"smiles": "CCO", "width": 320, "height": 240}
    expected = cache.cache_key("render.molecule", "render-v1", key_input)
    script = (
        "import json, sys; sys.path.insert(0, sys.argv[1]); import cache; "
        "print(cache.cache_key(sys.argv[2], sys.argv[3], json.loads(sys.argv[4])))"
    )
    completed = subprocess.run(
        [
            sys.executable,
            "-X",
            "utf8",
            "-c",
            script,
            str(SCRIPTS_DIR),
            "render.molecule",
            "render-v1",
            json.dumps(key_input),
        ],
        capture_output=True,
        text=True,
        timeout=120,
        env={**os.environ, "CHEMDATA_CACHE": str(cache_root)},
    )
    assert completed.returncode == 0, completed.stderr[-500:]
    assert completed.stdout.strip().splitlines()[-1] == expected


# ---------------------------------------------------------------------------
# Wired tools
# ---------------------------------------------------------------------------
def test_render_molecule_is_cached(cache_root: Path, tmp_path: Path) -> None:
    first = render.render_molecule("CCO", str(tmp_path / "one.svg"))
    second = render.render_molecule("CCO", str(tmp_path / "two.svg"))
    assert first["sha256"] == second["sha256"], "cached SVG must be byte-identical"
    assert first["bytes"] == second["bytes"]
    stats = cache.stats()
    assert stats["namespaces"].get("render.molecule", {}).get("entries") == 1
    assert stats["process"]["hits"] == 1
    # A different molecule is a different key, not a stale hit.
    third = render.render_molecule("CCN", str(tmp_path / "three.svg"))
    assert third["sha256"] != first["sha256"]
    assert cache.stats()["namespaces"]["render.molecule"]["entries"] == 2


def test_render_reaction_is_cached(cache_root: Path, tmp_path: Path) -> None:
    reaction = "CC(=O)O.OCC>>CC(=O)OCC"
    first = render.render_reaction(reaction, str(tmp_path / "one.svg"))
    second = render.render_reaction(reaction, str(tmp_path / "two.svg"))
    assert first["sha256"] == second["sha256"]
    assert cache.stats()["namespaces"].get("render.reaction", {}).get("entries") == 1


def test_crop_image_is_cached(cache_root: Path, tmp_path: Path) -> None:
    from PIL import Image, ImageDraw

    from _common import crop_image

    source = tmp_path / "scheme.png"
    image = Image.new("RGB", (200, 100), "white")
    drawer = ImageDraw.Draw(image)
    drawer.rectangle([10, 10, 60, 40], fill="red")
    image.save(source)

    first = crop_image(str(source), (10.0, 10.0, 60.0, 40.0), str(tmp_path / "crop1.png"))
    second = crop_image(str(source), (10.0, 10.0, 60.0, 40.0), str(tmp_path / "crop2.png"))
    assert first["sha256"] == second["sha256"]
    assert first["size"] == [50, 30]
    stats = cache.stats()
    assert stats["namespaces"].get("document.crop", {}).get("entries") == 1
    assert stats["process"]["hits"] == 1
    # A different box on the same source is a different key.
    crop_image(str(source), (10.0, 10.0, 30.0, 30.0), str(tmp_path / "crop3.png"))
    assert cache.stats()["namespaces"]["document.crop"]["entries"] == 2
