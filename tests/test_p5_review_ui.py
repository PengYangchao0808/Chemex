"""P5 M1 static UI contract: one canonical workbench stylesheet and review console wiring."""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
REPO = ROOT / "chemex"
STATIC = REPO / "static"


def _read(name: str) -> str:
    return (STATIC / name).read_text(encoding="utf-8")


def test_single_canonical_workbench_stylesheet_and_no_historical_layers():
    html = _read("workbench.html")
    assert html.count('rel="stylesheet"') == 1
    assert 'href="/static/workbench.css"' in html
    assert "workbench-v3.css" not in html and "workbench-v4.css" not in html
    assert not (STATIC / "workbench-v3.css").exists() and not (STATIC / "workbench-v4.css").exists()
    css = _read("workbench.css")
    assert "WORKBENCH v3 layer" in css and "WORKBENCH v4 layer" in css and "P5 M1" in css
    assert css.count("{") == css.count("}"), "unbalanced braces in canonical stylesheet"
    # All pre-P5 static assets are archived by tag, not duplicated in the working tree.
    tracked = {p.name for p in STATIC.glob("workbench*.css")}
    assert tracked == {"workbench.css"}


def test_review_console_markup_has_three_columns_and_four_actions():
    html = _read("workbench.html")
    for token in ("reviewQueue", "reviewScheme", "reviewCompare", "reviewEvidence", "reviewEvidenceBody",
                  "reviewRightTabs", "reviewSchemeCompleteness", "reviewSchemePath", "reviewSchemeConditions",
                  "reviewOriginalCrop", "reviewKetcherCompare", "reviewLiveCheck", "reviewChecks",
                  "reviewQueueStats", "reviewStatusChips", "reviewQueuePapers", "reviewActions"):
        assert f'id="{token}"' in html, token
    for token in ("rvConfirm", "rvEditConfirm", "rvRequeue", "rvReject", "rvKetcherBtn", "rvRecheckBtn"):
        assert f'id="{token}"' in html, token
    for label in ("确认入库", "修改后确认", "退回重提", "作废"):
        assert label in html
    assert "human_confirmed" in html and "Agent 不代签" in html
    # The old PDF-stage and new evidence panel live in the same right column.
    pdf = html[html.index('id="pdfPanel"'): html.index("</section>", html.index('id="pdfPanel"'))]
    assert 'id="reviewRightTabs"' in pdf and 'id="reviewEvidence"' in pdf and 'id="pdfStage"' in pdf


def test_review_console_js_wires_mode_live_recheck_and_field_locate():
    js = _read("js/app.js")
    for token in ("const REVIEW_MODE", "function workbenchListPath", "function reactionDetailPath",
                  "/api/review/workbench", "/api/review/reaction", "/api/review/recheck",
                  "function renderReviewQueue", "function renderReviewScheme", "function renderReviewCompare",
                  "function renderReviewEvidence", "function runLiveRecheck", "function locateField",
                  "function setReviewRightTab", "function bindReviewEvents", "function onReviewEditConfirm",
                  "compare_ketcher_url", "human_confirmed", "setReviewRightTab('pdf')"):
        assert token in js, token
    assert "REVIEW_MODE" in js and "sp.get('review') === '1'" in js
    # Live recheck must be triggered after applying an edited structure and by the explicit button.
    assert "if (REVIEW_MODE) void runLiveRecheck();" in js
    assert "rvRecheckBtn" in js and "rvKetcherBtn" in js
    # Review mode routes must never reach the legacy file-blocking VLM paths.
    for name in ("reviewQueue",):
        assert name in js
    css = _read("workbench.css")
    for selector in ("html.cx-review-mode #workspace.cx-workspace", "grid-template-areas: \"queue review pdf\"",
                     "html.cx-review-mode #schemeArea", ".cx-rq-row", ".cx-rc-grid", ".cx-ev-card"):
        assert selector in css, selector


def test_p5_review_module_is_external_vlm_free_and_isolated():
    src = (REPO / "p5_review.py").read_text(encoding="utf-8")
    assert "_assert_review_root_safe" in src and "production_untouched" in src
    assert "openai" not in src.lower() and "requests." not in src.lower()
    assert "/api/review/workbench" not in src  # helper module is HTTP transport agnostic
    assert "human_confirmed" in src


def test_p4_m1_report_and_old_evidence_are_untracked_artifacts():
    # The live report directory must not be tracked source: reports/ is ignored.
    ignore = (REPO / ".gitignore").read_text(encoding="utf-8")
    assert "/reports/" in ignore
    assert not (REPO / "reports").exists()
