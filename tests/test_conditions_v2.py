"""P0 conditions hardening regressions (task-8).

Covers the W217 systematic artefacts: a melting-point range hyphen read as a
negative temperature ("85-87 °C" -> -87), 1H/3H IUPAC locants and NMR labels
read as time, and characterisation blocks leaking into the shared condition
parser through legacy-auto extraction.
"""
from __future__ import annotations

import pytest

from chemex import auto_extract, conditions, extract

EMPTY = conditions.empty_conditions()

# Representative W217 SI characterisation block (4a) - the full text includes
# m.p., 1H/13C NMR, IR, ESI-MS and elemental analysis.
W217_4A_SNIPPET = (
    "3,3a,4,9b-Tetrahydro-1-phenyl-1H-chromeno[4,3-c]isoxazole (4a): White solid, "
    "m.p.: 85-87 °C; 1H NMR (300 MHz, CDCl3): δ (ppm) 2.99-3.09 (m, 1H), "
    "4.03-4.14 (m, 2H), 4.23-4.35 (m, 2H), 4.87 (d, J = 7.8 Hz, 1H), "
    "6.98 (d, J = 8.1 Hz, 1H), 7.04-7.14 (m, 2H), 7.25-7.29 (m, 3H); "
    "13C NMR (75 MHz, CDCl3): δ (ppm) 40.8, 63.4, 65.3, 68.1, 115.5; "
    "IR (KBr): 3031, 2873, 1587 cm-1; ESI-MS (m/z): 254 [M + H]; "
    "Anal. Calcd for C16H15NO2: C, 75.87; H, 5.97; N, 5.53. Found: C, 75.80; H, 5.91; N, 5.44."
)
HRMS_SNIPPET = (
    "HRMS (ESI) m/z calcd for C16H14ClNO2 [M + H]+ 271.0731, found 271.0732."
)
PROCEDURE = (
    "The nitrone was stirred in DCM at 0 °C for 45 min, then warmed to reflux "
    "in dichloromethane."
)


# --------------------------------------------------------------------------- #
# Temperature: m.p./b.p. ranges must not become negative temperatures
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("text", [
    "m.p.: 85-87 °C",
    "m.p.: 85–87 °C",
    "m.p. 85 - 87 °C",
    "m.p. 85 to 87 °C",
    "mp: 113–115 oC",
    "Mp: 134–136 °C",
    "b.p. 120-122 °C",
    "b.p. 120 °C",
    "boiling point 120–122 °C",
    "m.p. 85 °C",
    "m.p. >250 °C (decomp.)",
    "85-87 °C",
    "85 - 87 °C",
])
def test_melting_boiling_points_are_never_temperature(text):
    assert conditions.parse_conditions(text)["temperature_c"] is None


@pytest.mark.parametrize("text,expected", [
    ("at -78 °C", -78.0),
    ("stirred at -78 °C for 2 h", -78.0),
    ("at −78 °C", -78.0),
    ("at –78 °C", -78.0),
    ("at 0 °C", 0.0),
    ("heated at 60 °C", 60.0),
    ("at 25 oC", 25.0),
    ("heated at 110 °C for 24 h", 110.0),
    ("at -100 °C", -100.0),
])
def test_genuine_temperatures_still_parse(text, expected):
    assert conditions.parse_conditions(text)["temperature_c"] == expected


def test_negative_temperature_and_time_survive_together():
    parsed = conditions.parse_conditions("stirred at -78 °C for 2 h")
    assert parsed["temperature_c"] == -78.0 and parsed["time_h"] == 2


def test_range_mask_does_not_hide_a_later_real_temperature():
    parsed = conditions.parse_conditions("m.p.: 85-87 °C; stirred at 60 °C for 1.5 h")
    assert parsed["temperature_c"] == 60.0
    assert parsed["time_h"] == 1.5


def test_temperature_regex_itself_does_not_take_a_range_hyphen_as_sign():
    assert conditions.TEMP_RE.search("m.p.: 85-87 °C") is None
    match = conditions.TEMP_RE.search("at -78 °C")
    assert match is not None and float(match.group(1)) == -78.0


