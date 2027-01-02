"""Read paper ledgers directly. Only explicit decisions append to human_reviews."""
import base64
import atexit
import hashlib
import json
import os
import re
import sqlite3
import threading
import uuid
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote

from chemex import paths
from chemex.engine import step_tools as p6c_tools, mcs_batch
from chemex.engine import triage as p6c_triage
from chemex.tools import validate
from chemex.engine.si_index import _binding_status
from chemex.workbench import condition_parser as cparse


from chemex.state.audit import databases, connect, metadata, unlocked, edge, fingerprint, latest, append_verdict

_BUCKET_CACHE: dict[str, tuple[float, dict[str, str]]] = {}


def _audit_buckets(root) -> dict[str, str]:
    """Read optional non-destructive quarantine manifest sibling to ``root``."""
    try:
        manifest = Path(root).resolve().parent / "unified_reactions_audit_archive" / "quarantine_manifest.json"
        if not manifest.is_file():
            return {}
        mt = manifest.stat().st_mtime
        key = str(manifest)
        hit = _BUCKET_CACHE.get(key)
        if hit and hit[0] == mt:
            return hit[1]
        data = json.loads(manifest.read_text(encoding="utf-8"))
        out = {
            str(it["paper_id"]): str(it.get("primary_bucket") or "")
            for it in (data.get("items") or [])
            if isinstance(it, dict) and it.get("paper_id") and it.get("primary_bucket")
        }
        _BUCKET_CACHE[key] = (mt, out)
        return out
    except Exception:
        return {}


def _is_structure_missing(u: dict) -> bool:
    has_prod = bool(u.get("product_smiles") or u.get("product_smiles_list"))
    return (not has_prod) and (u.get("reaction_outcome") not in ("not_formed", "complex_mixture"))


_JUNK_REAGENT_RE = re.compile(r"^[\s()\[\],.;:–—-]+$")
_PROSE_REAGENT_RE = re.compile(
    r"\b(?:specific\s+conditions\s+not\s+given|conditions\s+not\s+(?:given|reported|specified)|"
    r"not\s+reported|not\s+specified|unsuccessful|no\s+reaction|table\s+\d+\s+observation|"
    r"nmr\s+ratio|see\s+text|see\s+si|discussed\s+together|crossed\s+arrow|isolated\s+yield)\b",
    re.I,
)


def _clean_parsed_reagents(items: list) -> list[str]:
    out = []
    for raw_item in items or []:
        s = re.sub(r"\(\s*\)", " ", str(raw_item or ""))
        s = re.sub(r"\s+", " ", s).strip(" ,;.")
        if not s or _JUNK_REAGENT_RE.fullmatch(s):
            continue
        if _PROSE_REAGENT_RE.search(s) or (len(s.split()) >= 12 and not any(ch in s for ch in ("(", "%", "mmol", "mol", "eq", "mg"))):
            continue
        if s not in out:
            out.append(s)
    return out


def _enrich_conditions(u: dict) -> dict:
    """Fill empty structured condition fields from conditions_raw without mutating stored ledgers."""
    conds = dict(u.get("conditions") or {})
    raw = str(conds.get("conditions_raw") or "").strip()
    if not raw:
        return conds
    needs_fill = any(
        conds.get(k) in (None, "", [], {})
        for k in ("solvent", "temperature_c", "time_h", "scale_mmol", "atmosphere", "reagents")
    )
    if not needs_fill:
        return conds
    raw_subs = u.get("substeps")
    usable_subs = raw_subs if (
        isinstance(raw_subs, list)
        and any(
            isinstance(st, dict) and (st.get("conditions_raw") or isinstance(st.get("conditions"), dict))
            for st in raw_subs
        )
    ) else None
    parsed = cparse.parse_reaction_steps(
        raw,
        reaction_type=(u.get("derivation") or {}).get("reaction_type"),
        notes=u.get("notes"),
        explicit_substeps=usable_subs,
    ).get("conditions") or {}
    for k in ("solvent", "temperature_c", "time_h", "scale_mmol", "atmosphere", "reagents"):
        if conds.get(k) in (None, "", [], {}):
            val = _clean_parsed_reagents(parsed.get(k)) if k == "reagents" else parsed.get(k)
            if val not in (None, "", [], {}):
                conds[k] = val
    return conds

def records(root, rid=None):
    for db in databases(root):
        paper = db.parent.name
        if rid and not rid.startswith(paper + ":"):
            continue
        with closing(connect(db)) as conn:
            meta = metadata(conn, paper)
            reviews = latest(conn)
            for row in conn.execute("SELECT data_json FROM units WHERE paper_id=?", (paper,)):
                u = json.loads(row[0])
                key = paper + ":" + edge(u)
                if rid and key != rid:
                    continue
                rv = reviews.get(edge(u), {})
                if rv and rv["unit_hash"] != fingerprint(u):
                    rv = {"revision":rv["revision"]}
                yield key, db, meta, u, rv


