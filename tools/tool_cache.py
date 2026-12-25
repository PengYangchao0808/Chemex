"""Local tool results and bounded OPSIN lookups."""
from __future__ import annotations
import hashlib, json, os, re, shutil, sqlite3, subprocess, tempfile, time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

def utc_now():
    return datetime.now(timezone.utc).isoformat()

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
            (namespace, key, json.dumps(payload, ensure_ascii=False, sort_keys=True), utc_now()))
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


_OPSIN_JAR_SHA_CACHE: dict[str, str] = {}


def opsin_jar() -> Path:
    from chemex import paths
    configured = os.environ.get("CHEMEX_OPSIN_JAR")
    if configured:
        return Path(configured).expanduser().resolve()
    for rel in (".cache/chemex/opsin", "data/assets/opsin"):
        jar = paths.ROOT / rel / "opsin-cli.jar"
        if jar.is_file():
            return jar.resolve()
    from chemex.tools import legacy
    return (legacy.root() / "_data" / "v015" / "opsin" / "opsin-cli.jar").resolve()


def _opsin_runtime() -> tuple[str, Path, str]:
    jar = opsin_jar()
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
