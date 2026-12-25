"""Canonical computability gates owned by ChemEx (stdlib only).

LitRxn never imports this module: it reads the versioned read-only view made by
`eligibility_view_record` / `build_eligibility_view_package` below.  The writer
records the effective (`computable`) and override-free (`derived_*`) values
separately; a reader without a known rule version must answer `unknown`.

Two explicit metrics are exposed:

* structure_yield_ready(rec) is the historical ("V1") computability
  predicate: product outcome, numeric yield_value, single_step
  yield_scope, valid structure_status and no blocking flags.  For
  backward compatibility a record that already carries an explicit boolean
  computable field keeps that value as an override; this is why LitRxn's
  computable is an alias of structure_yield_ready.
* evidence_verified_computable(rec) additionally requires field-level
  evidence for both the structure and conditions domains.  It is the stronger
  gate intended for downstream training/ML; it is independent of review
  status (human confirmation is a separate gate).

Blocking flags
--------------
The six historical structure/calculation blocking flags are kept and three
conflict flags (main/SI disagreement, total yield of a mixture, HRMS mismatch)
now block as well.  gate_details() reports which blocking flags are active
and lists the derived failure codes.

Evidence policy
---------------
Evidence rows may come from the ChemEx evidence table (attached to the
record by LitRxn) or from a JSONL record's evidence list.  An evidence row
is valid for one of the two domains when:

1. field_path (comma/semicolon separated, then dot separated) contains a
   token that belongs to the domain.  Structure tokens include structure,
   structure.*, reactants, products, formed_*, ring_*, dipole_*,
   dipolarophile_*, author_ring_description, ring_assignment and friends.
   Conditions tokens include conditions, conditions.*, solvent,
   temperature_c, time_h, reagents and friends.  Evidence without a
   recognised field_path is not counted for either domain (a generic text
   quote does not tell us which field it supports).
2. It has a non-empty quote (source_text, quote or text).
3. Its evidence_type is a documentary evidence type (text, experimental,
   procedure, scheme/caption, table, characterization, abstract, legacy,
   supplement, HRMS/OCSR, ...).  A missing type defaults to text like in
   extract.py.  We deliberately do NOT hard-exclude
   legacy_docindex_named_block or si_characterization when field_path
   explicitly names conditions: W217 table/footnote evidence can legitimately
   be tagged that way.  The field path is the domain signal.
4. It is not explicitly marked as fabricated: synthetic/forged/placeholder/
   fake/dummy/mock tokens in evidence_type, truthy marker keys such as
   synthetic: true, a bracketed marker in the quote (e.g. "[synthetic] 82%")
   or a label prefix such as "synthetic: ...".  A legitimate chemistry
   sentence containing the word "synthetic" is not rejected by itself.

A missing or empty evidence table is not an error: both evidence booleans are
simply false.  The ChemEx store exporter tolerates an absent evidence table.

Role taxonomy
-------------
scope_candidate (the legacy Tier-2 auto-extraction role) is folded to scope
by normalize_role().  Other roles are only trimmed/lowercased so older
taxonomies remain visible instead of being silently renamed.
"""
from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping
from datetime import datetime, timezone
from typing import Any

__all__ = [
    "BLOCKING_FLAGS", "STRUCTURE_BLOCKING_FLAGS", "CONFLICT_BLOCKING_FLAGS",
    "STRUCTURE_FIELD_TOKENS", "CONDITIONS_FIELD_TOKENS",
    "normalize_role", "reaction_role", "blocking_flags", "field_path_domains",
    "is_relevant_evidence_type", "is_fabricated_evidence", "evidence_details",
    "derived_structure_yield_ready", "structure_yield_ready",
    "evidence_verified_computable", "gate_details", "computable",
    "annotate_records", "attach_evidence", "row_fields", "stats_metrics",
    "ELIGIBILITY_VIEW_CONTRACT", "ELIGIBILITY_SCHEMA_VERSION", "ELIGIBILITY_RULE_VERSION",
    "ELIGIBILITY_VIEW_RULE_VERSIONS", "ELIGIBILITY_VIEW_FILE", "ELIGIBILITY_VIEW_MANIFEST",
    "missing_criteria", "review_proof", "eligibility_view_record", "summarize_eligibility_records",
    "build_eligibility_view_package", "ELIGIBILITY_CRITERIA_KEYS",
    "non_production_reasons", "evidence_refs", "evidence_sha256", "valid_evidence_rows",
    "reaction_content", "reaction_content_sha256",
]

# ---------------------------------------------------------------------------
# Blocking flags (historical six + conflict flags)

STRUCTURE_BLOCKING_FLAGS = frozenset((
    "STRUCTURE_INVALID",
    "STRUCTURE_NEEDS_REVIEW",
    "STRUCTURE_INCOMPLETE",
    "STRUCTURE_PARTIAL_NO_REACTANTS",
    "STRUCTURE_PARTIAL_NO_PRODUCTS",
    "CALCULATION_INPUT_INVALIDATED",
))

