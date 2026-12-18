"""Tests for chemex.parsers.scheme_filter (deterministic OCSR gate)."""
from __future__ import annotations

import copy
import json

from chemex.parsers.scheme_filter import (
    filter_assets_index,
    filter_scheme_candidates,
)


def _scheme(sid, *, page=1, bbox=(0.10, 0.10, 0.90, 0.40), w=900, h=400,
            caption="", caption_kind="picture", section_id="sec-001",
            section_type="other", source="docling_picture", **extra):
    rec = {
        "scheme_id": sid,
        "page": page,
        "bbox_norm": list(bbox),
        "bbox_pdf_points": [10.0, 10.0, 100.0, 100.0],
        "width_px": w,
        "height_px": h,
        "image_path": "schemes/" + sid + ".png",
        "caption": caption,
        "caption_kind": caption_kind,
        "kind": caption_kind,
        "label": "",
        "section_id": section_id,
        "section_type": section_type,
        "source": source,
    }
    rec.update(extra)
    return rec


def _block(text, *, page=1, bbox=(0.10, 0.50, 0.90, 0.55),
           section_id="sec-001"):
    return {
        "block_id": "b-" + str(abs(hash((text, page, tuple(bbox)))))[:6],
        "page": page,
        "bbox_norm": list(bbox),
        "text": text,
        "label": "text",
        "section_id": section_id,
    }


def _section(sid="sec-001", title="", text="", stype="other"):
    return {"section_id": sid, "title": title, "text": text, "type": stype}


def _doc(doc_type, schemes, blocks=None, sections=None, paper_id="W1", doc_id="W1-doc"):
    return {
        "doc_id": doc_id,
        "paper_id": paper_id,
        "doc_type": doc_type,
        "schemes": schemes,
        "blocks": blocks or [],
        "sections": sections or [],
    }


def _reasons(res):
    out = {}
    for rec in res["candidates"] + res["filtered"]:
        out.setdefault(rec["reason"], []).append(rec["scheme_id"])
    return out


# ---------------------------------------------------------------------------
# 1. caption retention
# ---------------------------------------------------------------------------

def test_explicit_scheme_and_table_captions_are_kept():
    schemes = [
        _scheme("s-scheme", caption="Scheme 1. Total synthesis of 1", caption_kind="scheme"),
        _scheme("s-chart", caption="Chart 2. Reaction scope", caption_kind="picture"),
        _scheme("s-entry", caption="Entry 3. Catalyst screen", caption_kind="picture"),
        _scheme("s-table", caption="Table1 Condition Screening for 1, 2-addition",
                caption_kind="picture", bbox=(0.1, 0.6, 0.9, 0.9), page=2),
        # SI explicit Scheme caption must also survive
        _scheme("s-si-scheme", caption="Scheme S1. Preparation of 4a", caption_kind="scheme"),
    ]
    si = _doc("si", [schemes[4]])
    main = _doc("main", schemes[:4])
    res_main = filter_scheme_candidates(main)
    assert res_main["kept_schemes"] == 4
    assert res_main["filtered"] == []
    assert res_main["counts"]["kept"] == 4
    assert res_main["counts"]["filtered"] == 0
    assert res_main["counts"]["total"] == 4
    for rec in res_main["candidates"]:
        assert rec["kept"] is True
        assert rec["ocsr_eligible"] is True
        assert rec["reason"] in {"explicit_scheme_caption", "explicit_table_caption"}
        assert rec["context"]["section_type"] == "other"
        assert "bbox_norm" in rec and "image_path" in rec and "page" in rec

    res_si = filter_scheme_candidates(si)
    assert res_si["kept_schemes"] == 1
    assert res_si["candidates"][0]["reason"] == "explicit_scheme_caption"


def test_main_figure_caption_and_main_uncaptioned_picture_are_kept():
    schemes = [
        _scheme("s-fig", caption="Figure 1. Structures of natural products", caption_kind="figure"),
        _scheme("s-uncap", caption="", bbox=(0.1, 0.5, 0.5, 0.7), page=2),
    ]
    res = filter_scheme_candidates(_doc("main", schemes))
    assert res["kept_schemes"] == 2
    assert res["reason_distribution"] == {"main_body_caption": 1, "main_body_picture": 1}
    assert res["blocked_spectra"] == 0


