"""Workbench v4 regression guards: editable scalars, role-grouped conditions, provenance."""
from __future__ import annotations

from pathlib import Path

import pytest

from chemex import review

ROOT = Path(__file__).resolve().parents[3]
STATIC = ROOT / "code" / "chemex" / "workbench" / "static"


def _read(name: str) -> str:
    from chemex.workbench.assets import asset_text
    return asset_text(name)


def test_versioned_review_layout_keeps_the_queue_and_review_source_separate():
    import re
    html, app = _read("workbench.html"), _read("js/app.js")
    assert re.search(r'data-ui-version="\d+\.\d+\.\d+"', html)
    assert 'p6c_blind_review' not in html and 'id="p6Blind"' not in html
    for name in ("workspaceVersion", "p6Light", "p6Tier", "compareToggle", "schemeArea", "reviewSourceTabs"):
        assert html.count(f'id="{name}"') == 1
    queue = html.split('<dialog id="queueDialog"', 1)[1].split('</dialog>', 1)[0]
    assert all(f'id="{name}"' in queue for name in ("p6Light", "p6Tier", "paperFilter", "statusFilters"))
    assets = html + app + _read("workbench.css")
    for retired in ("layoutToggle", "reviewQueue", "cx-rq-", "reviewSchemeCanvas", "setReviewLayout", "三栏审核"):
        assert retired not in assets
    assert not re.search(r"""\.(?:get|set)\(['"]layout['"]""", app)
    assert "params.get('v23') === '1' && params.get('review') !== '1'" in app
    assert "if (REVIEW_MODE) return '/api/review/workbench?status=all'" in app
    assert "typeof r.m4_frozen !== 'boolean'" in app


def test_review_changes_persist_scale_reagents_and_qualitative_scalars():
    base = {
        "conditions": {"solvent": "CH2Cl2", "temperature_c": None, "time_h": None, "scale_mmol": 0.1,
                       "reagents": ["Fe(OTf)2 (10 mol%)"], "atmosphere": "N2"},
        "solvent": "CH2Cl2", "temperature_c": None, "time_h": None,
        "selectivity": {"ee": 90, "dr": None}, "ee": 90, "dr": None,
        "structure": {}, "flags": [],
    }
    merged, _structure, _changed = review._apply_changes(base, {
        "scale_mmol": 0.25,
        "reagents": ["Fe(OTf)2 (12 mol%)", "Na2SO4 (50 mg)"],
        "temperature_c": "r.t.",
        "time_h": "overnight",
    })
    assert merged["scale_mmol"] == 0.25 and merged["conditions"]["scale_mmol"] == 0.25
    assert merged["conditions"]["reagents"] == ["Fe(OTf)2 (12 mol%)", "Na2SO4 (50 mg)"]
    assert merged["conditions"]["atmosphere"] == "N2" and merged["conditions"]["solvent"] == "CH2Cl2"
    # Qualitative preset values are stored literally, never converted to guessed numbers.
    assert merged["temperature_c"] == "r.t." and merged["conditions"]["temperature_c"] == "r.t."
    assert merged["time_h"] == "overnight" and merged["conditions"]["time_h"] == "overnight"
    # The caller payload stays untouched.
    assert base["conditions"]["scale_mmol"] == 0.1 and base["conditions"]["temperature_c"] is None


@pytest.mark.parametrize("changes", [
    {"scale_mmol": -1}, {"scale_mmol": True}, {"scale_mmol": "0.1"}, {"scale_mmol": 1_000_001},
    {"reagents": "Fe(OTf)2"}, {"reagents": ["ok", ""]}, {"reagents": ["x" * 301]}, {"reagents": [123]},
])
def test_review_changes_reject_invalid_scale_or_reagents(changes):
    base = {"conditions": {"reagents": []}, "structure": {}, "flags": []}
    with pytest.raises(ValueError):
        review._apply_changes(base, changes)