CONFLICT_BLOCKING_FLAGS = frozenset((
    "MAIN_SI_VALUE_DIFFERS_REVIEW_REQUIRED",
    "MIXTURE_YIELD_IS_TOTAL",
    "HRMS_MISMATCH",
))

BLOCKING_FLAGS = STRUCTURE_BLOCKING_FLAGS | CONFLICT_BLOCKING_FLAGS

# Compatibility alias for callers that used the old LitRxn/query constant.
CONFLICT_FLAGS = CONFLICT_BLOCKING_FLAGS

# ---------------------------------------------------------------------------
# Role taxonomy

ROLE_ALIASES = {"scope_candidate": "scope"}


def normalize_role(role: Any) -> str | None:
    """Normalise a reaction_role value (scope_candidate -> scope)."""
    if role is None:
        return None
    text = str(role).strip()
    if not text:
        return None
    key = text.casefold()
    return ROLE_ALIASES.get(key, key)


def reaction_role(rec: Any) -> str | None:
    """Return the normalised role from a record (top level, payload or tags)."""
    if not isinstance(rec, Mapping):
        return None
    role = rec.get("reaction_role")
    if role is None:
        payload = _payload(rec)
        role = payload.get("reaction_role")
    if role is None:
        tags = rec.get("tags")
        if isinstance(tags, Mapping):
            role = tags.get("reaction_role")
    return normalize_role(role)


# ---------------------------------------------------------------------------
# Field-path domain classification

STRUCTURE_FIELD_TOKENS = frozenset((
    "structure", "structure_status", "structure_hash", "reaction_smiles",
    "smiles", "reactant", "reactants", "reactant_smiles", "product", "products",
    "product_smiles", "formed_bonds", "broken_bonds", "formed_ring_sizes",
    "target_carbocycle_sizes", "product_ring_sizes", "product_carbocycle_sizes",
    "dipole_class", "dipolarophile_class", "ring_assignment",
    "author_ring_description",
))

CONDITIONS_FIELD_TOKENS = frozenset((
    "conditions", "condition", "solvent", "solvents", "temperature",
    "temperature_c", "temperature_k", "temp", "temp_c", "time", "time_h",
    "time_min", "time_s", "reagents", "reagent", "catalyst", "catalysts",
    "additive", "additives", "atmosphere", "concentration", "concentration_m",
    "equiv", "equivalents",
))


def _field_path_tokens(field_path: Any) -> list[str]:
    """Split a field_path into lowercase comma/semicolon and dot tokens."""
    if field_path is None:
        return []
    if isinstance(field_path, (list, tuple, set, frozenset)):
        out: list[str] = []
        for item in field_path:
            out.extend(_field_path_tokens(item))
        return out
    if not isinstance(field_path, str):
        field_path = str(field_path)
    tokens: list[str] = []
    for chunk in re.split(r"[,;|]", field_path):
        chunk = chunk.strip()
        if not chunk:
            continue
        tokens.append(chunk.casefold())
        tokens.extend(part.strip().casefold() for part in chunk.split(".") if part.strip())
    return tokens


def field_path_domains(field_path: Any) -> frozenset[str]:
    """Return the evidence domains a field_path refers to.

    Domains are "structure" and "conditions".  A field path may support both
    (e.g. a combined quote) and may be a comma-separated list such as
    "yield_raw,selectivity.dr,conditions".
    """
    domains: set[str] = set()
    for token in _field_path_tokens(field_path):
        if (token in STRUCTURE_FIELD_TOKENS or token.startswith("structure")
                or token.startswith("ring_") or token.startswith("dipole_")
                or token.startswith("dipolarophile")):
            domains.add("structure")
        if (token in CONDITIONS_FIELD_TOKENS or token.startswith("conditions")
                or token.startswith("condition_")):
            domains.add("conditions")
    return frozenset(domains)


# ---------------------------------------------------------------------------
# Evidence validity / fabricated markers

EVIDENCE_QUOTE_KEYS = ("source_text", "quote", "text")
EVIDENCE_FIELD_PATH_KEYS = ("field_path", "field_paths", "fields", "field")

_SYNTHETIC_TOKEN_RE = re.compile(
    r"(synthetic|forged|fabricated|placeholder|fake|dummy|mock)", re.IGNORECASE)
# Documentary evidence_type values we consider relevant.  This is deliberately
# broad: it also admits legacy_docindex_named_block / si_characterization and
# future table/scheme types whenever field_path names the domain explicitly.
_RELEVANT_EVIDENCE_TYPE_RE = re.compile(
    r"(text|experimental|procedure|scheme|caption|table|characteri[sz]|abstract|"
    r"hrms|mass|nmr|ocsr|structure|condition|legacy|supplement|supporting|si_|"
    r"quote|evidence|figure|assay|yield|selectivity|paragraph|narrative|manual)",
    re.IGNORECASE)