# ---------------------------------------------------------------------------
# 2. SI NMR / HPLC filtering
# ---------------------------------------------------------------------------

def test_si_spectral_captions_are_filtered_and_skip_ocsr():
    schemes = [
        _scheme("nmr-h", caption="1 H-NMR of 4a"),
        _scheme("nmr-c", caption="13 C-NMR of 4a"),
        _scheme("nmr-f", caption="19 F NMR (CDCl3, 471 MHz)"),
        _scheme("hplc", caption="HPLC trace for racemic 3aa"),
        _scheme("ir", caption="Fig. S1. IR studies to monitor the reaction", caption_kind="figure"),
    ]
    res = filter_scheme_candidates(_doc("si", schemes))
    assert res["kept_schemes"] == 0
    assert res["blocked_spectra"] == 5
    assert all(r["reason"] == "spectrum_or_chromatogram" for r in res["filtered"])
    assert all(r["kept"] is False and r["ocsr_eligible"] is False for r in res["filtered"])
    kws = [r["context"]["spectral_keywords"] for r in res["filtered"]]
    assert "HPLC" in kws[3]
    assert "1H NMR" in kws[0]


def test_main_spectral_caption_and_uncaptioned_mass_spectrum_are_filtered():
    schemes = [
        _scheme("ms-fig", caption="Figure 3. ESI-HRMS analysis of the complex",
                caption_kind="figure", bbox=(0.1, 0.1, 0.5, 0.3)),
        _scheme("ms-uncap", page=2, bbox=(0.09, 0.23, 0.47, 0.63), w=937, h=1268),
    ]
    blocks = [
        _block("Relative Abundance", page=2, bbox=(0.50, 0.24, 0.65, 0.27)),
        _block("m/z", page=2, bbox=(0.09, 0.64, 0.20, 0.66)),
        _block("T: FTMS {1,1} + p ESI Full ms [200.00-2000.00]", page=2,
               bbox=(0.09, 0.68, 0.60, 0.70)),
        _block("1294.15808", page=2, bbox=(0.52, 0.30, 0.60, 0.33)),
    ]
    res = filter_scheme_candidates(_doc("main", schemes, blocks))
    assert res["kept_schemes"] == 0
    assert res["blocked_spectra"] == 2
    by_id = {r["scheme_id"]: r for r in res["filtered"]}
    assert by_id["ms-fig"]["reason"] == "spectrum_or_chromatogram"
    assert by_id["ms-uncap"]["reason"] == "spectrum_or_chromatogram"
    assert "local_spectrum_axis_text" in by_id["ms-uncap"]["context"]["spectral_basis"]


# ---------------------------------------------------------------------------
# 3. uncaptioned SI pictures: spectral evidence vs conservative default
# ---------------------------------------------------------------------------

def test_si_uncaptioned_tall_fullpage_spectrum_is_filtered():
    sid = "sec-nmr"
    # page-filling tall image + section title "NMR Spectra" + 1H NMR text
    schemes = [_scheme("s-nmr", section_id=sid, bbox=(0.10, 0.08, 0.88, 0.90),
                       w=1814, h=2734)]
    sections = [_section(sid, title="NMR Spectra", stype="other",
                         text="1 H NMR (400 MHz, CDCl3) d 7.2 (s, 1H); 13 C NMR 126 MHz")]
    res = filter_scheme_candidates(_doc("si", schemes, [], sections))
    rec = res["filtered"][0]
    assert rec["reason"] == "spectrum_or_chromatogram"
    assert rec["ocsr_eligible"] is False
    assert "spectral_section_title" in rec["context"]["spectral_basis"]
    assert rec["context"]["layout"]["full_page"] is True
    assert rec["context"]["layout"]["tall_large"] is True
    assert res["blocked_spectra"] == 1


