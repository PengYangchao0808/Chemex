"""Host-facing endpoint jobs. Never mutates a paper, source snapshot, or human review."""
from __future__ import annotations

from pathlib import Path
import json
import re

from chemex import paths
from chemex.engine import step_tools as st
from chemex.engine.unified.identity import mass_check
from chemex.engine.unified.verify import endpoint_jobs, run_jobs
from chemex.tools.tool_cli import _batch_summary, _error_result, _ok_result
from chemex.tools.util import read_json, sha256_json, sha256_file, write_json_atomic


def _handle(key):
    if not isinstance(key, str) or not re.fullmatch(r"[0-9a-f]{64}", key):
        raise ValueError("expected a SHA-256 handle")
    return key


def _cache(root):
    root = Path(root).resolve()
    dest = root / "verification-jobs"
    protected = [paths.ROOT / p for p in (
        "data/reactions", "dsh-plugin-chemdata", ".cache/chemex/v23_review",
        ".cache/chemex/unified-104/snapshots",
    )]
    if dest.resolve() != dest or any(dest.is_relative_to(p.resolve()) for p in protected):
        raise ValueError("use a separate working cache")
    for sub in ("results", "pending", "quick", "deep"):
        if (dest / sub).resolve() != dest / sub:
            raise ValueError("refusing linked cache")
    return dest


def _smiles(side):
    if isinstance(side, str):
        side = [side]
    if not isinstance(side, list):
        raise ValueError("expected a list of participant SMILES")
    parts = [s.get("smiles") if isinstance(s, dict) else s for s in side]
    if any(not isinstance(s, str) or not s.strip() for s in parts):
        raise ValueError("invalid or missing participant SMILES")
    return parts


def _expand(item, diff):
    if not isinstance(item, dict):
        raise ValueError("expected an endpoint object")
    left, right = st._endpoints(item)
    reactants = _smiles(item.get("reactants", left or item.get("start") or []))
    products = _smiles(item.get("products", right or item.get("end") or []))
    if diff and (not reactants or len(products) != 1):
        raise ValueError("diff requires two endpoints")
    if item.get("outcome") in ("not_formed", "complex_mixture") and not diff:
        return [], [], ["NEGATIVE_PRODUCT_CONFLICT"] if products else []
    if not products or not reactants:
        return [], products, ["INCOMPLETE_STRUCTURE"]
    timeout = int(item.get("mcs_timeout", 2))
    if not 1 <= timeout <= 2:
        raise ValueError("use mcs-retry for timeouts above 2 s")
    fields = ("type", "reaction_type", "reagents", "target_smiles", "bridge_target_smiles",
              "terminal", "is_terminal", "stereo_scope", "text", "stereo_text", "stereo_hint")
    template = {k: item[k] for k in fields if k in item}
    if not template.get("text"):
        template["text"] = " ".join(str(item.get(k) or "") for k in ("notes", "selectivity"))
    return [
        dict(template, prev_smiles=".".join(reactants), next_smiles=product, mcs_timeout=timeout,
             _participant_smiles=(reactants, [product]),
             multi_product=bool(item.get("multi_product") and len(products) == 1))
        for product in products
    ], products, []


