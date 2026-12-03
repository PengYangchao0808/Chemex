"""V0.1.3 Stereo Guard ablation on the recorded 200-image run (real model calls, cached).

Stages
  S00  recorded V0.1.2 predictions (no model call)
  S01  deterministic stereo-audit only (no model call): how many predictions carry unassigned
       potential stereocentres. Used to decide whether a missing-stereo trigger is worth anything.
  S02  conflict detection: a second independent model transcribes each drawing; a conflict is a pair
       whose connectivity is identical but whose stereo-aware SMILES differ. No change is applied.
  S03  agreement-gated correction: for each conflict, model A re-checks the image with a
       stereo-focused prompt; the new answer replaces the old one only when it parses, keeps
       connectivity, and canonicalises to exactly what model B produced.
  N01  negative control kept for the record: accept the second opinion whenever connectivity is
       preserved (no agreement gate). This is what a naive "ask another model" patch would do.

Development uses the 60-image dev split registered in SPLIT.json; the frozen S03 rule is then applied
once to the 140-image holdout. Gold is only ever used for scoring.
"""
from __future__ import annotations

import argparse
import concurrent.futures
import json
import pathlib
import sys

REPO = pathlib.Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "benchmark" / "v012" / "molecule"))
sys.path.insert(0, str(REPO / "skills" / "chemdata" / "scripts"))

from benchmark.runners import _read_credential  # noqa: E402
from vision_ocsr import clean_smiles, load_rows  # noqa: E402
import chemistry  # noqa: E402

RUN = REPO / "benchmark" / "runs" / "v012-molecule-vision-200"
OUTDIR = REPO / "benchmark" / "reports" / "v013" / "stereo"
CACHE = REPO / "tmp" / "v013-stereo" / "cache"
IMAGES = REPO / "tmp" / "v013-stereo" / "images"
SAMPLE_LIMITS = {"ACS": 80, "CLEF": 60, "JPO": 60}
SAMPLE_SEED = 20261203
MODEL_A = "gemini-4-argon"
MODEL_B = "claude-haiku-5-5"
SECOND_PROMPT = (
    "Independently transcribe this molecular drawing to SMILES. Preserve every drawn wedge/dash and "
    "E/Z double bond exactly. If a stereocentre is drawn without a wedge/dash, leave it unspecified. "
    "Return ONLY the SMILES on one line."
)
STEREO_PROMPT = (
    "Re-examine this molecular drawing focusing ONLY on stereochemistry: every wedge/dash bond and "
    "every E/Z double bond. Return ONLY one SMILES that preserves exactly the stereochemistry drawn. "
    "Do not invent a configuration that is not drawn. Single line, no prose."
)
API_KEY = ""
_IMAGE_MAP: dict[str, bytes] = {}


def rel(path: pathlib.Path) -> str:
    try:
        return path.resolve().relative_to(REPO).as_posix()
    except ValueError:
        return str(path)


def image_bytes(sample_id: str) -> bytes:
    if not _IMAGE_MAP:
        for config, limit in SAMPLE_LIMITS.items():
            for row in load_rows(config, limit, SAMPLE_SEED):
                _IMAGE_MAP[row["sampleId"]] = row["imageBytes"]
    return _IMAGE_MAP[sample_id]


def audit(smiles: str) -> dict:
    try:
        report = chemistry.stereo_audit(smiles)
    except Exception as exc:  # noqa: BLE001
        return {"canonicalSmiles": None, "connectivity": None, "parseError": f"{type(exc).__name__}: {exc}"}
    return report if isinstance(report, dict) else {"canonicalSmiles": None}


def connectivity(smiles: str):
    return audit(smiles).get("connectivity")


def canonical(smiles: str):
    return audit(smiles).get("canonicalSmiles")


def unassigned(smiles: str) -> int:
    report = audit(smiles)
    return int((report.get("tetrahedral") or {}).get("unassigned") or 0) + int((report.get("doubleBonds") or {}).get("unassigned") or 0)