_SYNTHETIC_EXACT = frozenset((
    "synthetic", "forged", "fabricated", "placeholder", "fake", "dummy", "mock",
    "[synthetic]", "[forged]", "[fabricated]", "[placeholder]",
))
_BRACKET_SYNTHETIC_RE = re.compile(
    r"[\[(]\s*(?:synthetic|forged|fabricated|placeholder|fake|dummy|mock)\b[^\])]*[\])]",
    re.IGNORECASE)
_LABEL_SYNTHETIC_RE = re.compile(
    r"(?:^|\n)\s*(?:synthetic|forged|fabricated|placeholder|fake|dummy|mock)"
    r"\s*(?:evidence|quote|placeholder|marker|example)?\s*[:=]",
    re.IGNORECASE)

def _flag_truthy(value: Any) -> bool:
    if value is True:
        return True
    if isinstance(value, str):
        return value.strip().casefold() in {"1", "true", "yes", "y"}
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return value == 1
    return False


def is_fabricated_evidence(ev: Any) -> bool:
    """True when an evidence row is explicitly marked synthetic/forged/etc.

    This is a narrow marker check (type token, truthy marker key, bracketed
    quote tag, label prefix) so ordinary scientific prose mentioning
    "synthetic" is not rejected.
    """
    if not isinstance(ev, Mapping):
        return True
    for key, value in ev.items():
        lowered = str(key).casefold()
        if any(tok in lowered for tok in ("synthetic", "forged", "fabricated", "placeholder", "fake", "dummy", "mock")):
            if _flag_truthy(value):
                return True
    for key in ("evidence_type", "source_kind", "provenance", "origin"):
        value = ev.get(key)
        if isinstance(value, str) and _SYNTHETIC_TOKEN_RE.search(value):
            return True
    for key in ("source_text", "quote", "text", "locator"):
        value = ev.get(key)
        if not isinstance(value, str):
            continue
        text = value.strip()
        if not text:
            continue
        if text.casefold() in _SYNTHETIC_EXACT:
            return True
        if _BRACKET_SYNTHETIC_RE.search(text) or _LABEL_SYNTHETIC_RE.search(text):
            return True
    return False


def is_relevant_evidence_type(value: Any) -> bool:
    """Whether an evidence_type is a recognised documentary evidence type."""
    if value is None:
        text = "text"  # same default as extract.py when an entry omits it
    else:
        text = str(value).strip()
        if not text:
            text = "text"
    if _SYNTHETIC_TOKEN_RE.search(text):
        return False
    return bool(_RELEVANT_EVIDENCE_TYPE_RE.search(text))


def _evidence_quote(ev: Mapping[str, Any]) -> str:
    for key in EVIDENCE_QUOTE_KEYS:
        value = ev.get(key)
        if isinstance(value, str) and value.strip():
            return value
    return ""


def _evidence_field_path(ev: Mapping[str, Any]) -> Any:
    for key in EVIDENCE_FIELD_PATH_KEYS:
        if key in ev and ev.get(key) not in (None, ""):
            return ev.get(key)
    return None


def _evidence_rows(value: Any) -> list[Mapping[str, Any]]:
    if value is None:
        return []
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except Exception:
            return []
    if isinstance(value, Mapping):
        return [value]
    if isinstance(value, (list, tuple)):
        return [item for item in value if isinstance(item, Mapping)]
    return []


def evidence_details(evidence: Any) -> dict[str, Any]:
    """Classify evidence rows into the structure and conditions domains."""
    rows = _evidence_rows(evidence)
    structure_rows = 0
    conditions_rows = 0
    for ev in rows:
        if is_fabricated_evidence(ev):
            continue
        if not _evidence_quote(ev).strip():
            continue
        if not is_relevant_evidence_type(ev.get("evidence_type")):
            continue
        domains = field_path_domains(_evidence_field_path(ev))
        if "structure" in domains:
            structure_rows += 1
        if "conditions" in domains:
            conditions_rows += 1
    return {
        "evidence_rows": len(rows),
        "structure_evidence": structure_rows > 0,
        "conditions_evidence": conditions_rows > 0,
        "structure_evidence_rows": structure_rows,
        "conditions_evidence_rows": conditions_rows,
    }


# ---------------------------------------------------------------------------
# Core gate predicates

def _payload(rec: Mapping[str, Any]) -> Mapping[str, Any]:
    payload = rec.get("payload")
    if isinstance(payload, str):
        try:
            payload = json.loads(payload)
        except Exception:
            payload = None
    return payload if isinstance(payload, Mapping) else {}


