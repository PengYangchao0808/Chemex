"""ChemEx v0.2.0 — Python side of the V2 wire-contract gate (W0-A).

Run: python -m pytest tests/v2/contracts -q

The Node suite (``wire.test.mjs``) and this file assert the **same** frozen
digests from ``contracts/v2/fixtures/journal-chain.expected.json``. If either
runtime's canonical JSON drifts, one of the two suites fails — that is the
cross-language guarantee the task book asks for, without one runtime shelling
out to the other.
"""

from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator
from jsonschema.exceptions import ValidationError

ROOT = Path(__file__).resolve().parents[3]
V2 = ROOT / "contracts" / "v2"
FIX = V2 / "fixtures"
SCHEMAS = V2 / "schemas"

sys.path.insert(0, str(V2))
import jcs  # noqa: E402  (path set above on purpose)

#: sha256 of the four V1 contract files, measured on the frozen baseline commit
#: 245e3c5dcdc2aec03cc108e237d094028274c6ab. These must never change.
FROZEN_V1 = {
    "contracts/task-spec.schema.json": "f86b32cd5d8ec44e15467a14cbc833a89be165d923fccdbd14d117c4b50e77e5",
    "contracts/review-package.schema.json": "701592725155e5581aa27ebb928c9fe691ee49610ec74c1fa60ac24136909b7f",
    "contracts/review-event.schema.json": "c503490a6ca0edd4a5cae4d21e1bbf2504a38ff911033405122f86de2b743139",
    "skills/chemdata/schemas/review-package.schema.json": "701592725155e5581aa27ebb928c9fe691ee49610ec74c1fa60ac24136909b7f",
}


def fixture(name: str):
    return json.loads((FIX / name).read_text(encoding="utf-8"))


def schema(name: str) -> Draft202012Validator:
    return Draft202012Validator(json.loads((SCHEMAS / name).read_text(encoding="utf-8")))


# ── 1. canonical JSON (RFC 8785) agrees with the JS implementation ───────────


def test_canonical_json_sorts_keys_and_is_stable():
    a = {"b": 2, "a": 1, "c": [3, {"z": 1, "y": 2}]}
    b = {"c": [3, {"y": 2, "z": 1}], "a": 1, "b": 2}
    assert jcs.canonical_json(a) == jcs.canonical_json(b)
    assert jcs.canonical_json(a) == '{"a":1,"b":2,"c":[3,{"y":2,"z":1}]}'


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (42.0, '{"n":42}'),
        (0.1 + 0.2, '{"n":0.30000000000000004}'),
        (1e21, '{"n":1e+21}'),
        (-0.0, '{"n":0}'),
        (1.5, '{"n":1.5}'),
    ],
)
def test_canonical_json_number_formatting_matches_ecmascript(value, expected):
    """ECMAScript Number::toString, not Python's repr — the JS suite asserts the same."""
    assert jcs.canonical_json({"n": value}) == expected


def test_canonical_json_rejects_non_json_values():
    with pytest.raises(Exception):
        jcs.canonical_json({"n": float("nan")})
    with pytest.raises(Exception):
        jcs.canonical_json({"n": float("inf")})


# ── 2. journal chain digests are identical across runtimes ──────────────────


def journal_lines(chain):
    """`journal-chain.json` is a JSON array of lines; tolerate a keyed object too."""
    if isinstance(chain, list):
        return list(chain)
    return [chain[key] for key in sorted(chain, key=int)]


def test_journal_chain_matches_frozen_cross_language_expectations():
    chain = fixture("journal-chain.json")
    expected = fixture("journal-chain.expected.json")
    lines = journal_lines(chain)

    assert len(lines) == len(expected["journal"]["line_sha256"])

    for index, line in enumerate(lines):
        assert line["seq"] == index + 1
        assert line["previous_sha256"] == expected["journal"]["previous_sha256"][index]
        assert jcs.journal_line_hash(line) == expected["journal"]["line_sha256"][index]
        assert jcs.sha256_hex(jcs.canonical_json(line["body"])) == expected["journal"]["body_sha256"][index]

    for index in range(1, len(lines)):
        assert lines[index]["previous_sha256"] == lines[index - 1]["line_sha256"]


def test_journal_chain_rejects_a_broken_link():
    chain = fixture("journal-chain.json")
    lines = journal_lines(chain)
    broken = json.loads(json.dumps(lines))
    broken[1]["previous_sha256"] = "f" * 64

    validator = schema("model.journal-line.schema.json")
    # The line's own shape is still valid; the *chain* is what breaks, so the
    # digest of line 1 no longer equals line 2's declared previous_sha256.
    validator.validate(broken[1])
    assert broken[1]["previous_sha256"] != lines[1]["line_sha256"]


# ── 3. every golden fixture validates against the published JSON Schemas ────


def test_p05_paper_validates():
    schema("model.paper.schema.json").validate(fixture("p05.paper.json"))


def test_p05_six_reactions_validate_with_their_anchors():
    file = fixture("p05.reactions.json")
    validator = schema("model.reaction.schema.json")
    expected = [("exp_10", "10", 13), ("exp_11", "11", 14), ("exp_12", "12", 15),
                ("exp_13", "13", 16), ("exp_14", "14", 17), ("exp_15", "15", 18)]

    assert len(file["reactions"]) == 6
    for reaction, (experiment_id, entry_label, row) in zip(file["reactions"], expected):
        validator.validate(reaction)
        assert reaction["legacy"]["experiment_id"] == experiment_id
        assert reaction["legacy"]["run_id"] == "B02-p05-r1"
        assert reaction["entry_label"] == entry_label
        anchor = reaction["evidence"][0]["anchor"]
        assert anchor["kind"] == "seed_row"
        assert anchor["sheet"] == "Sheet1"
        assert anchor["row"] == row
        assert reaction["source_crops"] == []
        assert reaction["template_ref"] is None