def test_si_uncaptioned_landscape_fullpage_13c_spectrum_is_filtered():
    # 13C NMR charts can be landscape, but are page-filling (coverage >= 0.30)
    sid = "sec-char"
    schemes = [_scheme("s-13c", section_id=sid, bbox=(0.10, 0.10, 0.90, 0.80),
                       w=2750, h=1880)]
    blocks = [
        _block("13 C NMR (126 MHz, CDCl3)", page=1, bbox=(0.10, 0.82, 0.50, 0.85),
               section_id=sid),
    ]
    sections = [_section(sid, title="9. 1 H and 13 C NMR Spectral Data", stype="characterization")]
    res = filter_scheme_candidates(_doc("si", schemes, blocks, sections))
    rec = res["filtered"][0]
    assert rec["reason"] == "spectrum_or_chromatogram"
    assert rec["context"]["layout"]["full_page"] is True
    assert rec["context"]["layout"]["tall_large"] is False


def test_si_uncaptioned_non_spectral_defaults_to_filtered_unlabeled():
    # a real-looking wide chemical scheme in the SI, no spectral caption/context
    schemes = [_scheme("s-real-scheme", bbox=(0.10, 0.10, 0.90, 0.32),
                       w=2018, h=1048)]
    blocks = [_block("Preparation of dihydropyranone 16:", bbox=(0.10, 0.34, 0.60, 0.37))]
    sections = [_section("sec-001", title="2. Completed route to prepare acetal 24")]
    res = filter_scheme_candidates(_doc("si", schemes, blocks, sections))
    assert res["kept_schemes"] == 0
    rec = res["filtered"][0]
    assert rec["reason"] == "unlabeled_si_picture"
    assert rec["kept"] is False and rec["ocsr_eligible"] is False
    assert res["blocked_spectra"] == 0
    assert res["counts"]["filtered"] == 1


def test_si_uncaptioned_structure_amid_nmr_text_is_not_forced_to_spectrum():
    # W217-style: a small structure drawing in a paragraph that mentions NMR.
    # Text keywords alone (without page-filling/tall layout) must NOT promote it
    # to a spectrum; it stays quarantined as unlabeled_si_picture.
    schemes = [_scheme("s-structure", bbox=(0.10, 0.30, 0.40, 0.50), w=409, h=326)]
    blocks = [_block("1 H NMR (400 MHz, CDCl3) d 7.4 (m, 5H), 3.7 (s, 3H)",
                     bbox=(0.42, 0.31, 0.90, 0.36))]
    sections = [_section("sec-001", title="3,3a,4,9b-Tetrahydro-1-phenyl...")]
    res = filter_scheme_candidates(_doc("si", schemes, blocks, sections))
    assert res["filtered"][0]["reason"] == "unlabeled_si_picture"


def test_si_uncaptioned_hplc_wide_short_retention_time_is_filtered():
    schemes = [_scheme("s-hplc", bbox=(0.10, 0.35, 0.90, 0.55), w=1600, h=500)]
    blocks = [
        _block("Retention time (min)", bbox=(0.10, 0.56, 0.40, 0.58)),
        _block("mAU", bbox=(0.90, 0.35, 0.94, 0.55)),
    ]
    res = filter_scheme_candidates(_doc("si", schemes, blocks, [_section("sec-001")]))
    rec = res["filtered"][0]
    assert rec["reason"] == "spectrum_or_chromatogram"
    assert "wide_chromatogram_layout+spectral_text" in rec["context"]["spectral_basis"]


def test_si_uncaptioned_section_title_alone_identifies_spectra():
    # section title is authoritative: "Copies of 1H, 13C and 19F NMR spectra charts"
    schemes = [_scheme("s-a", bbox=(0.10, 0.20, 0.70, 0.60), w=1676, h=1014)]
    sections = [_section("sec-001", title="Copies of 1 H, 13 C, and 19 F NMR spectra charts",
                         text="")]
    res = filter_scheme_candidates(_doc("si", schemes, [], sections))
    assert res["filtered"][0]["reason"] == "spectrum_or_chromatogram"
    assert "spectral_section_title" in res["filtered"][0]["context"]["spectral_basis"]


# ---------------------------------------------------------------------------
# 4. non-spectral SI captions / artifacts / legacy fallback
# ---------------------------------------------------------------------------

