"""Shared main-text condition parser (P2-1: one solvent table for every extractor).

Both ``extract._condition_guess`` (heuristic) and ``auto_extract._conditions``
(legacy-auto) used to carry their own regex + solvent list with different members
and no canonicalisation.  This module is the single implementation: aliases map
to one canonical solvent name so the ledger stores ``CH2Cl2`` whether the prose
said "DCM" or "dichloromethane".
"""
from __future__ import annotations

import re
from typing import Any

#: token (case-insensitive, word-bounded) -> canonical solvent name.
SOLVENT_ALIASES: tuple[tuple[str, str], ...] = (
    ("CH2Cl2", "CH2Cl2"), ("dichloromethane", "CH2Cl2"), ("DCM", "CH2Cl2"),
    ("CHCl3", "CHCl3"), ("chloroform", "CHCl3"),
    ("toluene", "toluene"), ("THF", "THF"), ("tetrahydrofuran", "THF"),
    ("EtOAc", "EtOAc"), ("ethyl acetate", "EtOAc"), ("MeOAc", "MeOAc"),
    ("MeOH", "MeOH"), ("methanol", "MeOH"), ("EtOH", "EtOH"), ("ethanol", "EtOH"),
    ("DMF", "DMF"), ("DMSO", "DMSO"), ("MeCN", "MeCN"), ("CH3CN", "MeCN"), ("acetonitrile", "MeCN"),
    ("Et2O", "Et2O"), ("dioxane", "dioxane"), ("acetone", "acetone"),
)
TEMP_RE = re.compile(r"(-?\d+(?:\.\d+)?)\s*(?:°\s*C|℃|oC)")
TIME_RE = re.compile(r"(\d+(?:\.\d+)?)\s*(h|hr|hours?|min)\b", flags=re.I)


def parse_conditions(text: str) -> dict[str, Any]:
    """Solvent (canonical), temperature_c, time_h and the empty V1.1 condition scaffold."""
    low = text.casefold()
    solvent = next((name for token, name in SOLVENT_ALIASES if re.search(r"\b" + re.escape(token.casefold()) + r"\b", low)), None)
    temp = TEMP_RE.search(text)
    time_m = TIME_RE.search(text); time_h = None
    if time_m:
        value = float(time_m.group(1)); time_h = value / 60 if time_m.group(2).lower().startswith("min") else value
        time_h = int(time_h) if time_h.is_integer() else time_h
    return {"solvent": solvent, "temperature_c": float(temp.group(1)) if temp else None, "time_h": time_h,
            "reagents": [], "atmosphere": None, "scale_mmol": None, "notes": None}