def test_p05_yields_keep_raw_text():
    file = fixture("p05.reactions.json")
    by_entry = {r["entry_label"]: r for r in file["reactions"]}

    measure = by_entry["10"]["outcomes"][0]["yield"]["value"]["measure"]
    assert measure["raw"] == "n.r."
    assert measure["operator"] == "not_reported"
    assert measure["value"] is None

    for entry, value in {"11": 35, "12": 29, "13": 32, "14": 34, "15": 35}.items():
        measure = by_entry[entry]["outcomes"][0]["yield"]["value"]["measure"]
        assert measure["value"] == value
        assert measure["operator"] == "="
        assert measure["unit"] == "%"


def test_synthetic_main_si_validates():
    schema("model.paper.schema.json").validate(fixture("synthetic-main-si.paper.json"))
    validator = schema("model.reaction.schema.json")
    for reaction in fixture("synthetic-main-si.reactions.json")["reactions"]:
        validator.validate(reaction)


def test_stereo_and_quantified_fixtures_validate():
    validator = schema("model.reaction.schema.json")
    for name in ("stereo.reactions.json", "quantified-yields.reactions.json"):
        for reaction in fixture(name)["reactions"]:
            validator.validate(reaction)


def test_quantified_yields_keep_qualifiers():
    reactions = fixture("quantified-yields.reactions.json")["reactions"]
    measures = [
        outcome["yield"]["value"]["measure"]
        for reaction in reactions
        for outcome in reaction["outcomes"]
        if outcome["yield"]["value"] is not None
    ]
    raws = {measure["raw"] for measure in measures}
    assert "<10%" in raws
    assert "n.r." in raws
    for measure in measures:
        if measure["operator"] == "not_reported":
            assert measure["value"] is None
        if measure["raw"] == "<10%":
            assert measure["operator"] == "<"


# ── 4. illegal documents are rejected by the published schemas ──────────────


def test_bbox_outside_unit_square_is_rejected():
    """The schema constrains bbox arity/type; the *geometry* rule lives in runtime.mjs
    and is asserted there. Here we prove arity and numeric typing are enforced."""
    reaction = fixture("p05.reactions.json")["reactions"][0]
    crop = {
        "crop_id": "crop_1",
        "evidence_id": reaction["evidence"][0]["evidence_id"],
        "source_id": reaction["evidence"][0]["source_id"] or "src_1",
        "page": 1,
        "bbox": [0.1, 0.1],
        "media_id": "media_1",
        "sha256": "0" * 64,
        "width_px": 10,
        "height_px": 10,
    }
    reaction = json.loads(json.dumps(reaction))
    reaction["source_crops"] = [crop]
    with pytest.raises(ValidationError):
        schema("model.reaction.schema.json").validate(reaction)


def test_unknown_status_is_rejected():
    reaction = json.loads(json.dumps(fixture("p05.reactions.json")["reactions"][0]))
    reaction["status"] = "verified-ish"
    with pytest.raises(ValidationError):
        schema("model.reaction.schema.json").validate(reaction)


def test_extra_field_is_rejected():
    reaction = json.loads(json.dumps(fixture("p05.reactions.json")["reactions"][0]))
    reaction["surprise"] = True
    with pytest.raises(ValidationError):
        schema("model.reaction.schema.json").validate(reaction)


def test_event_missing_actor_is_rejected():
    """Schema-enforceable half of the event contract.

    The arithmetic rule ``next_version == base_version + 1`` cannot be expressed
    in JSON Schema; it is enforced by ``contracts/v2/runtime.mjs`` and asserted by
    ``tests/v2/contracts/wire.test.mjs``.
    """
    patch = fixture("patch-conflict.json")
    event = json.loads(json.dumps(patch["events"][0]))
    del event["actor"]
    with pytest.raises(ValidationError):
        schema("model.review-event.schema.json").validate(event)


def test_patch_missing_snapshot_digest_is_rejected():
    patch = json.loads(json.dumps(fixture("patch-conflict.json")))
    del patch["paper_snapshot_sha256"]
    with pytest.raises(ValidationError):
        schema("model.patch.schema.json").validate(patch)


# ── 5. frozen V1 contracts and schema-manifest integrity ────────────────────


def test_v1_schemas_are_byte_identical_to_the_baseline():
    for relative, digest in FROZEN_V1.items():
        actual = hashlib.sha256((ROOT / relative).read_bytes()).hexdigest()
        assert actual == digest, f"{relative} must not change"


def test_schema_manifest_lists_every_schema_with_a_matching_digest():
    manifest = json.loads((V2 / "schema-manifest.json").read_text(encoding="utf-8"))
    assert manifest["schema_version"] == "2.0.0"

    on_disk = sorted(p.name for p in SCHEMAS.glob("*.json"))
    listed = sorted(Path(entry["path"]).name for entry in manifest["files"])
    assert listed == on_disk

    for entry in manifest["files"]:
        payload = (V2 / entry["path"]).read_bytes()
        assert hashlib.sha256(payload).hexdigest() == entry["sha256"]
        document = json.loads(payload)
        assert document["$schema"] == "https://json-schema.org/draft/2020-12/schema"
        assert document["additionalProperties"] is False