def _assemble(item, checks, products, gaps):
    if any("error" in check for check in checks):
        raise ValueError(next(c["error"] for c in checks if "error" in c))
    if any("VALENCE_INVALID" in c["step"]["failures"] for c in checks):
        raise ValueError("VALENCE_INVALID")
    issues = set(gaps) | set(item.get("issues") or []) | set(item.get("gap_codes") or [])
    cond = item.get("conditions") or {}
    conditions = (cond.get("conditions_raw") if isinstance(cond, dict) else cond)
    issues.update(st.detect_collapsed_multistep(
        conditions_raw=item.get("conditions_raw") or conditions, notes=item.get("notes"),
        reaction_type=item.get("reaction_type"), substeps=item.get("substeps"),
        is_one_pot_tandem=item.get("is_one_pot_tandem", False),
    ))
    hrms = item.get("hrms")
    if hrms and isinstance(hrms, dict):
        if len(products) != 1:
            raise ValueError("specify one HRMS target per product slot")
        hrms = [hrms]
    if hrms and (not isinstance(hrms, list) or len(hrms) != len(products)):
        raise ValueError("HRMS target count must equal product slot count")
    masses = [mass_check(sm, h or {}) for sm, h in zip(products, hrms or [])]
    if any(m["status"] == "MISMATCH" for m in masses):
        issues.add("HRMS_MISMATCH")
    triggers = set(gaps)
    for check in checks or [{}]:
        triggers.update(st.evaluate_pass2_triggers(
            product_smiles_list=products, step_verify_result=check.get("step"),
            gap_codes=list(issues), stereo_scope=item.get("stereo_scope"),
            hrms_status=item.get("hrms_status"), outcome=item.get("outcome"),
        )["pass2_triggers"])
    return dict(
        checks=checks, hrms=masses, issues=sorted(issues | triggers),
        pass2_triggers=sorted(triggers), requires_stereo_pass2=bool(triggers),
        passed=bool(checks) and all(c["step"]["passed"] for c in checks),
        all_centers_exact=bool(checks) and all(c["center"]["status"] == "exact" for c in checks),
    )


def _pending_from_snapshot(snapshot_id):
    snapshot = paths.ROOT / ".cache/chemex/unified-104/snapshots" / _handle(snapshot_id)
    meta = read_json(snapshot / "manifest.json")
    if meta["id"] != snapshot_id or meta["release"] != "review_only":
        raise ValueError("invalid snapshot")
    for name, digest in meta["files"].items():
        file = (snapshot / name).resolve()
        if not file.is_relative_to(snapshot.resolve()) or sha256_file(file) != digest:
            raise ValueError("invalid snapshot digest")
    jobs = endpoint_jobs([read_json(path) for path in sorted((snapshot / "papers").glob("*.json"))])
    for line in (snapshot / "jobs.jsonl").read_text("utf8").splitlines():
        row = json.loads(line)
        if row["solver"] == "canceled":
            yield row["job"], jobs[row["job"]], row["center"]


def _retry(payload, dest):
    timeout = int(payload.get("timeout", 12))
    if not 3 <= timeout <= 300:
        raise ValueError("timeout must be 3..300 seconds")
    workers = max(1, min(2, int(payload.get("workers", 2))))
    pending, result = [], []
    if payload.get("snapshot_id"):
        pending.extend((key, item, False, center)
                       for key, item, center in _pending_from_snapshot(payload["snapshot_id"]))
    keys = payload.get("pending_keys") or ([payload["pending_key"]] if "pending_key" in payload else [])
    if not keys and not payload.get("snapshot_id"):
        raise ValueError("supply pending_key(s) or snapshot_id")
    for key in keys:
        try:
            row = read_json(dest / "pending" / (_handle(key) + ".json"))
            if sha256_json(row) != key:
                raise ValueError("invalid pending job")
            job = row["job"]
            job["_participant_smiles"] = tuple(job["_participant_smiles"])
            pending.append((key, job, row["diff"], row.get("center")))
        except Exception as exc:
            result.append(dict(id=key, ok=False, message=str(exc)))
    costs = []
    for diff in (False, True):
        batch = {key: (dict(job, mcs_timeout=timeout), center)
                 for key, job, mode, center in pending if mode == diff}
        if not batch:
            continue
        jobs = {sha256_json(job): job for job, _ in batch.values()}
        answers, cost = run_jobs(jobs, dest / "deep", workers, diff=diff, isolate=True)
        costs.append(cost)
        for key, (job, center) in batch.items():
            a = answers[sha256_json(job)]
            if center and sha256_json(a.get("center")) != sha256_json(center):
                result.append(dict(id=key, ok=False, message="reaction center changed"))
            else:
                extra = {"recommended_action": "manual_review_queue"} if a.get("solver") == "canceled" else {}
                result.append(dict(id=key, ok="error" not in a, **a, **extra))
    out = dict(_batch_summary(result), mcs_metrics=costs, timeout=timeout, workers=workers)
    if timeout > 30:
        out["warnings"] = ["deep_mcs_timeout_exceeds_recommended_30s"]
    return out