def call(sample_id: str, model: str, prompt: str, tag: str, gold: str | None = None) -> str:
    CACHE.mkdir(parents=True, exist_ok=True)
    path = CACHE / f"{sample_id}__{model}__{tag}.json"
    if path.is_file():
        return json.loads(path.read_text(encoding="utf-8")).get("predictedSmiles") or ""
    import urllib.error
    import urllib.request
    import base64
    import uuid
    import time
    body = {"model": model, "messages": [{"role": "user", "content": [
        {"type": "text", "text": prompt},
        {"type": "image_url", "image_url": {"url": "data:image/png;base64," + base64.b64encode(image_bytes(sample_id)).decode()}}]}],
        "max_tokens": 2500, "temperature": 0.0, "stream": False}
    request = urllib.request.Request(
        "https://opencode.ai/inference/go/v1/chat/completions", data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json", "Authorization": "Bearer " + API_KEY,
                 "User-Agent": "chemex-v013-stereo/1.0", "x-opencode-session": str(uuid.uuid4())}, method="POST")
    started = time.perf_counter()
    last_error = None
    for attempt in range(3):
        try:
            with urllib.request.urlopen(request, timeout=300) as response:
                payload = json.loads(response.read().decode())
            choice = (payload.get("choices") or [{}])[0]
            content = (choice.get("message") or {}).get("content") or ""
            predicted = clean_smiles(content)
            path.write_text(json.dumps({"sampleId": sample_id, "model": model, "tag": tag, "predictedSmiles": predicted,
                                        "rawResponse": content[:4000], "httpStatus": 200,
                                        "usage": payload.get("usage"), "wallTimeSeconds": time.perf_counter() - started},
                                       ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            return predicted
        except urllib.error.HTTPError as exc:
            last_error = f"HTTP {exc.code}: {exc.read().decode('utf-8', 'replace')[:200]}"
        except Exception as exc:  # noqa: BLE001
            last_error = f"{type(exc).__name__}: {exc}"
        time.sleep(2 * (attempt + 1))
    path.write_text(json.dumps({"sampleId": sample_id, "model": model, "tag": tag, "predictedSmiles": "",
                                "error": last_error}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return ""


def score(samples: dict[str, dict], ids: list[str], preds: dict[str, str]) -> dict:
    conn = stereo = invalid = 0
    parseable = 0
    for sid in ids:
        gold = samples[sid].get("goldSmiles") or ""
        if not canonical(gold):
            continue
        parseable += 1
        pred = preds.get(sid) or ""
        if not canonical(pred):
            invalid += 1
            continue
        conn += int(bool(connectivity(pred)) and connectivity(pred) == connectivity(gold))
        stereo += int(canonical(pred) == canonical(gold))
    total = len(ids)
    return {"samples": total, "goldParseable": parseable,
            "connectivityMatched": conn, "stereoMatched": stereo,
            "connectivityExactMatch": conn / parseable if parseable else None,
            "stereoAwareExactMatch": stereo / parseable if parseable else None,
            "connectivityEndToEnd": conn / total if total else None,
            "stereoEndToEnd": stereo / total if total else None,
            "invalidSmiles": invalid, "invalidSmilesRate": invalid / total if total else None}


def stage_split(samples: dict[str, dict], ids: list[str], tag: str) -> dict:
    base = {sid: samples[sid].get("predictedSmiles") or "" for sid in ids}
    result = {"S00": score(samples, ids, base)}
    flagged = {sid for sid in ids if unassigned(base[sid]) > 0 and canonical(base[sid])}
    result["S01"] = {"flaggedForReview": len(flagged), "flaggedIds": sorted(flagged)}
    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
        second = dict(pool.map(lambda sid: (sid, call(sid, MODEL_B, SECOND_PROMPT, "second")), ids))
    conflicts = [sid for sid in ids if canonical(second.get(sid) or "") and connectivity(second.get(sid)) == connectivity(base[sid])
                 and canonical(second.get(sid)) != canonical(base[sid])]
    result["S02"] = {"secondModelAnswers": sum(1 for sid in ids if canonical(second.get(sid) or "")),
                     "conflicts": len(conflicts), "conflictIds": conflicts}
    # N01: naive acceptance of the second opinion
    naive = dict(base)
    for sid in conflicts:
        if canonical(second.get(sid) or ""):
            naive[sid] = second[sid]
    result["N01"] = score(samples, ids, naive)
    # S03: re-ask A, accept only on two-model agreement
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        rechecked = dict(pool.map(lambda sid: (sid, call(sid, MODEL_A, STEREO_PROMPT, "stereo")), conflicts)) if conflicts else {}
    agreed = dict(base)
    accepted = []
    for sid in conflicts:
        candidate = rechecked.get(sid) or ""
        if canonical(candidate) and connectivity(candidate) == connectivity(base[sid]) and canonical(candidate) == canonical(second[sid]):
            agreed[sid] = candidate
            accepted.append(sid)
    result["S03"] = {"conflictsRechecked": len(rechecked), "acceptedOnAgreement": len(accepted),
                     "acceptedIds": accepted, **score(samples, ids, agreed)}
    result["split"] = tag
    return result


def main() -> int:
    global API_KEY
    parser = argparse.ArgumentParser()
    parser.add_argument("--splits", nargs="+", default=["dev", "holdout"])
    args = parser.parse_args()
    API_KEY = _read_credential("OPENCODE_GO_API_KEY") or ""
    if not API_KEY:
        raise SystemExit("missing OPENCODE_GO_API_KEY")
    samples = {json.loads(line)["sampleId"]: json.loads(line)
               for line in (RUN / "samples.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()}
    split = json.loads((REPO / "benchmark" / "reports" / "v013" / "stereo" / "SPLIT.json").read_text(encoding="utf-8"))
    stages = {}
    for name in args.splits:
        stages[name] = stage_split(samples, split[name], name)
        row = stages[name]
        print(f'{name}: S00 stereo={row["S00"]["stereoAwareExactMatch"]:.4f} '
              f'S02 conflicts={row["S02"]["conflicts"]} N01 stereo={row["N01"]["stereoAwareExactMatch"]:.4f} '
              f'S03 stereo={row["S03"]["stereoAwareExactMatch"]:.4f} accepted={row["S03"]["acceptedOnAgreement"]}')
    document = {
        "schemaVersion": "chemex-v013-stereo-ablation/1.0.0",
        "source": rel(RUN),
        "split": {"path": "benchmark/reports/v013/stereo/SPLIT.json", "seed": split.get("seed"),
                  "dev": len(split["dev"]), "holdout": len(split["holdout"])},
        "models": {"S02secondOpinion": MODEL_B, "S03recheck": MODEL_A},
        "stages": stages,
        "rules": {
            "S01": "flag predictions with potential but unassigned stereocentres; no gold consulted",
            "S02": "conflict = second model gives identical connectivity but different stereo-aware SMILES",
            "S03": "accept the re-checked answer only when it keeps connectivity and canonicalises exactly to the second model's answer",
            "N01": "negative control: accept the second opinion whenever connectivity is preserved",
        },
        "goldUsage": "gold is used only in score(); it never triggers or gates an accepted correction",
    }
    OUTDIR.mkdir(parents=True, exist_ok=True)
    (OUTDIR / "STEREO_ABLATION.json").write_text(json.dumps(document, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
