"""Typed deterministic tools for the ChemEx V2 agent P0/P1 pilot.

Wraps existing ChemEx functions behind a single `ToolOutcome` result contract.
Nothing here talks to a remote service: MolParser is local/in-process and OPSIN
is a single, bounded local Java invocation with a SQLite result cache.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any, Mapping
import hashlib
import json
import os
import re
import shutil
import sqlite3
import subprocess
import tempfile
import time

from .state import EvidenceRef, canonical_json, to_jsonable, utc_now
from .. import auto_extract, cross_doc, hrms
from .. import vision_molparser as vm


class ToolStatus(str, Enum):
    OK = "OK"
    NOT_FOUND = "NOT_FOUND"
    NOT_APPLICABLE = "NOT_APPLICABLE"
    UNAVAILABLE = "UNAVAILABLE"
    TIMEOUT = "TIMEOUT"
    INVALID = "INVALID"
    CONFLICT = "CONFLICT"
    ERROR = "ERROR"
    LIMIT = "LIMIT"


@dataclass
class ToolOutcome:
    action: str
    status: str = ToolStatus.ERROR.value
    payload: Any = None
    evidence_refs: list[dict[str, Any]] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    error: str | None = None
    elapsed_ms: float = 0.0
    cache_hit: bool = False
    cache_key: str | None = None
    detail: dict[str, Any] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return self.status == ToolStatus.OK.value

    def to_dict(self) -> dict[str, Any]:
        return to_jsonable(self)


class ToolCache:
    """Small SQLite cache under the isolated agent run directory."""

    SCHEMA = """
    CREATE TABLE IF NOT EXISTS tool_cache (
      namespace TEXT NOT NULL,
      cache_key TEXT NOT NULL,
      payload_json TEXT NOT NULL,
      created_at TEXT NOT NULL,
      PRIMARY KEY (namespace, cache_key)
    );
    CREATE TABLE IF NOT EXISTS opsin_cache (
      name_norm TEXT PRIMARY KEY,
      name_raw TEXT,
      status TEXT NOT NULL,
      smiles TEXT,
      canonical_smiles TEXT,
      formula TEXT,
      error TEXT,
      jar_sha256 TEXT,
      created_at TEXT,
      updated_at TEXT
    );
    """

    def __init__(self, path: str | Path):
        self.path = Path(path).resolve()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(self.path), timeout=30)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(self.SCHEMA)
        self.conn.commit()

    def get_json(self, namespace: str, key: str) -> Any | None:
        row = self.conn.execute("SELECT payload_json FROM tool_cache WHERE namespace=? AND cache_key=?",
                                (namespace, key)).fetchone()
        if row is None:
            return None
        try:
            return json.loads(row[0])
        except Exception:
            return None

    def put_json(self, namespace: str, key: str, payload: Any) -> None:
        self.conn.execute(
            "INSERT INTO tool_cache(namespace,cache_key,payload_json,created_at) VALUES(?,?,?,?) "
            "ON CONFLICT(namespace,cache_key) DO UPDATE SET payload_json=excluded.payload_json, created_at=excluded.created_at",
            (namespace, key, json.dumps(to_jsonable(payload), ensure_ascii=False, sort_keys=True), utc_now()))
        self.conn.commit()

    def close(self) -> None:
        try:
            self.conn.close()
        except Exception:
            pass


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha256_file(path: str | Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _image_path(scheme: Mapping[str, Any], doc_dir: str | Path) -> Path:
    raw = str(scheme.get("image_path") or "")
    p = Path(raw)
    return p if p.is_absolute() else (Path(doc_dir) / raw)


class ToolBelt:
    """Instance-scoped deterministic operators with a persistent local cache."""

    def __init__(self, out_dir: str | Path, *, max_opsin_per_paper: int = 30, opsin_timeout_s: float = 5.0):
        self.out_dir = Path(out_dir).resolve()
        self.out_dir.mkdir(parents=True, exist_ok=True)
        self.cache_path = self.out_dir / "agent_cache.sqlite3"
        self.cache = ToolCache(self.cache_path)
        self.opsin_counts: dict[str, int] = {}
        self.opsin_timeout_s = float(opsin_timeout_s)
        self.max_opsin_per_paper = int(max_opsin_per_paper)
        self.metrics: dict[str, Any] = {
            "vision_requests": 0, "vision_inferences": 0, "vision_cache_hits": 0,
            "vision_errors": 0, "vision_seconds": 0.0, "vision_device": None,
            "opsin_requests": 0, "opsin_calls": 0, "opsin_cache_hits": 0, "opsin_timeouts": 0,
            "opsin_unparsed": 0, "opsin_limited": 0, "opsin_seconds": 0.0,
            "navigator_requests": 0, "mock_vlm_calls": 0,
        }
        try:
            st = vm.provider_status()
            self.vision_status = st
            self.metrics["vision_device"] = st.get("device")
            self.metrics["vision_available"] = bool(st.get("available"))
            self.metrics["vision_model_version"] = st.get("model_version")
            self.metrics["vision_weights_digest"] = st.get("weights_digest")
        except Exception as exc:
            self.vision_status = {"available": False, "error": f"{type(exc).__name__}: {exc}"}
            self.metrics["vision_available"] = False

    # ------------------------------------------------------------------
    # vision
    # ------------------------------------------------------------------
    def vision_scheme(self, scheme: Mapping[str, Any], doc_dir: str | Path, pages: Any = None) -> ToolOutcome:
        t0 = time.perf_counter()
        self.metrics["vision_requests"] += 1
        action = "vision_scheme"
        try:
            path = _image_path(scheme, doc_dir)
            if not path.is_file():
                return ToolOutcome(action, ToolStatus.NOT_FOUND.value, error=f"scheme image missing: {path}",
                                   elapsed_ms=(time.perf_counter() - t0) * 1000)
            crop_sha = _sha256_bytes(path.read_bytes())
            st = self.vision_status or {}
            key_material = {"crop_sha": crop_sha, "weights_digest": st.get("weights_digest"),
                            "model_version": st.get("model_version"), "task": "recognize_scheme"}
            key = _sha256_bytes(canonical_json(key_material).encode("utf-8"))
            cached = self.cache.get_json("vision_scheme", key)
            if cached is not None:
                self.metrics["vision_cache_hits"] += 1
                return ToolOutcome(action, ToolStatus.OK.value, payload=cached, cache_hit=True, cache_key=key,
                                   elapsed_ms=(time.perf_counter() - t0) * 1000, detail={"crop_sha": crop_sha})
            if not st.get("available"):
                self.metrics["vision_errors"] += 1
                return ToolOutcome(action, ToolStatus.UNAVAILABLE.value,
                                   error=str(st.get("reason") or "molparser unavailable"), cache_key=key,
                                   elapsed_ms=(time.perf_counter() - t0) * 1000)
            env = vm.recognize_scheme(dict(scheme), page_meta={"doc_dir": str(doc_dir), "pages": pages or []})
            self.metrics["vision_inferences"] += 1
            self.metrics["vision_seconds"] = round(self.metrics["vision_seconds"] + (time.perf_counter() - t0), 3)
            payload = to_jsonable(env)
            payload["_cache_meta"] = {"crop_sha": crop_sha, "weights_digest": st.get("weights_digest"),
                                      "model_version": st.get("model_version")}
            self.cache.put_json("vision_scheme", key, payload)
            return ToolOutcome(action, ToolStatus.OK.value, payload=payload, cache_hit=False, cache_key=key,
                               elapsed_ms=(time.perf_counter() - t0) * 1000,
                               warnings=list(env.get("warnings") or []), detail={"crop_sha": crop_sha})
        except vm.VisionUnavailable as exc:
            self.metrics["vision_errors"] += 1
            return ToolOutcome(action, ToolStatus.UNAVAILABLE.value, error=str(exc),
                               elapsed_ms=(time.perf_counter() - t0) * 1000)
        except FileNotFoundError as exc:
            self.metrics["vision_errors"] += 1
            return ToolOutcome(action, ToolStatus.NOT_FOUND.value, error=str(exc),
                               elapsed_ms=(time.perf_counter() - t0) * 1000)
        except Exception as exc:
            self.metrics["vision_errors"] += 1
            return ToolOutcome(action, ToolStatus.ERROR.value, error=f"{type(exc).__name__}: {exc}",
                               elapsed_ms=(time.perf_counter() - t0) * 1000)

    # ------------------------------------------------------------------
    # OPSIN (delegates to the module-level one-name cache)
    # ------------------------------------------------------------------
    def opsin_single(self, name: str, *, paper_id: str | None = None) -> ToolOutcome:
        self.metrics["opsin_requests"] += 1
        t0 = time.perf_counter()
        res = opsin_single_cached(name, cache_path=self.cache_path, timeout_s=self.opsin_timeout_s,
                                  paper_id=paper_id, max_per_paper=self.max_opsin_per_paper,
                                  counter=self.opsin_counts)
        status = res.get("status")
        if status == "OK":
            st, err = ToolStatus.OK.value, None
            self.metrics["opsin_calls"] += (0 if res.get("cached") else 1)
            self.metrics["opsin_cache_hits"] += int(bool(res.get("cached")))
        elif status == "UNPARSED":
            st, err = ToolStatus.NOT_FOUND.value, res.get("error")
            self.metrics["opsin_calls"] += (0 if res.get("cached") else 1)
            self.metrics["opsin_cache_hits"] += int(bool(res.get("cached")))
            self.metrics["opsin_unparsed"] += 1
        elif status == "TIMEOUT":
            st, err = ToolStatus.TIMEOUT.value, res.get("error")
            self.metrics["opsin_timeouts"] += 1
        elif status == "LIMIT":
            st, err = ToolStatus.LIMIT.value, res.get("error")
            self.metrics["opsin_limited"] += 1
        else:
            st, err = ToolStatus.UNAVAILABLE.value, res.get("error")
        self.metrics["opsin_seconds"] = round(self.metrics["opsin_seconds"] + (time.perf_counter() - t0), 3)
        return ToolOutcome("opsin_single", st, payload=res, cache_hit=bool(res.get("cached")),
                           error=err, elapsed_ms=(time.perf_counter() - t0) * 1000)

    # ------------------------------------------------------------------
    # SI slice + GP
    # ------------------------------------------------------------------
    def si_slice_with_gp(self, label: str, *, si_assets: list[dict[str, Any]],
                         cross_doc_map: Mapping[str, Any] | None = None,
                         general_procedures: list[dict[str, Any]] | None = None) -> ToolOutcome:
        t0 = time.perf_counter()
        return si_slice_with_gp(si_assets, label, cross_doc_map=cross_doc_map,
                                general_procedures=general_procedures, action=self,
                                elapsed_ms=(time.perf_counter() - t0) * 1000)

    # ------------------------------------------------------------------
    # reaction analysis / markush wrappers
    # ------------------------------------------------------------------
    def analyze_reaction(self, reactants: list[str], products: list[str]) -> ToolOutcome:
        t0 = time.perf_counter()
        try:
            from .. import chem as chemmod
            res = chemmod.analyze_reaction_general(reactants, products)
            return ToolOutcome("analyze_reaction", ToolStatus.OK.value if res.get("ok") else ToolStatus.INVALID.value,
                               payload=res, warnings=list(res.get("warnings") or []),
                               elapsed_ms=(time.perf_counter() - t0) * 1000)
        except Exception as exc:
            return ToolOutcome("analyze_reaction", ToolStatus.ERROR.value, error=f"{type(exc).__name__}: {exc}",
                               elapsed_ms=(time.perf_counter() - t0) * 1000)

    def markush_expand(self, obj: Mapping[str, Any], definitions: Mapping[str, str]) -> ToolOutcome:
        t0 = time.perf_counter()
        if not definitions:
            return ToolOutcome("markush_expand", ToolStatus.NOT_APPLICABLE.value, error="no_r_group_definitions")
        try:
            from .. import markush_pipeline as mp
            res = mp.substitute_markush_object(dict(obj), dict(definitions))
            return ToolOutcome("markush_expand", ToolStatus.OK.value, payload=to_jsonable(res),
                               elapsed_ms=(time.perf_counter() - t0) * 1000)
        except Exception as exc:
            return ToolOutcome("markush_expand", ToolStatus.ERROR.value, error=f"{type(exc).__name__}: {exc}",
                               elapsed_ms=(time.perf_counter() - t0) * 1000)

    def close(self) -> None:
        self.cache.close()


# ---------------------------------------------------------------------------
# OPSIN: one name, 5 s timeout, persistent SQLite cache, per-paper attribution
# ---------------------------------------------------------------------------
_OPSIN_JAR_SHA_CACHE: dict[str, str] = {}


def _opsin_runtime() -> tuple[str, Path, str]:
    jar_env = os.environ.get("CHEMEX_OPSIN_JAR")
    jar = Path(jar_env) if jar_env else None
    if jar is None or not jar.is_file():
        from .. import legacy
        jar = legacy.root() / "_data" / "v015" / "opsin" / "opsin-cli.jar"
    jar = jar.resolve()
    java = shutil.which("java")
    if not java:
        raise FileNotFoundError("java executable not found on PATH")
    if not jar.is_file():
        raise FileNotFoundError(f"OPSIN jar not found: {jar}")
    sha = _OPSIN_JAR_SHA_CACHE.get(str(jar))
    if sha is None:
        sha = _sha256_file(jar)
        _OPSIN_JAR_SHA_CACHE[str(jar)] = sha
    return java, jar, sha


def _opsin_cache_conn(cache_path: str | Path) -> sqlite3.Connection:
    p = Path(cache_path).resolve()
    p.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(p), timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("""CREATE TABLE IF NOT EXISTS opsin_cache (
      name_norm TEXT PRIMARY KEY, name_raw TEXT, status TEXT NOT NULL, smiles TEXT,
      canonical_smiles TEXT, formula TEXT, error TEXT, jar_sha256 TEXT,
      created_at TEXT, updated_at TEXT)""")
    conn.commit()
    return conn


def opsin_single_cached(name: str, *, cache_path: str | Path, timeout_s: float = 5.0,
                        paper_id: str | None = None, max_per_paper: int = 30,
                        counter: dict[str, int] | None = None, force_refresh: bool = False) -> dict[str, Any]:
    """Resolve **one** systematic name with OPSIN, timeout bounded and cached.

    The cache is a local SQLite table keyed by normalised name and the OPSIN jar
    digest.  Timeouts/unavailability are not cached as successful parses.  The
    optional `counter` is per ToolBelt instance and enforces a total call cap
    per paper; cached hits do not consume the cap.
    """
    t0 = time.perf_counter()
    raw = str(name or "").strip()
    norm = re.sub(r"\s+", " ", raw).strip()
    key = str(paper_id or "_global")
    if not norm:
        return {"status": "UNPARSED", "name": raw, "name_norm": norm, "smiles": None,
                "canonical_smiles": None, "formula": None, "cached": False,
                "elapsed_ms": 0.0, "error": "empty_name"}
    try:
        java, jar, jar_sha = _opsin_runtime()
    except Exception as exc:
        return {"status": "UNAVAILABLE", "name": raw, "name_norm": norm, "smiles": None,
                "canonical_smiles": None, "formula": None, "cached": False,
                "elapsed_ms": round((time.perf_counter() - t0) * 1000, 2),
                "error": f"{type(exc).__name__}: {exc}"}
    conn = _opsin_cache_conn(cache_path)
    try:
        if not force_refresh:
            row = conn.execute("SELECT * FROM opsin_cache WHERE name_norm=? AND jar_sha256=?",
                               (norm, jar_sha)).fetchone()
            if row is not None and row["status"] in {"OK", "UNPARSED"}:
                return {"status": row["status"], "name": raw, "name_norm": norm, "smiles": row["smiles"],
                        "canonical_smiles": row["canonical_smiles"], "formula": row["formula"],
                        "cached": True, "elapsed_ms": round((time.perf_counter() - t0) * 1000, 2),
                        "error": row["error"], "jar_sha256": jar_sha}
        if counter is not None:
            used = int(counter.get(key, 0))
            if used >= int(max_per_paper):
                return {"status": "LIMIT", "name": raw, "name_norm": norm, "smiles": None,
                        "canonical_smiles": None, "formula": None, "cached": False,
                        "elapsed_ms": round((time.perf_counter() - t0) * 1000, 2),
                        "error": f"per-paper OPSIN cap reached ({max_per_paper})"}
            counter[key] = used + 1
        fd, tmp_name = tempfile.mkstemp(prefix="chemex_opsin_", suffix=".txt")
        os.close(fd)
        try:
            Path(tmp_name).write_text(norm + "\n", encoding="utf-8", newline="\n")
            flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            try:
                completed = subprocess.run([java, "-jar", str(jar), "-o", "smi", tmp_name],
                                           capture_output=True, timeout=float(timeout_s), creationflags=flags)
            except subprocess.TimeoutExpired:
                return {"status": "TIMEOUT", "name": raw, "name_norm": norm, "smiles": None,
                        "canonical_smiles": None, "formula": None, "cached": False,
                        "elapsed_ms": round((time.perf_counter() - t0) * 1000, 2),
                        "error": f"OPSIN single-name timeout after {timeout_s}s"}
            except OSError as exc:
                return {"status": "UNAVAILABLE", "name": raw, "name_norm": norm, "smiles": None,
                        "canonical_smiles": None, "formula": None, "cached": False,
                        "elapsed_ms": round((time.perf_counter() - t0) * 1000, 2),
                        "error": f"OPSIN launch failed: {type(exc).__name__}: {exc}"}
        finally:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
        stdout = (completed.stdout or b"").decode("utf-8", errors="replace")
        stderr = (completed.stderr or b"").decode("utf-8", errors="replace")
        first = next((ln.strip() for ln in stdout.splitlines() if ln.strip()), "")
        out = {"status": "UNPARSED", "name": raw, "name_norm": norm, "smiles": None,
               "canonical_smiles": None, "formula": None, "cached": False,
               "elapsed_ms": round((time.perf_counter() - t0) * 1000, 2), "error": None,
               "jar_sha256": jar_sha}
        if completed.returncode != 0:
            out["status"] = "ERROR"; out["error"] = f"OPSIN exit {completed.returncode}: {stderr.strip()[:300]}"
        elif first:
            try:
                from rdkit import Chem
                from rdkit.Chem import rdMolDescriptors
                m = Chem.MolFromSmiles(first)
                if m is not None:
                    out.update({"status": "OK", "smiles": first,
                                "canonical_smiles": Chem.MolToSmiles(m, isomericSmiles=True, canonical=True),
                                "formula": rdMolDescriptors.CalcMolFormula(m)})
                else:
                    out["error"] = "OPSIN returned SMILES RDKit could not parse"
            except Exception as exc:
                out["error"] = f"{type(exc).__name__}: {exc}"
        else:
            out["error"] = (stderr.strip()[:300] or "OPSIN produced no SMILES")
        if out["status"] in {"OK", "UNPARSED"}:
            conn.execute(
                "INSERT INTO opsin_cache(name_norm,name_raw,status,smiles,canonical_smiles,formula,error,jar_sha256,created_at,updated_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?) ON CONFLICT(name_norm) DO UPDATE SET name_raw=excluded.name_raw,status=excluded.status,"
                "smiles=excluded.smiles,canonical_smiles=excluded.canonical_smiles,formula=excluded.formula,error=excluded.error,"
                "jar_sha256=excluded.jar_sha256,updated_at=excluded.updated_at",
                (norm, raw, out["status"], out["smiles"], out["canonical_smiles"], out["formula"], out["error"],
                 jar_sha, utc_now(), utc_now()))
            conn.commit()
        return out
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# SI slice + general procedure concatenation
# ---------------------------------------------------------------------------
def si_slice_with_gp(si_assets: list[dict[str, Any]], label: str, *,
                     cross_doc_map: Mapping[str, Any] | None = None,
                     general_procedures: list[dict[str, Any]] | None = None,
                     action: ToolBelt | None = None, elapsed_ms: float = 0.0) -> ToolOutcome:
    """Return the label-specific SI block(s) with relevant General Procedure text."""
    t0 = time.perf_counter()
    si_only = [a for a in (si_assets or []) if str(a.get("doc_type") or "").casefold() == "si"]
    if not si_only:
        return ToolOutcome("si_slice_with_gp", ToolStatus.NOT_APPLICABLE.value, payload={"reason": "no_si"})
    cmap = cross_doc_map or cross_doc._cached_cross_doc_map(si_only)
    label_norm = cross_doc._norm_label(label)
    entry = (cmap.get("labels") or {}).get(label_norm)
    blocks = list((entry or {}).get("characterization_blocks") or [])
    if not blocks:
        return ToolOutcome("si_slice_with_gp", ToolStatus.NOT_FOUND.value, payload={"label": label_norm},
                           elapsed_ms=(time.perf_counter() - t0) * 1000)
    # Keep the label's own characterisation block(s); don't pull neighbours.
    pieces: list[str] = []
    block_payload: list[dict[str, Any]] = []
    ev_refs: list[dict[str, Any]] = []
    for b in blocks[:4]:
        text = str(b.get("text") or "").strip()
        if not text:
            continue
        pieces.append(text)
        block_payload.append({"doc_id": b.get("doc_id"), "page": b.get("page"),
                              "bbox_pdf_points": b.get("bbox_pdf_points"), "block_ids": b.get("block_ids") or [],
                              "text": text[:8000]})
        ev_refs.append(EvidenceRef(doc_id=b.get("doc_id"), page=b.get("page"),
                                   bbox_pdf_points=b.get("bbox_pdf_points"), quote=text[:800],
                                   block_id=(b.get("block_ids") or [None])[0],
                                   field_path="si_experiment", source="si_slice").to_dict())
    gps = list(general_procedures or cross_doc.extract_general_procedures(si_only).get("procedures") or [])
    selected_gps = [g for g in gps if label_norm in [str(x).casefold() for x in (g.get("labels") or [])]]
    if not selected_gps:
        selected_gps = [g for g in gps if g.get("kind") == "reaction_general"]
    gp_text = "\n\n".join(str(g.get("text") or "") for g in selected_gps)
    if gp_text:
        pieces.insert(0, gp_text)
    for g in selected_gps:
        ev_refs.append(EvidenceRef(doc_id=g.get("doc_id"), page=g.get("page"), bbox_pdf_points=g.get("bbox_pdf_points"),
                                   quote=str(g.get("text") or "")[:1000], block_id=g.get("heading_block_id"),
                                   field_path="si_general_procedure", source="general_procedure").to_dict())
    full = "\n\n".join(pieces)[:16000]
    gp_cond = auto_extract._conditions(gp_text) if gp_text else {}
    slice_text = "\n\n".join(str(b.get("text") or "") for b in blocks)
    slice_cond = auto_extract._conditions(slice_text) if slice_text else {}
    payload = {"label": label_norm, "blocks": block_payload, "general_procedures": selected_gps,
               "gp_text": gp_text, "excerpt": full, "gp_conditions": gp_cond,
               "slice_conditions": slice_cond, "guard": "auto_extract._conditions",
               "pmid": (si_only[0].get("paper_id") if si_only else None)}
    return ToolOutcome("si_slice_with_gp", ToolStatus.OK.value, payload=payload, evidence_refs=ev_refs,
                       elapsed_ms=max(elapsed_ms, (time.perf_counter() - t0) * 1000))


__all__ = ["ToolStatus", "ToolOutcome", "ToolCache", "ToolBelt", "opsin_single_cached", "si_slice_with_gp"]