def _top_or_payload(rec: Mapping[str, Any], key: str) -> Any:
    """Top-level field, falling back to payload only when the key is absent.

    This preserves the historical LitRxn behaviour for records that explicitly
    carry a top-level None (e.g. a non-numeric yield) while still reading
    payload-only records gracefully.
    """
    if key in rec:
        return rec.get(key)
    return _payload(rec).get(key)


def _structure_status(rec: Mapping[str, Any]) -> Any:
    status = rec.get("structure_status")
    if not status:  # same fallback as the old LitRxn predicate (None or "")
        structure = _payload(rec).get("structure")
        if isinstance(structure, Mapping):
            status = structure.get("structure_status")
    return status


def _normalise_flags(value: Any) -> set[str]:
    if value is None:
        return set()
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return set()
        try:
            value = json.loads(text)
        except Exception:
            value = re.split(r"[,;\s]+", text)
    if isinstance(value, Mapping):
        value = list(value)
    if isinstance(value, (list, tuple, set, frozenset)):
        return {str(item).strip() for item in value if item is not None and str(item).strip()}
    return set()


def _flags(rec: Mapping[str, Any]) -> set[str]:
    if "flags" in rec and rec.get("flags") is not None:
        return _normalise_flags(rec.get("flags"))
    return _normalise_flags(_payload(rec).get("flags"))


def blocking_flags(rec: Any) -> frozenset[str]:
    """Return the blocking flags present on a record (empty when none)."""
    if not isinstance(rec, Mapping):
        return frozenset()
    return frozenset(_flags(rec) & BLOCKING_FLAGS)


def _derived_failures(rec: Mapping[str, Any]) -> list[str]:
    failures: list[str] = []
    if _top_or_payload(rec, "outcome") != "product":
        failures.append("OUTCOME_NOT_PRODUCT")
    value = _top_or_payload(rec, "yield_value")
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        failures.append("YIELD_VALUE_NOT_NUMERIC")
    if _top_or_payload(rec, "yield_scope") != "single_step":
        failures.append("YIELD_SCOPE_NOT_SINGLE_STEP")
    if _structure_status(rec) != "valid":
        failures.append("STRUCTURE_NOT_VALID")
    if _flags(rec) & BLOCKING_FLAGS:
        failures.append("BLOCKING_FLAGS")
    return failures


def derived_structure_yield_ready(rec: Any) -> bool:
    """The V1 predicate computed from fields, ignoring any explicit override."""
    if not isinstance(rec, Mapping):
        return False
    return not _derived_failures(rec)


def structure_yield_ready(rec: Any) -> bool:
    """Public metric: historical computable predicate.

    An explicit boolean computable field (true only) wins, preserving the
    LitRxn V1.1 handoff contract.  Use derived_structure_yield_ready() or
    gate_details() when auditing without the override.
    """
    if not isinstance(rec, Mapping):
        return False
    if "computable" in rec:
        return rec.get("computable") is True
    return derived_structure_yield_ready(rec)


def _record_evidence(rec: Mapping[str, Any], evidence: Any = None) -> Any:
    if evidence is not None:
        return evidence
    return rec.get("evidence") if isinstance(rec, Mapping) else None


def evidence_verified_computable(rec: Any, evidence: Any = None) -> bool:
    """Public metric: structure_yield_ready AND structure+conditions evidence.

    evidence may be passed explicitly (e.g. a list of ChemEx evidence rows);
    otherwise the record's evidence list is used.  Missing evidence is not an
    error - the result is simply false.
    """
    if not isinstance(rec, Mapping) or not structure_yield_ready(rec):
        return False
    details = evidence_details(_record_evidence(rec, evidence))
    return details["structure_evidence"] and details["conditions_evidence"]


def gate_details(rec: Any, evidence: Any = None) -> dict[str, Any]:
    """Full JSON-safe evaluation of both gates for one reaction.

    The effective keys (structure_yield_ready, evidence_verified_computable)
    mirror the public metrics and therefore honour an explicit computable
    override.  The derived_* keys are the override-free evaluation used to
    audit legacy handoffs.
    """
    r = rec if isinstance(rec, Mapping) else {}
    failures = _derived_failures(r)
    derived = not failures
    override_present = "computable" in r
    override = r.get("computable") if override_present else None
    effective = (override is True) if override_present else derived
    ev = evidence_details(_record_evidence(r, evidence))
    evidence_ok = ev["structure_evidence"] and ev["conditions_evidence"]
    return {
        "structure_yield_ready": bool(effective),
        "derived_structure_yield_ready": bool(derived),
        "evidence_verified_computable": bool(effective and evidence_ok),
        "derived_evidence_verified_computable": bool(derived and evidence_ok),
        "computable_override": override if override_present else None,
        "override_used": bool(override_present),
        "blocking_flags": sorted(_flags(r) & BLOCKING_FLAGS),
        "failures": failures,
        "structure_evidence": ev["structure_evidence"],
        "conditions_evidence": ev["conditions_evidence"],
        "structure_evidence_rows": ev["structure_evidence_rows"],
        "conditions_evidence_rows": ev["conditions_evidence_rows"],
        "evidence_rows": ev["evidence_rows"],
        "reaction_role": reaction_role(r),
    }