# --------------------------------------------------------------------------- #
# Time: IUPAC hydrogen locants and NMR blocks are not hours
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("text", [
    "3,3a,4,9b-Tetrahydro-1-phenyl-1H-chromeno[4,3-c]isoxazole",
    "8-Nitro-1-phenyl-1,3a,4,9b-tetrahydro-3H-chromeno[4,3-c]isoxazole",
    "3H-chromeno[4,3-c]isoxazole",
    "1H-benzo[f]chromeno[4,3-c]isoxazole",
    "2H-pyran",
    "1H-imidazole",
    "2H-tetrazole",
    "1h-chromeno",
    "2h-pyran",
])
def test_iupac_hydrogen_locants_are_not_hours(text):
    assert conditions.parse_conditions(text)["time_h"] is None


@pytest.mark.parametrize("text", [
    "1H NMR (300 MHz, CDCl3): δ 7.25 (s, 1H), 4.03 (m, 2H), 2.99 (s, 3H).",
    "13C NMR (101 MHz, CDCl3): δ 160.1, 132.4, 24.5, 14.2.",
    "13C{1H} NMR (100 MHz, CDCl3) δ 20.0, 160.0.",
    "1H and 13C NMR spectra were recorded at 400 MHz.",
    "1h nmr (300 MHz, CDCl3) δ 7.25 (s, 1H)",
    "1H NMR (400 MHz, DMSO-d6) δ 7.20 (d, J = 8.0 Hz, 1H).",
])
def test_nmr_blocks_are_not_time(text):
    assert conditions.parse_conditions(text)["time_h"] is None


@pytest.mark.parametrize("text,expected", [
    ("stirred for 12 h", 12),
    ("45 min", 0.75),
    ("1.5 h", 1.5),
    ("2 hr", 2),
    ("2 hrs", 2),
    ("3 hours", 3),
    ("1 hour", 1),
    ("30 minutes", 0.5),
    ("reflux for 12 h", 12),
    ("at 60 °C for 4 h", 4),
    ("for 24 h", 24),
    ("for 168 h", 168),
])
def test_real_times_still_parse(text, expected):
    assert conditions.parse_conditions(text)["time_h"] == expected


@pytest.mark.parametrize("text", [
    "stirred for 0 h",
    "stirred for 0.1 min",
    "stirred for 169 h",
    "stirred for 1000 h",
    "stirred for 2-3 h",
    "stirred for 2–3 h",
    "stirred for 2 to 3 h",
    "300 MHz",
    "25 Hz",
    "C16H14ClNO2",
    "compound 3H",
    "1H NMR (300 MHz, CDCl3)",
])
def test_implausible_or_boundary_time_tokens_are_rejected(text):
    assert conditions.parse_conditions(text)["time_h"] is None


def test_time_regex_itself_rejects_locants_and_nmr():
    assert conditions.TIME_RE.search("1H-chromeno") is None
    assert conditions.TIME_RE.search("3H-chromeno") is None
    assert conditions.TIME_RE.search("2H-pyran") is None
    assert conditions.TIME_RE.search("1H NMR") is None
    assert conditions.TIME_RE.search("13C NMR") is None
    match = conditions.TIME_RE.search("stirred for 12 h")
    assert match is not None and match.group(1) == "12" and match.group(2) == "h"


# --------------------------------------------------------------------------- #
# Characterisation helper and auto_extract guard
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("text", [
    W217_4A_SNIPPET,
    HRMS_SNIPPET,
    "m.p. 85-87 °C",
    "b.p. 120-122 °C",
    "1H NMR (300 MHz, CDCl3): δ 7.25 (s, 1H).",
    "13C NMR (101 MHz, CDCl3): δ 160.1, 24.5.",
    "1H and 13C NMR spectra were recorded at 400 MHz.",
    "IR (KBr): 3031, 2873 cm-1",
    "Anal. Calcd for C16H15NO2: C, 75.87; H, 5.97; N, 5.53.",
    "Spectral data of chromano[4,3-c]isoxazoles",
    "[α]D 25 = +12.4 (c 1.0, CHCl3)",
])
def test_is_characterization_text_positive(text):
    assert conditions.is_characterization_text(text) is True