def get(root, rid):
    if not rid or not (rec := next(records(root, rid), None)):
        raise ValueError("Unknown graph edge")
    return rec


def _unit_sort_page(u: dict) -> int | None:
    pg = u.get("page")
    if isinstance(pg, int) and pg > 0:
        return pg
    main_pages = []
    for ev in (u.get("evidence") or []):
        if isinstance(ev, dict) and "si" not in str(ev.get("doc_id") or "").lower():
            ep = ev.get("page")
            if isinstance(ep, int) and ep > 0:
                main_pages.append(ep)
    return min(main_pages) if main_pages else None


_NAT_TOK_RE = re.compile(r"(\d+)")
_TABLE_KEY_RE = re.compile(r"^(?:T|table[-_\s]*)0*([1-9]\d*)\b", re.I)


def _natural_sort_key(text) -> tuple:
    return tuple((0, int(p)) if p.isdigit() else (1, p.lower()) for p in _NAT_TOK_RE.split(str(text or "")) if p)


def _table_group_key(u: dict) -> tuple[str, str]:
    """Return (group_key, display_title) for a Table/screening entry, or ('', '')."""
    for raw in (u.get("graph_id"), u.get("scheme_id"), u.get("label")):
        s = str(raw or "").strip()
        m = _TABLE_KEY_RE.match(s)
        if m:
            num = m.group(1)
            return f"T{num}", f"Table {num}"
    return "", ""


def _rp_sig(unit: dict) -> tuple[tuple[str, ...], tuple[str, ...]]:
    rs = tuple(sorted(str(x).strip() for x in (unit.get("reactant_smiles") or []) if x))
    ps_raw = unit.get("product_smiles_list") or ([unit["product_smiles"]] if unit.get("product_smiles") else [])
    ps = tuple(sorted(str(x).strip() for x in ps_raw if x))
    return rs, ps


def _rp_key(unit: dict) -> str:
    rs, ps = _rp_sig(unit)
    if not (rs or ps):
        return ""
    raw = ".".join(rs) + ">>" + ".".join(ps)
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:12]


QUEUE_CACHE_ENV = "CHEMEX_REVIEW_QUEUE_CACHE"
QUEUE_CACHE_RULES_VERSION = "p6c-review-queue-20270101-r4"
QUEUE_CACHE_MAX_ROOTS = 8
_QUEUE_CACHE_LOCK = threading.RLock()
_QUEUE_READERS: dict[tuple[str, str], "_QueueReader"] = {}
_QUEUE_ENTRIES: dict[tuple[str, str], "_QueueEntry"] = {}
_QUEUE_ROOT_ORDER: dict[str, None] = {}
_QUEUE_GENERATION = 0


class _QueueCacheRetry(Exception):
    """A ledger changed while a projection was being assembled; retry or read directly."""


class _QueueReader:
    __slots__ = ("root_key", "db_key", "db", "identity", "conn", "generation")

    def __init__(self, root_key, db_key, db, identity, conn, generation):
        self.root_key = root_key
        self.db_key = db_key
        self.db = db
        self.identity = identity
        self.conn = conn
        self.generation = generation


class _QueueEntry:
    __slots__ = ("root_key", "db_key", "paper", "identity", "generation", "rules",
                 "data_version", "rows", "stats")

    def __init__(self, root_key, db_key, paper, identity, generation, rules, data_version, rows, stats):
        self.root_key = root_key
        self.db_key = db_key
        self.paper = paper
        self.identity = identity
        self.generation = generation
        self.rules = rules
        self.data_version = data_version
        self.rows = rows
        self.stats = stats

    def usable(self, root_key, db_key, paper, identity, generation, rules, data_version):
        return (self.root_key == root_key and self.db_key == db_key and self.paper == paper
                and self.identity == identity and self.generation == generation
                and self.rules == rules and self.data_version == data_version)


def _path_key(path):
    return os.path.normcase(str(Path(path).resolve()))


def _db_key(db):
    # databases() already returns resolved absolute paths; avoid a costly
    # Windows realpath lookup on every cache lookup.
    return os.path.normcase(str(db))


def _queue_cache_enabled():
    raw = os.environ.get(QUEUE_CACHE_ENV, "1").strip().lower()
    return raw not in {"0", "false", "no", "off", "disable", "disabled"}