#: Explicit alias: computable and structure_yield_ready are the same gate.
computable = structure_yield_ready


# ---------------------------------------------------------------------------
# View/row adapters used by LitRxn (kept here so the gate logic has one home).

def annotate_records(recs: Any) -> list[Any]:
    """Attach the two public metrics to in-memory records (computable is an alias)."""
    recs = list(recs)
    for rec in recs:
        details = gate_details(rec)
        rec["structure_yield_ready"] = details["structure_yield_ready"]
        rec["evidence_verified_computable"] = details["evidence_verified_computable"]
        rec.setdefault("computable", details["structure_yield_ready"])
        if details["reaction_role"] is not None:
            rec["reaction_role"] = details["reaction_role"]  # normalised (scope_candidate -> scope)
    return recs


def attach_evidence(con: Any, recs: Any) -> list[Any]:
    """Attach ChemEx SQLite evidence rows to view records (absent table = no-op).

    The query is read-only: the caller owns the connection and opens it in
    SQLite mode=ro with query_only=ON.  A missing evidence table or a table
    without reaction_id leaves every rec's evidence list empty.
    """
    recs = list(recs)
    for rec in recs:
        rec["evidence"] = []
    if not recs:
        return recs
    try:
        found = con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='evidence' LIMIT 1").fetchone()
        if found is None:
            return recs
        columns = {str(row[1]).lower() for row in con.execute("PRAGMA table_info(evidence)")}
        if "reaction_id" not in columns:
            return recs
        order = "evidence_id" if "evidence_id" in columns else "rowid"
        ids = list(dict.fromkeys(str(rec.get("reaction_id")) for rec in recs if rec.get("reaction_id") is not None))
        by_id: dict[str, list[Any]] = {}
        for start in range(0, len(ids), 400):
            chunk = ids[start:start + 400]
            sql = "SELECT * FROM evidence WHERE reaction_id IN (" + ",".join("?" * len(chunk)) + ") ORDER BY " + order
            for row in con.execute(sql, chunk):
                item = dict(row)
                by_id.setdefault(str(item.get("reaction_id")), []).append(item)
        for rec in recs:
            rec["evidence"] = by_id.get(str(rec.get("reaction_id")), [])
    except Exception:
        for rec in recs:
            rec["evidence"] = []
    return recs


def row_fields(rec: Any) -> dict[str, Any]:
    """The gate fields LitRxn adds to each query row."""
    d = gate_details(rec)
    return {"computable": d["structure_yield_ready"], "structure_yield_ready": d["structure_yield_ready"],
            "evidence_verified_computable": d["evidence_verified_computable"],
            "structure_evidence": d["structure_evidence"], "conditions_evidence": d["conditions_evidence"],
            "blocking_flags": d["blocking_flags"], "reaction_role": d["reaction_role"]}


def stats_metrics(recs: Any) -> dict[str, Any]:
    """New gate/evidence counters for LitRxn stats (legacy keys stay in query.py)."""
    recs = list(recs)
    details = [gate_details(rec) for rec in recs]
    ready = [d["structure_yield_ready"] for d in details]
    verified = [d["evidence_verified_computable"] for d in details]
    roles = [d["reaction_role"] or "unknown" for d in details]

    def by_role(flags: list[bool]) -> dict[str, int]:
        out = {role: 0 for role in sorted(set(roles))}
        for role, flag in zip(roles, flags):
            if flag:
                out[role] += 1
        return out

    return {
        "reactions_structure_yield_ready": sum(ready),
        "reactions_evidence_verified_computable": sum(verified),
        "reactions_evidence_verified_computation_ready": sum(
            rec.get("review_status") == "human_confirmed" and flag for rec, flag in zip(recs, verified)),
        "reactions_structure_evidence": sum(1 for d in details if d["structure_evidence"]),
        "reactions_conditions_evidence": sum(1 for d in details if d["conditions_evidence"]),
        "reactions_structure_yield_ready_by_role": by_role(ready),
        "reactions_evidence_verified_computable_by_role": by_role(verified),
    }


# ---------------------------------------------------------------------------
# Versioned read-only eligibility view (chemex-eligibility-view-v1)
#
# The view is the ONLY eligibility input for standalone LitRxn.  The writer
# records both the effective value (historical `computable`: an explicit override
# wins over the derived rule) and the override-free `derived_*` values, plus
# blocking reasons, evidence references and review provenance.  A reader that
# does not know the rule version, or sees a stale revision, must answer
# `unknown` and must not turn that into a positive eligibility.