def _batch(command, payload, dest):
    diff = command == "diff-endpoints"
    items = payload.get("items")
    if not isinstance(items, list):
        raise ValueError("items must be an array")
    jobs, order, rows = {}, {}, [None] * len(items)
    for i, item in enumerate(items):
        try:
            tasks, products, gaps = _expand(item, diff)
            keys = [sha256_json(v) for v in tasks]
            jobs.update(zip(keys, tasks))
            order[i] = keys, products, gaps
        except Exception as exc:
            rows[i] = _error_result(i, item, exc)
    workers = max(1, min(16, int(payload.get("workers", 16))))
    answers, cost = run_jobs(jobs, dest / "quick", workers, isolate=True, diff=diff,
                             cache=payload.get("cache", True))
    pending = set()
    for k, a in answers.items():
        if a["solver"] == "canceled":
            rec = dict(job=jobs[k], diff=diff, center=a.get("center"))
            key = sha256_json(rec)
            write_json_atomic(dest / "pending" / f"{key}.json", rec)
            pending.add(key)
            a["pending_key"] = key
    for i, (keys, products, gaps) in order.items():
        item = items[i]
        try:
            checks = [answers[k] for k in keys]
            if diff:
                if "error" in checks[0]:
                    raise ValueError(checks[0]["error"])
                rows[i] = _ok_result(i, item, checks[0]["diff"])
            else:
                data = _assemble(item, checks, products, gaps)
                row = _ok_result(i, item, data)
                if command == "step-verify":
                    if len(checks) == 1:
                        row["data"] = dict(checks[0]["step"], **{k: v for k, v in data.items() if k != "checks"})
                else:
                    row.update(row.pop("data"))
                rows[i] = row
        except Exception as exc:
            rows[i] = _error_result(i, item, exc)
    return dict(_batch_summary(rows), mcs_metrics=cost["mcs"], pending_keys=sorted(pending),
                unique_pairs=cost["pairs"], hits=cost["hits"], time_s=cost["time_s"])


def run(command: str, payload: dict, root: Path) -> dict:
    """The immutable result handle excludes elapsed times and cache hit counts."""
    dest = _cache(root)
    if payload.get("handle"):
        handle = _handle(payload["handle"])
        result = read_json(dest / "results" / f"{handle}.json")
        if sha256_json(result) != handle:
            raise ValueError("invalid verification result")
    else:
        if command not in ("step-verify", "verify-batch", "diff-endpoints", "mcs-retry"):
            raise ValueError("unknown verification command")
        result = _retry(payload, dest) if command == "mcs-retry" else _batch(command, payload, dest)
        record = {k: v for k, v in result.items() if k not in ("mcs_metrics", "hits", "time_s")}
        handle = sha256_json(record)
        path = dest / "results" / f"{handle}.json"
        write_json_atomic(path, record)
    offset = max(0, int(payload.get("offset", 0)))
    limit = max(1, int(payload.get("limit", 20 if command == "verify-batch" else result["total"])))
    rows = result["results"][offset:offset+limit]
    if payload.get("compact", command == "verify-batch" and result["total"] > 10):
        rows = [{k: v for k, v in r.items() if k not in ("checks", "data", "step", "diff", "center")}
                for r in rows]
    return dict(result, results=rows, handle=handle, calculated=True, proposal_only=True,
                next_offset=offset + limit if offset + limit < result["total"] else None)