def _callable_token(fn):
    code = getattr(fn, "__code__", None)
    return (id(fn), getattr(code, "co_filename", None), getattr(code, "co_firstlineno", None))


def _queue_rules_version():
    """Rules identity: explicit version plus the live rule entry points.

    Changing classify_unit(), unlocked() or the status/order mapping requires a
    new QUEUE_CACHE_RULES_VERSION.  The entry-point tokens also make in-process
    monkeypatches/replacements fail safe instead of serving a mixed projection.
    """
    return (QUEUE_CACHE_RULES_VERSION,
            _callable_token(getattr(p6c_triage, "classify_unit", None)),
            _callable_token(unlocked))


def _ledger_identity(db):
    """Cheap identity for a ledger path: inode, metadata and SQLite header digest.

    PRAGMA data_version remains the primary commit signal; size/mtime are only
    auxiliary.  The header digest catches a same-size/same-mtime in-place
    replacement that an already-open SQLite pager would not notice on Windows.
    """
    stat = db.stat()
    try:
        with db.open("rb") as stream:
            header = hashlib.sha256(stream.read(100)).hexdigest()
    except OSError:
        header = None
    return (getattr(stat, "st_dev", 0), getattr(stat, "st_ino", 0), stat.st_size,
            stat.st_mtime_ns, getattr(stat, "st_ctime_ns", 0), header)


def _read_version(conn):
    return int(conn.execute("PRAGMA data_version").fetchone()[0])


def _read_snapshot(conn, paper):
    """Read meta, latest reviews and raw units from one consistent read transaction."""
    conn.execute("BEGIN")
    try:
        meta = metadata(conn, paper)
        reviews = latest(conn)
        raw_units = [row[0] for row in conn.execute(
            "SELECT data_json FROM units WHERE paper_id=?", (paper,))]
    finally:
        try:
            conn.execute("ROLLBACK")
        except sqlite3.Error:
            pass
    return meta, reviews, [json.loads(raw) for raw in raw_units]


def _build_queue_entry(root_key, db_key, db, identity, generation, rules, data_version,
                       meta, reviews, units, audit_bucket=""):
    pid = db.parent.name
    rows = []
    stats = None
    m4_frozen = None
    for u in units:
        rv = reviews.get(edge(u), {})
        if rv and rv["unit_hash"] != fingerprint(u):
            rv = {"revision": rv["revision"]}
        info = p6c_triage.classify_unit(u, meta)
        color, provenance = info["light"], u["provenance_tier"]
        verdict = rv.get("verdict")
        cs = ("rejected" if verdict == "REJECTED" else "verified" if verdict else
              "candidate" if color == "GREEN" else "needs_review")
        if stats is None:
            stats = dict(paper_id=pid, short=pid[:5], count=0, candidate=0,
                         needs_review=0, verified=0, rejected=0, hrms_conflict=0,
                         structure_missing=0, table_keys=set(), audit_bucket=audit_bucket)
        is_missing = _is_structure_missing(u)
        tkey, ttitle = _table_group_key(u)
        if tkey:
            stats["table_keys"].add(tkey)
        stats["count"] += 1
        stats[cs] += 1
        stats["hrms_conflict"] += int(info["hrms_mismatch"])
        stats["structure_missing"] += int(is_missing)
        if m4_frozen is None:
            m4_frozen = not unlocked(meta)
        rows.append(dict(
            reaction_id=pid + ":" + edge(u), paper_id=pid, paper_short=pid[:5],
            revision=rv.get("revision", 0), entry_label=u["label"],
            reaction_title=u.get("product_label"), yield_raw=u.get("yield_raw"),
            review_status=verdict or "needs_review", candidate_status=cs, light=color,
            provenance_tier=provenance, hrms_status=info["hrms_status"],
            hrms_conflict=info["hrms_mismatch"], flags=tuple(info["reasons"]),
            state_label=color, state_kind=cs, structure_missing=is_missing,
            outcome=u.get("reaction_outcome"), audit_bucket=audit_bucket, page=_unit_sort_page(u),
            table_key=tkey, table_title=ttitle, rp_key=_rp_key(u),
            m4_frozen=m4_frozen, evidence_count=len(u.get("evidence") or [])))
    if stats is not None:
        stats["table_group_count"] = len(stats.pop("table_keys"))
    return _QueueEntry(root_key, db_key, pid, identity, generation, rules, data_version,
                        tuple(rows), stats)


def _materialize_row(row):
    out = dict(row)
    out["flags"] = list(row["flags"])
    return out


def _close_reader_locked(reader):
    try:
        reader.conn.close()
    except sqlite3.Error:
        pass