@pytest.mark.parametrize("text", [
    PROCEDURE,
    "stirred at 60 °C for 4 h",
    "reflux for 12 h",
    "in acetonitrile",
    "The reaction was monitored by TLC.",
    "3,3a,4,9b-Tetrahydro-1-phenyl-1H-chromeno[4,3-c]isoxazole",
    "2H-pyran",
    "in DMSO at 25 °C for 1 h",
    "A solution of 1a (1.0 mmol) in THF was added and the reaction was stirred for 30 min.",
    "",
])
def test_is_characterization_text_negative(text):
    assert conditions.is_characterization_text(text) is False


def test_is_characterization_text_handles_none():
    assert conditions.is_characterization_text(None) is False


def test_w217_characterization_snippet_yields_no_conditions():
    parsed = conditions.parse_conditions(W217_4A_SNIPPET)
    assert parsed == EMPTY
    assert parsed["temperature_c"] is None and parsed["time_h"] is None


def test_hrms_snippet_yields_no_conditions():
    assert conditions.parse_conditions(HRMS_SNIPPET) == EMPTY


def test_nmr_block_incidental_solvent_does_not_leak():
    block = ("1H NMR (400 MHz, DMSO-d6) δ 7.20 (d, J = 8.0 Hz, 1H), 4.10 (s, 2H); "
             "13C NMR (101 MHz, DMSO-d6) δ 160.0, 20.0.")
    assert conditions.parse_conditions(block) == EMPTY


@pytest.mark.parametrize("text", [
    W217_4A_SNIPPET,
    HRMS_SNIPPET,
    "1H NMR (300 MHz, CDCl3): δ 7.25 (s, 1H).",
    "b.p. 120-122 °C",
])
def test_auto_extract_never_calls_parser_on_characterization(text, monkeypatch):
    calls: list[str] = []
    real_parse = conditions.parse_conditions

    def spy(value):
        calls.append(value)
        return real_parse(value)

    monkeypatch.setattr(conditions, "parse_conditions", spy)
    assert auto_extract._conditions(text) == EMPTY
    assert calls == []                       # parser never saw the characterisation text


def test_auto_extract_still_parses_ordinary_condition_prose(monkeypatch):
    calls: list[str] = []
    real_parse = conditions.parse_conditions

    def spy(value):
        calls.append(value)
        return real_parse(value)

    monkeypatch.setattr(conditions, "parse_conditions", spy)
    parsed = auto_extract._conditions(PROCEDURE)
    assert calls == [PROCEDURE]
    assert parsed["solvent"] == "CH2Cl2"
    assert parsed["temperature_c"] == 0.0 and parsed["time_h"] == 0.75
    assert parsed == extract._condition_guess(PROCEDURE)


def test_legacy_auto_draft_keeps_yield_but_drops_characterization_conditions():
    doc = {"paper_id": "W2176528826", "doc_id": "DOC-W217-SI", "doc_type": "si"}
    row = {"doc": doc, "id": "named-4a", "snippet": W217_4A_SNIPPET,
           "name": "3,3a,4,9b-Tetrahydro-1-phenyl-1H-chromeno[4,3-c]isoxazole",
           "label": "4a", "yield_raw": "86%", "yield_type": None, "ee": None,
           "page": 2, "extra_evidence": None}
    draft = auto_extract._draft(row, 2, {})
    assert draft["conditions"] == EMPTY
    assert draft["yield_raw"] == "86%"
    assert draft["reaction_title"] == row["name"]
    assert draft["evidence"][0]["quote"] == W217_4A_SNIPPET[:360]


def test_legacy_auto_draft_still_parses_conditions_from_procedure_text():
    doc = {"paper_id": "W2176528826", "doc_id": "DOC-W217-MAIN", "doc_type": "main"}
    row = {"doc": doc, "id": "proc-1", "snippet": PROCEDURE,
           "name": "3,3a,4,9b-Tetrahydro-1-phenyl-1H-chromeno[4,3-c]isoxazole",
           "label": "4a", "yield_raw": "86%", "yield_type": None, "ee": None,
           "page": 1, "extra_evidence": None}
    draft = auto_extract._draft(row, 2, {})
    assert draft["conditions"]["solvent"] == "CH2Cl2"
    assert draft["conditions"]["temperature_c"] == 0.0
    assert draft["conditions"]["time_h"] == 0.75