def test_si_figure_nonscheme_caption_watermark_and_legacy_fallback():
    schemes = [
        _scheme("s-fig", caption="Figure S1. Reaction setup for synthesis of 16",
                caption_kind="figure"),
        _scheme("s-noesy", caption="Selected NOESY correlation of 12"),
        _scheme("s-noise", caption="= 1:1) as a colorless oil."),
        _scheme("s-wm", caption="Downloaded from pubs.acs.org/orlef7/article-supplement/x by USER"),
        _scheme("s-legacy", caption="Scheme S9. Old fallback", caption_kind="scheme",
                source="legacy_docindex_fallback", w=None, h=None, page=3),
    ]
    res = filter_scheme_candidates(_doc("si", schemes))
    assert res["kept_schemes"] == 0
    by_id = {r["scheme_id"]: r["reason"] for r in res["filtered"]}
    assert by_id == {
        "s-fig": "si_figure_not_scheme",
        "s-noesy": "si_nonscheme_caption",
        "s-noise": "si_nonscheme_caption",
        "s-wm": "publisher_watermark",
        "s-legacy": "legacy_fallback_unverified",
    }
    assert res["blocked_spectra"] == 0


def test_main_front_matter_and_open_access_artifacts_are_filtered():
    schemes = [
        _scheme("s-front", page=1, section_type="front_matter", bbox=(0.1, 0.05, 0.9, 0.13)),
        _scheme("s-open", page=1, section_type="other", bbox=(0.65, 0.89, 0.96, 0.97),
                w=743, h=270),
    ]
    blocks = [
        _block("OPEN", page=1, bbox=(0.66, 0.89, 0.72, 0.92), section_id="sec-001"),
        _block("ACCESS", page=1, bbox=(0.66, 0.93, 0.74, 0.96), section_id="sec-001"),
    ]
    sections = [_section("sec-001", title="Take down policy")]
    res = filter_scheme_candidates(_doc("main", schemes, blocks, sections))
    assert res["kept_schemes"] == 0
    assert [r["reason"] for r in res["filtered"]] == [
        "front_matter_artifact", "front_matter_artifact"]
    assert res["blocked_spectra"] == 0


# ---------------------------------------------------------------------------
# 5. idempotence / purity / consistency
# ---------------------------------------------------------------------------

def _mixed_doc():
    schemes = [
        _scheme("s-scheme", caption="Scheme 1. Retrosynthetic analysis", caption_kind="scheme"),
        _scheme("s-nmr", caption="1 H-NMR of 4a", page=2),
        _scheme("s-uncap", page=3, bbox=(0.10, 0.10, 0.90, 0.70), w=1800, h=2500,
                section_id="sec-nmr"),
        _scheme("s-struct", page=4, bbox=(0.1, 0.2, 0.4, 0.4), w=409, h=326),
        _scheme("s-main", caption="Figure 2. Nonlinear effect experiments",
                caption_kind="figure", page=5),
    ]
    blocks = [
        _block("1 H NMR (400 MHz, CDCl3)", page=2, bbox=(0.10, 0.01, 0.50, 0.05),
               section_id="sec-001"),
        _block("X : parts per Million : Proton", page=3, bbox=(0.10, 0.72, 0.50, 0.75),
               section_id="sec-nmr"),
    ]
    sections = [
        _section("sec-001", title="Experimental"),
        _section("sec-nmr", title="NMR Spectra"),
    ]
    return _doc("si", schemes, blocks, sections)


def test_filter_is_idempotent_and_does_not_mutate_input():
    doc = _mixed_doc()
    before = copy.deepcopy(doc)
    r1 = filter_scheme_candidates(doc)
    r2 = filter_scheme_candidates(doc)
    assert doc == before, "input document_assets must not be mutated"
    assert json.dumps(r1, sort_keys=True, ensure_ascii=False) == json.dumps(
        r2, sort_keys=True, ensure_ascii=False
    )
    assert r1["schema"] == "chemex.scheme-filter.v1"
    assert r1["counts"]["total"] == r1["counts"]["kept"] + r1["counts"]["filtered"]
    assert r1["counts"]["kept"] == len(r1["candidates"])
    assert r1["counts"]["filtered"] == len(r1["filtered"])
    assert sum(r1["reason_distribution"].values()) == r1["counts"]["total"]
    assert r1["blocked_spectra"] == r1["reason_distribution"].get(
        "spectrum_or_chromatogram", 0)
    assert r1["kept_schemes"] == r1["counts"]["kept"]
    # structural idempotence: filtering the kept set again keeps everything
    kept_assets = dict(doc, schemes=[dict(c) for c in doc["schemes"][:1]])
    again = filter_scheme_candidates(kept_assets)
    assert again["kept_schemes"] == 1