def _close_root_locked(root_key):
    for key in [k for k in _QUEUE_READERS if k[0] == root_key]:
        _close_reader_locked(_QUEUE_READERS.pop(key))
    for key in [k for k in _QUEUE_ENTRIES if k[0] == root_key]:
        _QUEUE_ENTRIES.pop(key, None)
    _QUEUE_ROOT_ORDER.pop(root_key, None)


def _clear_all_locked():
    for key in list(_QUEUE_READERS):
        _close_reader_locked(_QUEUE_READERS.pop(key))
    _QUEUE_ENTRIES.clear()
    _QUEUE_ROOT_ORDER.clear()


def invalidate_paper_cache(root, db):
    """Drop cached projection/reader for a single paper ledger so sibling papers stay warm."""
    with _QUEUE_CACHE_LOCK:
        key = (_db_key(Path(root).resolve()), _db_key(db))
        reader = _QUEUE_READERS.pop(key, None)
        if reader is not None:
            _close_reader_locked(reader)
        _QUEUE_ENTRIES.pop(key, None)


def clear_queue_cache(root=None):
    """Close cached readers and drop queue projections (all roots by default)."""
    with _QUEUE_CACHE_LOCK:
        if root is None:
            _clear_all_locked()
        else:
            _close_root_locked(_path_key(root))


def queue_cache_info(root=None):
    """Small read-only counter snapshot used by tests and operators."""
    with _QUEUE_CACHE_LOCK:
        if root is None:
            reader_keys, entry_keys = list(_QUEUE_READERS), list(_QUEUE_ENTRIES)
        else:
            root_key = _path_key(root)
            reader_keys = [k for k in _QUEUE_READERS if k[0] == root_key]
            entry_keys = [k for k in _QUEUE_ENTRIES if k[0] == root_key]
        return {"enabled": _queue_cache_enabled(), "rules_version": QUEUE_CACHE_RULES_VERSION,
                "roots": len({k[0] for k in reader_keys}), "readers": len(reader_keys),
                "papers": len(entry_keys)}


def _touch_root_locked(root_key):
    _QUEUE_ROOT_ORDER.pop(root_key, None)
    _QUEUE_ROOT_ORDER[root_key] = None
    while len(_QUEUE_ROOT_ORDER) > QUEUE_CACHE_MAX_ROOTS:
        _close_root_locked(next(iter(_QUEUE_ROOT_ORDER)))


def _prune_root_locked(root_key, current_db_keys, rules):
    for key in [k for k in _QUEUE_READERS if k[0] == root_key and k[1] not in current_db_keys]:
        _close_reader_locked(_QUEUE_READERS.pop(key))
    for key, entry in list(_QUEUE_ENTRIES.items()):
        if key[0] == root_key and (key[1] not in current_db_keys or entry.rules != rules):
            _QUEUE_ENTRIES.pop(key, None)


def _entry_locked(root_path, root_key, db, rules, audit_bucket=""):
    global _QUEUE_GENERATION
    db_key = _db_key(db)
    key = (root_key, db_key)
    identity = _ledger_identity(db)
    reader = _QUEUE_READERS.get(key)
    if reader is not None and reader.identity != identity:
        _close_reader_locked(_QUEUE_READERS.pop(key))
        _QUEUE_ENTRIES.pop(key, None)
        reader = None
    if reader is None:
        conn = connect(db, check_same_thread=False)
        try:
            conn.isolation_level = None
            conn.execute("PRAGMA query_only=ON")
        except Exception:
            conn.close()
            raise
        _QUEUE_GENERATION += 1
        reader = _QueueReader(root_key, db_key, db, identity, conn, _QUEUE_GENERATION)
        _QUEUE_READERS[key] = reader
    conn = reader.conn
    version = _read_version(conn)
    entry = _QUEUE_ENTRIES.get(key)
    if entry is not None and entry.usable(root_key, db_key, db.parent.name, identity,
                                           reader.generation, rules, version):
        return entry
    for _attempt in range(2):
        meta, reviews, units = _read_snapshot(conn, db.parent.name)
        after = _read_version(conn)
        if after != version:
            version = after
            continue
        entry = _build_queue_entry(root_key, db_key, db, identity, reader.generation, rules,
                                    after, meta, reviews, units, audit_bucket=audit_bucket)
        _QUEUE_ENTRIES[key] = entry
        return entry
    raise _QueueCacheRetry("ledger kept changing during snapshot")


def _bucket_matches(actual: str, requested: str) -> bool:
    if not requested:
        return True
    if requested == "KEEP":
        return not actual
    return actual == requested