def test_v4_bento_has_three_always_present_scalar_cards_and_inline_condition_editor():
    html = _read("workbench.html")
    css = _read("workbench.css")
    js = _read("js/app.js")
    assert "workbench.css" in html and "workbench-v4.css" not in html and "workbench-v3.css" not in html
    for token in ("temperatureInput", "timeInput", "scaleInput", "tempPresets", "timePresets"):
        assert f'id="{token}"' in html, token
    assert 'data-field="temperature_c"' in html and 'data-field="time_h"' in html and 'data-field="scale_mmol"' in html
    assert "cx-metric-scalar" in html and "cx-metric-cond" not in html
    assert "grid-template-columns: repeat(6, minmax(0, 1fr))" in css
    assert "#fieldsForm .cx-metric-yield, #fieldsForm .cx-metric-selectivity { grid-column: span 3;" in css
    assert "#fieldsForm .cx-metric-scalar { grid-column: span 2;" in css
    assert "#conditionPills .cx-pill" in css and "font-size: 14px" in css and "padding: 6px 12px" in css
    assert "cx-cond-row" in js and "beginReagentEdit" in js and "condInlineInput" in js
    assert "function commitConditionInline" in js and "function deleteConditionInline" in js
    assert "function applyScalarPreset" in js and "function revertFieldEdit" in js
    assert "data-preset-value=\"reflux\"" in html and "data-preset-value=\"overnight\"" in html


def test_v4_removes_notes_card_exposes_trace_popover_and_notes_dialog():
    html = _read("workbench.html")
    js = _read("js/app.js")
    assert "cx-notes-card" not in html and "notesToggle" not in html and "flagsDialog" not in html
    assert 'id="traceBtn"' in html and 'id="tracePopover"' in html and 'id="roleTag"' in html
    assert 'id="notesDialog"' in html and 'id="notesMenuBtn"' in html and 'id="notesInput"' in html
    notes_at = html.index('id="notesDialog"')
    assert notes_at < html.index('id="notesInput"')
    assert "function openTracePopover" in js and "function renderTracePopover" in js
    assert "pointerenter" in js and "traceMachineNotes" in js and "traceConditionNotes" in js
    for stale in ("openFlagsDialog", "renderConditionPillsOld", "updateNotesOverflowUI", "openConditionEditor"):
        assert stale not in js, stale
    assert "closeTracePopover" in js and "closeRolePopover" in js


def test_v4_layout_contract_keeps_dock_gap_and_elastic_canvas():
    css = _read("workbench.css")
    html = _read("workbench.html")
    js = _read("js/app.js")
    assert "#reviewBody.cx-review-body { justify-content: space-between; gap: 12px; padding-bottom: 12px; }" in css
    assert "flex: 1 1 auto; height: auto; min-height: 220px; max-height: 44vh" in css
    assert "#schemeArea.cx-scheme-area.is-unresolved { flex: 0 0 64px; height: 64px; min-height: 64px; max-height: 64px; }" in css
    # Unresolved rows keep the 64px strip but turn the released height into a
    # helpful next-step card, so the grid follows the strip and the form reaches
    # the dock (no 285px hole, no bottom blank).
    assert 'id="unresolvedHelper"' in html and 'id="unresolvedHelperBtn"' in html
    assert "#reviewBody.cx-review-body:has(#schemeArea.is-unresolved) { justify-content: flex-start; }" in css
    assert "#reviewBody.cx-review-body:has(#schemeArea.is-unresolved) > #fieldsArea.cx-fields-area" in css
    assert "#reviewBody.cx-review-body:has(#schemeArea.is-unresolved) #fieldsForm.cx-fields-form" in css
    js_fe = _read("js/field_events.js")
    js_nav = _read("js/navigation.js")
    assert "unresolvedHelper.hidden = isNoRxn" in js_fe and "unresolvedHelper.hidden = true" in js_fe
    assert "unresolvedHelperBtn" in js_nav and "cx-unresolved-helper" in css