ELIGIBILITY_VIEW_CONTRACT = "chemex-eligibility-view-v1"
ELIGIBILITY_SCHEMA_VERSION = 1
ELIGIBILITY_RULE_VERSION = "chemex-eligibility-v3"
ELIGIBILITY_VIEW_RULE_VERSIONS = frozenset((ELIGIBILITY_RULE_VERSION,))
ELIGIBILITY_VIEW_FILE = "eligibility.jsonl"
ELIGIBILITY_VIEW_MANIFEST = "manifest.json"
ELIGIBILITY_CRITERIA_KEYS = ("outcome", "yield_value", "yield_scope", "structure_status")


def _criterion_value(rec: Mapping[str, Any], key: str) -> Any:
    return _structure_status(rec) if key == "structure_status" else _top_or_payload(rec, key)


def _criteria_present(rec: Mapping[str, Any], key: str) -> bool:
    value = _criterion_value(rec, key)
    return value is not None and (not isinstance(value, str) or bool(value.strip()))


def missing_criteria(rec: Any) -> list[str]:
    """Criteria with a None/empty value (or absent): unknown, not a failed value.

    A SELECT * row exposes NULL/empty columns for legacy sources; those must
    read as missing criteria instead of being treated as a decided failure.
    """
    if not isinstance(rec, Mapping):
        return list(ELIGIBILITY_CRITERIA_KEYS)
    return [key for key in ELIGIBILITY_CRITERIA_KEYS if not _criteria_present(rec, key)]


def review_proof(rec: Any, review_row: Any) -> tuple[dict[str, Any] | None, list[str]]:
    """Validate the latest ChemEx `reviews` row against the current revision.

    This is ChemEx's review-provenance judgement: only a loopback-editor
    confirm for the current revision with reviewer/event/time fields is proof.
    The returned shape matches the historical LitRxn `review` proof object.
    """
    issues: list[str] = []
    if not isinstance(rec, Mapping):
        return None, ["NOT_HUMAN_VERIFIED"]
    if rec.get("review_status") != "human_confirmed":
        issues.append("NOT_HUMAN_VERIFIED")
    if not isinstance(review_row, Mapping):
        issues.append("MISSING_REVIEW_PROOF")
    else:
        if review_row.get("decision") != "confirm":
            issues.append("REVIEW_DECISION_MISMATCH")
        if review_row.get("source") != "loopback-editor":
            issues.append("REVIEW_SOURCE_UNTRUSTED")
        if review_row.get("revision") != rec.get("revision"):
            issues.append("REVIEW_REVISION_MISMATCH")
        for src, code in (("reviewer", "MISSING_REVIEWER_ID"), ("request_id", "MISSING_REVIEW_EVENT_ID"), ("reviewed_at", "MISSING_REVIEWED_AT")):
            if not review_row.get(src):
                issues.append(code)
    revision = rec.get("revision")
    if isinstance(revision, bool) or not isinstance(revision, int) or revision < 1:
        issues.append("BAD_REVISION")
    if issues:
        return None, issues
    return {"reviewer_kind": "human", "reviewer_id": review_row["reviewer"], "decision": "confirm",
            "reviewed_at": review_row["reviewed_at"], "review_event_id": review_row["request_id"],
            "revision": review_row["revision"], "source": "loopback-editor"}, []


def _marker_sources(rec: Mapping[str, Any]) -> tuple[Any, ...]:
    payload = _payload(rec)
    payload_tags = payload.get("tags") if isinstance(payload.get("tags"), Mapping) else {}
    top_tags = rec.get("tags") if isinstance(rec.get("tags"), Mapping) else {}
    return rec, payload, payload_tags, top_tags


def _marker_truthy(rec: Mapping[str, Any], key: str) -> bool:
    return any(_flag_truthy(source.get(key)) for source in _marker_sources(rec))


def _non_production_reasons(rec: Mapping[str, Any], source_role: str) -> list[str]:
    reasons: list[str] = []
    if source_role != "production":
        reasons.append("SOURCE_NOT_PRODUCTION")
    if _marker_truthy(rec, "staging"):
        reasons.append("REHEARSAL_RECORD")
    if _marker_truthy(rec, "test_data"):
        reasons.append("TEST_DATA_RECORD")
    return reasons


non_production_reasons = _non_production_reasons