def _queue_cached(root, paper, light, tier, status, bucket=""):
    root_path = Path(root).resolve()
    root_key = _db_key(root_path)
    dbs = databases(root_path)
    buckets = _audit_buckets(root_path)
    rules = _queue_rules_version()
    _touch_root_locked(root_key)
    _prune_root_locked(root_key, {_db_key(db) for db in dbs}, rules)
    entries = []
    for attempt in range(2):
        entries = []
        try:
            for db in dbs:
                entries.append(_entry_locked(root_path, root_key, db, rules,
                                             audit_bucket=buckets.get(db.parent.name, "")))
            for db, entry in zip(dbs, entries):
                reader = _QUEUE_READERS.get((root_key, _db_key(db)))
                if (reader is None or reader.generation != entry.generation
                        or _read_version(reader.conn) != entry.data_version):
                    raise _QueueCacheRetry("ledger changed while assembling queue")
        except _QueueCacheRetry:
            if attempt == 1:
                raise
            continue
        break
    rows, papers = [], []
    for entry in entries:
        if entry.stats is None:
            continue
        pstat = dict(entry.stats)
        ab = buckets.get(pstat["paper_id"], pstat.get("audit_bucket", ""))
        pstat["audit_bucket"] = ab
        papers.append(pstat)
        for row in entry.rows:
            if ((paper and row["paper_id"] != paper) or (light and row["light"] != light)
                    or (tier and row["provenance_tier"] != tier)
                    or not _bucket_matches(ab, bucket)
                    or status not in ("all", "", row["candidate_status"])):
                continue
            mat = _materialize_row(row)
            mat["audit_bucket"] = ab
            rows.append(mat)
    rows.sort(key=lambda r: ("YELLOW", "RED", "GREEN").index(r["light"]))
    return dict(count=len(rows), total=len(rows), reactions=rows, papers=papers)


def _queue_direct(root, paper="", light="", tier="", status="all", bucket=""):
    buckets = _audit_buckets(root)
    rows, papers = [], {}
    for rid, db, meta, u, rv in records(root):
        pid = db.parent.name
        ab = buckets.get(pid, "")
        info = p6c_triage.classify_unit(u, meta)
        color, provenance = info["light"], u["provenance_tier"]
        verdict = rv.get("verdict")
        cs = ("rejected" if verdict == "REJECTED" else "verified" if verdict else
              "candidate" if color == "GREEN" else "needs_review")
        stats = papers.setdefault(pid, dict(paper_id=pid, short=pid[:5], count=0, candidate=0,
                                            needs_review=0, verified=0, rejected=0, hrms_conflict=0,
                                            structure_missing=0, table_group_count=0,
                                            audit_bucket=ab))
        is_missing = _is_structure_missing(u)
        tkey, ttitle = _table_group_key(u)
        stats["count"] += 1
        stats[cs] += 1
        stats["hrms_conflict"] += int(info["hrms_mismatch"])
        stats["structure_missing"] += int(is_missing)
        if tkey:
            stats.setdefault("_tkeys", set()).add(tkey)
        if ((paper and pid != paper) or (light and color != light) or (tier and provenance != tier)
                or not _bucket_matches(ab, bucket) or status not in ("all", "", cs)):
            continue
        rows.append(dict(reaction_id=rid, paper_id=pid, paper_short=pid[:5], revision=rv.get("revision",0),
                         entry_label=u["label"], reaction_title=u.get("product_label"), yield_raw=u.get("yield_raw"),
                         review_status=verdict or "needs_review", candidate_status=cs, light=color,
                         provenance_tier=provenance, hrms_status=info["hrms_status"], hrms_conflict=info["hrms_mismatch"],
                         flags=info["reasons"], state_label=color, state_kind=cs, structure_missing=is_missing,
                         outcome=u.get("reaction_outcome"), audit_bucket=ab, page=_unit_sort_page(u),
                         table_key=tkey, table_title=ttitle, rp_key=_rp_key(u),
                         m4_frozen=not unlocked(meta), evidence_count=len(u.get("evidence") or [])))
    for pstat in papers.values():
        tkeys = pstat.pop("_tkeys", None)
        if tkeys is not None:
            pstat["table_group_count"] = len(tkeys)
    rows.sort(key=lambda r: ("YELLOW","RED","GREEN").index(r["light"]))
    return dict(count=len(rows), total=len(rows), reactions=rows, papers=list(papers.values()))