# ---------------------------------------------------------------------------
# 6. batch helper over docling_assets_index.json
# ---------------------------------------------------------------------------

def test_filter_assets_index_aggregates_per_document_and_per_paper(tmp_path):
    def write_doc(name, doc):
        d = tmp_path / name
        d.mkdir()
        (d / "document_assets.json").write_text(
            json.dumps(doc, ensure_ascii=False), encoding="utf-8")
        return str(d)

    doc_main = _doc("main", [
        _scheme("m1", caption="Scheme 1. Synthesis", caption_kind="scheme"),
        _scheme("m2", caption="Figure 1. Scope", caption_kind="figure"),
    ], paper_id="W1", doc_id="W1-main")
    doc_si = _doc("si", [
        _scheme("s1", caption="1 H-NMR of 4a"),
        _scheme("s2", bbox=(0.1, 0.1, 0.9, 0.9), w=1800, h=2700,
                section_id="sec-nmr"),
        _scheme("s3", bbox=(0.1, 0.2, 0.5, 0.4), w=1200, h=400),
    ], sections=[_section("sec-nmr", title="NMR Spectra")],
       paper_id="W1", doc_id="W1-si")
    doc_other = _doc("main", [
        _scheme("o1", caption="Scheme 2. Route", caption_kind="scheme"),
    ], paper_id="W2", doc_id="W2-main")

    index = {
        "schema": "chemex.docling-assets-index.v1",
        "documents": [
            {"doc_id": "W1-main", "paper_id": "W1", "doc_type": "main",
             "parse_dir": write_doc("W1-main", doc_main)},
            {"doc_id": "W1-si", "paper_id": "W1", "doc_type": "si",
             "parse_dir": write_doc("W1-si", doc_si)},
            {"doc_id": "W2-main", "paper_id": "W2", "doc_type": "main",
             "parse_dir": write_doc("W2-main", doc_other)},
        ],
    }
    index_path = tmp_path / "docling_assets_index.json"
    index_path.write_text(json.dumps(index), encoding="utf-8")
    out_path = tmp_path / "summary" / "scheme_filter_summary.json"

    summary = filter_assets_index(index_path, out_path)
    assert out_path.exists()
    on_disk = json.loads(out_path.read_text(encoding="utf-8"))
    assert on_disk["totals"] == summary["totals"]
    assert summary["errors"] == []
    assert summary["document_count"] == 3
    assert summary["paper_count"] == 2
    assert summary["totals"]["total"] == 6
    assert summary["kept_schemes"] == 3
    assert summary["filtered"] == 3
    assert summary["blocked_spectra"] == 2
    assert summary["reason_distribution"] == {
        "explicit_scheme_caption": 2,
        "main_body_caption": 1,
        "spectrum_or_chromatogram": 2,
        "unlabeled_si_picture": 1,
    }
    w1 = summary["per_paper"]["W1"]
    assert w1["docs"] == 2
    assert w1["kept_schemes"] == 2
    assert w1["blocked_spectra"] == 2
    assert w1["filtered"] == 3
    assert w1["reason_distribution"] == {
        "explicit_scheme_caption": 1,
        "main_body_caption": 1,
        "spectrum_or_chromatogram": 2,
        "unlabeled_si_picture": 1,
    }
    for doc in summary["documents"]:
        assert {"kept_schemes", "blocked_spectra", "reason_distribution"} <= set(doc)
        assert doc["kept_schemes"] + doc["counts"]["filtered"] == doc["counts"]["total"]
    assert summary["content_sha256"]
    # batch helper is deterministic apart from generated_at/summary_path
    s2 = filter_assets_index(index_path, None)
    assert s2["content_sha256"] == summary["content_sha256"]
    assert s2["totals"] == summary["totals"]