def _canon(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _evidence_ref(row: Mapping[str, Any]) -> dict[str, Any]:
    text = row.get("source_text")
    return {"evidence_id": row.get("evidence_id"), "doc_id": row.get("doc_id"),
            "physical_page": row.get("physical_page"), "evidence_type": row.get("evidence_type"),
            "field_path": row.get("field_path"), "quote_hash": row.get("quote_hash"),
            "source_text_sha256": hashlib.sha256(str(text or "").encode("utf-8")).hexdigest(),
            "crop_path": row.get("crop_path")}


def evidence_refs(rows: Any) -> list[dict[str, Any]]:
    """Order-independent compact evidence references (content-bound digest input)."""
    return sorted((_evidence_ref(row) for row in _evidence_rows(rows)), key=_canon)


def evidence_sha256(rows: Any) -> str:
    return hashlib.sha256(_canon(evidence_refs(rows)).encode("utf-8")).hexdigest()


def valid_evidence_rows(rows: Any) -> int:
    """Evidence rows usable as documentary support (not fabricated/empty/off-domain)."""
    count = 0
    for ev in _evidence_rows(rows):
        if is_fabricated_evidence(ev) or not _evidence_quote(ev).strip():
            continue
        if not is_relevant_evidence_type(ev.get("evidence_type")):
            continue
        if field_path_domains(_evidence_field_path(ev)):
            count += 1
    return count


def reaction_content(rec: Any) -> dict[str, Any]:
    """Canonical source-reaction projection used for content binding.

    Covers identity/revision, outcome/yield/scope, structure status, the full
    payload (structure, conditions, tags, staging/test_data) and normalized
    flags.  Any in-place source edit changes this even when revision is unchanged.
    """
    if not isinstance(rec, Mapping):
        rec = {}
    payload = dict(_payload(rec))
    tags = payload.get("tags") if isinstance(payload.get("tags"), Mapping) else {}
    return {
        "reaction_id": rec.get("reaction_id"), "paper_id": rec.get("paper_id"),
        "revision": rec.get("revision"), "review_status": rec.get("review_status"),
        "outcome": _top_or_payload(rec, "outcome"), "yield_value": _top_or_payload(rec, "yield_value"),
        "yield_raw": _top_or_payload(rec, "yield_raw"), "yield_type": _top_or_payload(rec, "yield_type"),
        "yield_scope": _top_or_payload(rec, "yield_scope"), "flags": sorted(_flags(rec)),
        "structure_status": _structure_status(rec), "payload": payload,
        "staging": any(_flag_truthy(src.get("staging")) for src in (rec, payload, tags)),
        "test_data": any(_flag_truthy(src.get("test_data")) for src in (rec, payload, tags)),
    }


def reaction_content_sha256(rec: Any) -> str:
    return hashlib.sha256(_canon(reaction_content(rec)).encode("utf-8")).hexdigest()


def eligibility_view_record(rec: Any, evidence: Any = None, *, latest_review: Any = None,
                            source_row: Any = None, source_role: str = "production") -> dict[str, Any]:
    """Build one `chemex-eligibility-view-v1` line from a reaction record.

    `rec` is the historical v_reactions_v1-shaped mapping (payload/flags may be
    strings or decoded JSON).  `latest_review` is the newest ChemEx `reviews`
    row for this reaction or None.  The function is pure and stdlib-only."""
    if not isinstance(rec, Mapping):
        raise TypeError("eligibility view requires a mapping record")
    raw_rows = evidence if evidence is not None else rec.get("evidence")
    rows = [dict(r) for r in _evidence_rows(raw_rows)]
    refs = evidence_refs(rows)
    valid_rows = valid_evidence_rows(rows)
    details = gate_details(rec, rows)
    missing = missing_criteria(rec)
    missing_reasons = ["MISSING_" + key.upper() for key in missing]
    override_present = "computable" in rec
    override_value = rec.get("computable") if override_present else None
    if missing:
        derived_s = derived_e = None
    else:
        derived_s = details["derived_structure_yield_ready"]
        derived_e = details["derived_evidence_verified_computable"]
    evidence_ok = details["structure_evidence"] and details["conditions_evidence"]
    if override_present:
        effective_s: bool | None = override_value is True
        effective_e: bool | None = bool(effective_s and evidence_ok)
    else:
        effective_s = derived_s
        effective_e = derived_e
    unknown = effective_s is None
    state = "unknown" if unknown else ("eligible" if effective_s else "blocked")
    if unknown:
        reasons = list(missing_reasons)
    elif effective_s:
        reasons = list(missing_reasons)  # an override never hides missing-criteria exposure
    else:
        reasons = list(missing_reasons) + ([] if missing else list(details["failures"]))
        if override_present:
            reasons.append("COMPUTABLE_OVERRIDE_FALSE")
        if not reasons:
            reasons.append("STRUCTURE_YIELD_NOT_READY")
    source_row_sha = hashlib.sha256(_canon(dict(source_row)).encode("utf-8")).hexdigest() if isinstance(source_row, Mapping) else None
    proof, review_issues = review_proof(rec, latest_review)
    non_production = _non_production_reasons(rec, source_role)
    human_confirmed = proof is not None and not non_production
    trusted = human_confirmed and valid_rows > 0
    missing_evidence = ([] if valid_rows else (["MISSING_EVIDENCE"] if not rows else ["NO_VALID_EVIDENCE"]))
    return {
        "contract": ELIGIBILITY_VIEW_CONTRACT, "schema_version": ELIGIBILITY_SCHEMA_VERSION,
        "rule_version": ELIGIBILITY_RULE_VERSION, "reaction_uid": "chemex:" + str(rec.get("reaction_id")),
        "reaction_id": rec.get("reaction_id"), "paper_id": rec.get("paper_id"),
        "revision": rec.get("revision"), "evaluated_revision": rec.get("revision"),
        "review_status": rec.get("review_status"), "eligibility_state": state,
        "computable": effective_s, "structure_yield_ready": effective_s,
        "evidence_verified_computable": effective_e,
        "derived_structure_yield_ready": derived_s, "derived_evidence_verified_computable": derived_e,
        "computable_override": override_value if override_present else None, "override_used": override_present,
        "missing_criteria": missing, "blocking_reasons": reasons, "blocking_flags": details["blocking_flags"],
        "structure_evidence": details["structure_evidence"], "conditions_evidence": details["conditions_evidence"],
        "structure_evidence_rows": details["structure_evidence_rows"],
        "conditions_evidence_rows": details["conditions_evidence_rows"],
        "evidence_rows": details["evidence_rows"], "valid_evidence_rows": valid_rows,
        "reaction_role": details["reaction_role"],
        "reaction_content_sha256": reaction_content_sha256(rec),
        "evidence_sha256": evidence_sha256(rows),
        "source_row_sha256": source_row_sha,
        "human_confirmed": human_confirmed, "review_proof_valid": proof is not None,
        "trusted": trusted, "review": proof if human_confirmed else None,
        "review_reasons": review_issues + non_production,
        "trust_reasons": ([] if trusted else review_issues + non_production + missing_evidence),
        "evidence": rows, "evidence_refs": refs,
    }


def build_eligibility_view_package(records: Any, *, source_role: str = "production", source: Any = None,
                                    generated_at: str | None = None, generator: str = "chemex") -> tuple[bytes, dict[str, Any]]:
    """Serialise view records into the canonical (eligibility.jsonl, manifest.json) pair.

    Both the ChemEx exporter and contract tests call this function so the file
    contract has one implementation.  Duplicate/empty reaction ids are rejected.
    """
    if source_role not in ("production", "rehearsal"):
        raise ValueError("source_role must be 'production' or 'rehearsal'")
    rows = sorted((dict(r) for r in records), key=lambda r: str(r.get("reaction_id", "")))
    ids = [r.get("reaction_id") for r in rows]
    if any(not isinstance(x, str) or not x for x in ids) or len(set(ids)) != len(ids):
        raise ValueError("eligibility view requires unique non-empty reaction_id values")
    canon = lambda obj: json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    lines = [canon(r) for r in rows]
    payload = ("\n".join(lines) + ("\n" if lines else "")).encode("utf-8")
    manifest = {
        "contract": ELIGIBILITY_VIEW_CONTRACT, "schema_version": ELIGIBILITY_SCHEMA_VERSION,
        "rule_version": ELIGIBILITY_RULE_VERSION,
        "generated_at": generated_at or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "generator": generator,
        "source": source if source is not None else {"kind": "unknown", "role": source_role},
        "counts": summarize_eligibility_records(rows),
        "files": [{"path": ELIGIBILITY_VIEW_FILE, "bytes": len(payload), "sha256": hashlib.sha256(payload).hexdigest()}],
        "records": [{"reaction_id": r["reaction_id"], "reaction_uid": r["reaction_uid"], "revision": r["revision"],
                     "record_sha256": hashlib.sha256(line.encode("utf-8")).hexdigest(),
                     "eligibility_state": r["eligibility_state"], "human_confirmed": r["human_confirmed"],
                     "trusted": r["trusted"], "reaction_content_sha256": r["reaction_content_sha256"],
                     "evidence_sha256": r["evidence_sha256"], "source_row_sha256": r.get("source_row_sha256")} for r, line in zip(rows, lines)],
    }
    return payload, manifest


def summarize_eligibility_records(records: Any) -> dict[str, int]:
    """Counts recorded in the manifest and checked by readers."""
    rows = list(records)
    return {"records": len(rows),
            "eligible": sum(r.get("eligibility_state") == "eligible" for r in rows),
            "blocked": sum(r.get("eligibility_state") == "blocked" for r in rows),
            "unknown": sum(r.get("eligibility_state") == "unknown" for r in rows),
            "human_confirmed": sum(r.get("human_confirmed") is True for r in rows),
            "trusted": sum(r.get("trusted") is True for r in rows)}