def queue_snapshot(root, *, paper: str = "", include_rows: bool = False):
    """Return (paper_stats, rows) reusing the per-paper cache without building unnecessary rows."""
    if not _queue_cache_enabled():
        q = _queue_direct(root, paper=paper)
        return q["papers"], (q["reactions"] if include_rows else [])
    with _QUEUE_CACHE_LOCK:
        try:
            root_path = Path(root).resolve()
            root_key = _db_key(root_path)
            dbs = databases(root_path)
            buckets = _audit_buckets(root_path)
            rules = _queue_rules_version()
            _touch_root_locked(root_key)
            _prune_root_locked(root_key, {_db_key(db) for db in dbs}, rules)
            papers, rows = [], []
            for db in dbs:
                pid = db.parent.name
                entry = _entry_locked(root_path, root_key, db, rules,
                                      audit_bucket=buckets.get(pid, ""))
                if entry.stats is None:
                    continue
                ab = buckets.get(pid, entry.stats.get("audit_bucket", ""))
                pstat = dict(entry.stats)
                pstat["audit_bucket"] = ab
                papers.append(pstat)
                if include_rows and (not paper or pid == paper):
                    for r in entry.rows:
                        mat = _materialize_row(r)
                        mat["audit_bucket"] = ab
                        rows.append(mat)
            return papers, rows
        except Exception:
            _clear_all_locked()
            q = _queue_direct(root, paper=paper)
            return q["papers"], (q["reactions"] if include_rows else [])


def queue(root, paper="", light="", tier="", status="all", bucket=""):
    """Return the review queue projection, cached per paper when safe.

    Set CHEMEX_REVIEW_QUEUE_CACHE=0 to force the original direct read path.
    The direct path also releases cached readers/entries, so it is safe as a
    rollback switch (and frees Windows ledger handles).
    Writes (verdict/promote/detail) never read this cache; verdict explicitly
    clears its root and append_verdict uses a separate writable connection.
    """
    if not _queue_cache_enabled():
        with _QUEUE_CACHE_LOCK:
            _clear_all_locked()
        return _queue_direct(root, paper, light, tier, status, bucket)
    with _QUEUE_CACHE_LOCK:
        try:
            return _queue_cached(root, paper, light, tier, status, bucket)
        except Exception:
            _clear_all_locked()
            return _queue_direct(root, paper, light, tier, status, bucket)


atexit.register(clear_queue_cache)


def payload(u):
    rs = u.get("reactant_smiles") or []
    ps = u.get("product_smiles_list") or ([u["product_smiles"]] if u.get("product_smiles") else [])
    draft = u.get("record") if u.get("stop_reason") == "recursive_draft" else None
    extra = dict(selectivity_raw=draft.get("selectivity"), yield_scope=draft.get("yield_scope"),
                 inference=draft.get("inference"), participants=u["participants"],
                 draft_issues=u["gap_codes"]) if draft else {}
    return dict(entry_label=u["label"], reaction_title=u.get("product_label"), **extra,
                conditions=_enrich_conditions(u), notes=u.get("notes") or "",
                yield_value=u.get("yield_percent"), yield_raw=u.get("yield_raw"),
                outcome={"formed":"product","not_formed":"no_reaction","trace":"trace","complex_mixture":"decomposition"}.get(u.get("reaction_outcome"),"not_reported"),
                structure=dict(reactants=rs, products=ps, reaction_smiles=".".join(rs)+">>"+".".join(ps),
                               structure_status="unresolved" if u.get("stop_reason") == "recursive_draft" else ("valid" if ps else "unresolved")))


def image_paths(root, db, u):
    folder = db.parent
    sid = u.get("scheme_id") or ""
    orig = u.get("crop_path")
    if not orig and re.fullmatch(r"(scheme|table)-[0-9]+",sid):
        crop = folder / (sid.split("-")[0]+"_crops") / (sid+".png")
        if crop.is_file():
            orig = crop
    compare, renderer = u.get("compare_image"), "Ketcher"
    files = {}
    for key, raw in (("original",orig or u.get("page_image")),("compare",compare)):
        if raw:
            candidate = Path(str(raw).replace("\\","/"))
            path = (paths.local_input(raw) if re.match(r"^(?:[A-Za-z]:/|/mnt/[A-Za-z]/)", candidate.as_posix())
                    else folder / candidate).resolve()
            if path.is_relative_to(Path(root).resolve()) and path.suffix.lower()==".png" and path.is_file():
                files[key] = path
    return files, renderer


def svg_url(st):
    render_st = dict(st or {})
    rs = [s for s in (render_st.get("reactants") or []) if s]
    ps = [s for s in (render_st.get("products") or []) if s]
    if render_st.get("structure_status") not in {"valid", "needs_review", "partial"}:
        if rs and ps:
            render_st["structure_status"] = "valid"
        elif rs or ps:
            render_st["structure_status"] = "partial"
    svg = validate.render_structure_svg(render_st)
    return "data:image/svg+xml;base64,"+base64.b64encode(svg.encode()).decode() if svg else None


def _build_table_group(db: Path, meta: dict, current_u: dict, current_rid: str) -> dict | None:
    """Group sibling reactions from the same Table (or identical R>>P pair) for compact comparison."""
    paper = db.parent.name
    with closing(connect(db)) as conn:
        reviews = latest(conn)
        all_units = [json.loads(r[0]) for r in conn.execute("SELECT data_json FROM units WHERE paper_id=?", (paper,))]
    cur_tkey, cur_title = _table_group_key(current_u)

    if cur_tkey:
        siblings = [x for x in all_units if _table_group_key(x)[0] == cur_tkey]
        gkey, gtitle = cur_tkey, cur_title
    else:
        sig = _rp_sig(current_u)
        if not (sig[0] or sig[1]):
            return None
        siblings = [x for x in all_units if _rp_sig(x) == sig]
        gkey, gtitle = "RP", "同反应条件对比"

    if len(siblings) < 2:
        return None

    distinct_sigs = {_rp_sig(x) for x in siblings}
    kind = "screening" if len(distinct_sigs) <= max(1, len(siblings) // 2) else "table"
    siblings.sort(key=lambda x: (_unit_sort_page(x) or 999999, _natural_sort_key(x.get("label")), str(x.get("unit_uid") or "")))

    rows = []
    confirmed_count = 0
    pending_items = []
    for x in siblings:
        x_edge = edge(x)
        x_rid = f"{paper}:{x_edge}"
        x_rv = reviews.get(x_edge, {})
        if x_rv and x_rv.get("unit_hash") != fingerprint(x):
            x_rv = {"revision": x_rv.get("revision", 0)}
        verdict = x_rv.get("verdict")
        info = p6c_triage.classify_unit(x, meta)
        cs = ("rejected" if verdict == "REJECTED" else "verified" if verdict else
              "candidate" if info["light"] == "GREEN" else "needs_review")
        if cs == "verified":
            confirmed_count += 1
        elif cs != "rejected" and not info["hrms_mismatch"]:
            pending_items.append({"reaction_id": x_rid, "revision": int(x_rv.get("revision") or 0)})
        cond = _enrich_conditions(x)
        reags = [str(r).strip() for r in (cond.get("reagents") or []) if str(r).strip()]
        r_short = ", ".join(reags[:2]) + (f" +{len(reags) - 2}" if len(reags) > 2 else "")
        rows.append({
            "reaction_id": x_rid,
            "entry_label": str(x.get("label") or x.get("unit_uid") or ""),
            "yield_raw": str(x.get("yield_raw") or ""),
            "solvent": str(cond.get("solvent") or ""),
            "temperature_c": cond.get("temperature_c"),
            "time_h": cond.get("time_h"),
            "reagents_short": r_short,
            "conditions_raw": str(cond.get("conditions_raw") or ""),
            "review_status": verdict or "needs_review",
            "candidate_status": cs,
            "hrms_mismatch": bool(info["hrms_mismatch"]),
            "is_current": x_rid == current_rid,
        })
    return {
        "key": gkey,
        "title": gtitle,
        "kind": kind,
        "count": len(rows),
        "confirmed_count": confirmed_count,
        "pending_items": pending_items,
        "rows": rows,
    }


def detail(root, rid):
    _, db, meta, u, rv = get(root,rid)
    info = p6c_triage.classify_unit(u,meta)
    data = json.loads(rv["payload"]) if rv.get("payload") else payload(u)
    st = data["structure"]
    diagnostics = json.loads(rv["diagnostics"]) if rv.get("diagnostics") else {}
    verify = diagnostics.get("step_verify") or u.get("step_verify") or {}
    images, renderer = image_paths(root, db, u)
    def url(k):
        return "/api/review/asset?rxn="+quote(rid,safe="")+"&kind="+k if k in images else None
    graph = {k:u.get(k) for k in ("reactant_node_ids","product_node_ids","step_index","arrow_id","graph_id")}
    ev = [dict(x,evidence_id=i+1,physical_page=x.get("page"),source_text=x.get("quote")) for i,x in enumerate(u.get("evidence") or [])]
    docs = [dict(doc_id=d["doc_id"],doc_type=d["doc_type"],filename=paths.local_input(d["pdf_path"]).name,
                 source_url="/documents/"+quote(d["doc_id"],safe="")) for d in meta["documents"]]
    checks = [dict(key=k,label=k,ok=v.get("passed"),value=v.get("status"),detail=json.dumps(v,ensure_ascii=False))
              for k,v in (verify.get("layers") or {}).items() if isinstance(v,dict)]
    history = []
    if rv:
        with closing(connect(db)) as conn:
            for row in conn.execute("SELECT revision,verdict,reviewer,reviewed_at,changes FROM human_reviews "
                                    "WHERE graph_edge_id=? ORDER BY revision", (edge(u),)):
                history.append(dict(revision=row["revision"], base_revision=row["revision"]-1,
                                    decision=row["verdict"], reviewer=row["reviewer"], source="8765",
                                    reviewed_at=row["reviewed_at"], changes=json.loads(row["changes"])))
    rvdata = dict(audit_log=history, round_id=u.get("round_id"), repair_count=u.get("repair_count"),
                  review_packet=u.get("review_packet"), light=info["light"], provenance_tier=u["provenance_tier"], graph=graph, step_verify=verify,
                  stereo_audit=diagnostics.get("stereo_audit") or u.get("stereo_audit"),
                  hrms_status=diagnostics.get("hrms_status",info["hrms_status"]), hrms=u.get("hrms_result") or {},
                  hrms_target=u.get("hrms_target"), reporting=u.get("hrms_reporting_evidence"),
                  original_crop_url=url("original"),compare_url=url("compare"),compare_missing="compare" not in images,
                  structure_source=renderer if "compare" in images else "SMILES", edit_checks=checks,
                  full_scheme=dict(**st,conditions_text=(data.get("conditions") or {}).get("conditions_raw"),complete=bool(st.get("reactants") and st.get("products"))),
                  verdict=rv.get("verdict"), m4_frozen=not unlocked(meta))
    return dict(reaction_id=rid,paper_id=db.parent.name,revision=rv.get("revision",0),review_p6c=rvdata,
                payload=data,documents=docs,evidence=ev,flags=info["reasons"],structure_image=svg_url(st),
                review_status=rv.get("verdict") or "needs_review",
                table_group=_build_table_group(db, meta, u, rid))


def recheck(u, smiles):
    parts = str(smiles or "").split(">")
    lhs, rhs = (parts[0],parts[2]) if len(parts)==3 else (".".join(u.get("reactant_smiles") or []),parts[0])
    item = dict(prev_smiles=lhs, next_smiles=rhs, reagents=(u.get("conditions") or {}).get("reagents"),
                reaction_type=(u.get("derivation") or {}).get("reaction_type"))
    patterns, _ = mcs_batch.resolve([p6c_tools.step_request(item)])
    sv = p6c_tools.step_verify(item, patterns=patterns, infer_rule=u.get("stop_reason") != "recursive_draft")
    valid = sv["layers"]["valence"]["passed"]
    hrms = (_binding_status({"product_smiles":rhs},u["hrms_target"]) if u.get("hrms_target")
            else u.get("si_hrms_status","HRMS_UNBOUND"))
    return dict(ok=valid, step_verify=sv, stereo_audit=p6c_tools.stereo_audit(rhs) if valid else {},
                hrms_status=hrms, error=None if valid else "Invalid SMILES")


def verdict(root, body, reviewer, *, staging=False):
    rid, db, meta, u, rv = get(root,body.get("reaction_id"))
    if not staging and not unlocked(meta):
        raise PermissionError("M4 frozen")
    if staging and (db.is_relative_to(paths.state_root()) or db.is_relative_to(paths.ROOT/"data/reactions")):
        raise ValueError("Staging requires a separate ledger copy")
    action = body.get("verdict") or {"confirm":"CONFIRMED","reject":"REJECTED"}.get(body.get("decision"))
    changes = dict(body.get("changes") or {})
    if body.get("smiles"):
        changes["reaction_smiles"] = body["smiles"]
    if action == "CONFIRMED" and changes:
        action = "EDITED_CONFIRMED"
    if action not in {"CONFIRMED","EDITED_CONFIRMED","REJECTED"}:
        raise ValueError("Choose Confirm, Edit & Confirm or Reject")
    data = json.loads(rv["payload"]) if rv.get("payload") else payload(u)
    diagnostics = json.loads(rv["diagnostics"]) if rv.get("diagnostics") else {}
    if changes and action!="REJECTED":
        from chemex.workbench.review import _apply_changes
        data, _, _ = _apply_changes(data,changes)
        diagnostics = recheck(u,data["structure"]["reaction_smiles"])
        if not diagnostics["ok"]:
            raise ValueError("Invalid reaction SMILES")
    if action!="REJECTED" and diagnostics.get("hrms_status",u.get("si_hrms_status"))=="HRMS_MISMATCH":
        raise ValueError("HRMS mismatch")
    try:
        return append_verdict(db, u, rv, body, action, reviewer, data, diagnostics, changes, staging)
    finally:
        # The write path is never cached; drop only the modified paper so the
        # remaining ledgers stay warm in memory (append_verdict commits separately).
        invalidate_paper_cache(root, db)
