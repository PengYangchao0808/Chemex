"""Cost model for V0.1.6: tokens and human audit per *correctly extracted* reaction.

The production metric is not "tokens per task" but the cost of one reaction that a human
reviewer accepts as correct.  Two components are kept separate on purpose:

* **machine cost** -- provider tokens, from the measured DSH session store (V0.1.5:
  ``benchmark/reports/v015/COST.json``; for new runs, pass a measurements JSON).
  Tokens are not a price: the model accepts a pluggable ``pricing`` JSON with per-category
  USD prices (cached input is cheaper than uncached input), because a "token cut" that
  shifts work into cached input is a smaller monetary cut.
* **human audit cost** -- reviewing each predicted reaction record in the Review
  Workbench.  In V0.1.5 this exists only as a *modelled* per-record review-time model
  (25 s evidence-supported, 150 s partial, 180 s missing; the same declared constants as
  ``benchmark/v015/cost_vrph.py``).  It is **explicitly modelled** here, never presented
  as a measured human study.  A real human-audit measurement can be supplied with
  ``--human-audit``; that flips ``humanAudit.mode`` to ``measured``.

Formulas (all reported per condition so nothing is hidden)::

    machine_cost      = in/1e6*price_in + cached_in/1e6*price_cached + out/1e6*price_out
    human_review_h    = (supported*25 + partial*150 + missing*180 + unclassified*default) / 3600
    human_cost        = human_review_h * human_hourly_rate
    C_reaction        = (machine_cost + human_cost) / correctly_extracted_reactions
    VRPH              = verified_reactions / human_review_h
    tokens_per_correct = tokens / correctly_extracted_reactions

When prices are absent the machine component is reported in tokens and the combined
``C_reaction`` is ``null`` with ``unit`` naming what is missing -- the script never invents
a price or a human timing.  With ``--tokens-per-human-hour`` the human hours can be
expressed as a token-equivalent so the combined metric is a pure token count; that
conversion is labelled modelled and must not be used for a published claim.

Usage::

    python -X utf8 -m benchmark.v016.cost
    python -X utf8 -m benchmark.v016.cost --measurements new_run.json --pricing pricing.json \
        --human-audit human_audit.json --tokens-per-human-hour 100000
"""
from __future__ import annotations

import argparse
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[2]
V015 = REPO / "benchmark" / "reports" / "v015"
OUT = REPO / "benchmark" / "reports" / "v016" / "COST_MODEL.json"

# Same declared constants as benchmark/v015/cost_vrph.py (a planning model, not a study).
# There is deliberately NO default per-record time for unclassified records: timing records
# that the evidence model does not cover would be inventing a human timing.
SECONDS_SUPPORTED = 25
SECONDS_PARTIAL = 150
SECONDS_MISSING = 180

# V0.1.5 score-report label -> measured run id (phase mapping from the v015 score reports).
V015_RUN_LABELS = {
    "figureDevBaseline": "v015-fig-dev-B02-baseline",
    "figureDevOptPreFix": "v015-fig-dev-B02-opt",
    "figureDevOptimized": "v015-fig-dev-B02-opt2",
    "figureTestBaseline": "v015-fig-test-B02-baseline",
    "figureTestOptimized": "v015-fig-test-B02-opt",
    "documentDevBaseline": "v015-doc-dev-B02-baseline",
    "documentDevOptimized": "v015-doc-dev-B02-opt2",
    "documentTestBaseline": "v015-doc-test-B02-baseline",
    "documentTestOptimized": "v015-doc-test-B02-opt",
    "reconDevBaseline": "v015-recon-dev-B02-baseline",
    "reconDevOptimized": "v015-recon-dev-B02-opt2",
    "reconTestBaseline": "v015-recon-test-B02-baseline",
    "reconTestOptimized": "v015-recon-test-B02-opt",
}


def utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(payload, indent=2, sort_keys=True, ensure_ascii=False, allow_nan=False) + "\n",
        encoding="utf-8",
    )


# ---------------------------------------------------------------------------
# Inputs
# ---------------------------------------------------------------------------
def default_v015_measurements() -> list[dict[str, Any]]:
    """Build the V0.1.5 baseline/optimised run list from the measured reports."""
    cost_path = V015 / "COST.json"
    if not cost_path.is_file():
        return []
    cost = read_json(cost_path)
    runs = cost.get("runs") or {}
    figure_dev = read_json(V015 / "FIGURE_DEV.json")["runs"]
    figure_test = read_json(V015 / "FIGURE_TEST.json")["runs"]
    document_dev = read_json(V015 / "DOCUMENT_DEV.json")["runs"]
    document_test = read_json(V015 / "DOCUMENT_TEST.json")["runs"]
    recon_dev = read_json(V015 / "RECON_DEV.json")["runs"]
    recon_test = read_json(V015 / "RECON_TEST.json")["runs"]

    def accuracy(label: str, split: str) -> dict[str, Any]:
        if label == "figureDevBaseline":
            block = figure_dev["v014-baseline"]
            hard = (block.get("chemEagleCompatible") or {}).get("hard") or {}
            return {"correctReactions": hard.get("tp"), "predReactions": hard.get("n_pred"), "nGt": hard.get("n_gt")}
        if label == "figureDevOptPreFix":
            block = figure_dev["v015-opt-pre-fix"]
            hard = (block.get("chemEagleCompatible") or {}).get("hard") or {}
            return {"correctReactions": hard.get("tp"), "predReactions": hard.get("n_pred"), "nGt": hard.get("n_gt")}
        if label == "figureDevOptimized":
            block = figure_dev["v015-opt"]
            hard = (block.get("chemEagleCompatible") or {}).get("hard") or {}
            return {"correctReactions": hard.get("tp"), "predReactions": hard.get("n_pred"), "nGt": hard.get("n_gt")}
        if label == "figureTestBaseline":
            block = figure_test["v014-baseline"]
            hard = (block.get("chemEagleCompatible") or {}).get("hard") or {}
            return {"correctReactions": hard.get("tp"), "predReactions": hard.get("n_pred"), "nGt": hard.get("n_gt")}
        if label == "figureTestOptimized":
            block = figure_test["v015-opt"]
            hard = (block.get("chemEagleCompatible") or {}).get("hard") or {}
            return {"correctReactions": hard.get("tp"), "predReactions": hard.get("n_pred"), "nGt": hard.get("n_gt")}
        if label == "documentDevBaseline":
            block = document_dev["v014-baseline"]
            union = block.get("unionReference") or {}
            evidence = block.get("evidence") or {}
            return {
                "correctReactions": union.get("tp"),
                "predReactions": block.get("predReactions"),
                "nGt": union.get("nGt"),
                "evidence": {
                    "supported": evidence.get("supported", 0),
                    "partial": evidence.get("partial", 0),
                    "missing": evidence.get("missing", 0),
                },
            }
        if label == "documentDevOptimized":
            block = document_dev["v015-opt"]
            union = block.get("unionReference") or {}
            evidence = block.get("evidence") or {}
            return {
                "correctReactions": union.get("tp"),
                "predReactions": block.get("predReactions"),
                "nGt": union.get("nGt"),
                "evidence": {
                    "supported": evidence.get("supported", 0),
                    "partial": evidence.get("partial", 0),
                    "missing": evidence.get("missing", 0),
                },
            }
        if label == "documentTestBaseline":
            block = document_test["v014-baseline"]
            union = block.get("unionReference") or {}
            evidence = block.get("evidence") or {}
            return {
                "correctReactions": union.get("tp"),
                "predReactions": block.get("predReactions"),
                "nGt": union.get("nGt"),
                "evidence": {
                    "supported": evidence.get("supported", 0),
                    "partial": evidence.get("partial", 0),
                    "missing": evidence.get("missing", 0),
                },
            }
        if label == "documentTestOptimized":
            block = document_test["v015-opt"]
            union = block.get("unionReference") or {}
            evidence = block.get("evidence") or {}
            return {
                "correctReactions": union.get("tp"),
                "predReactions": block.get("predReactions"),
                "nGt": union.get("nGt"),
                "evidence": {
                    "supported": evidence.get("supported", 0),
                    "partial": evidence.get("partial", 0),
                    "missing": evidence.get("missing", 0),
                },
            }
        if label == "reconDevBaseline":
            block = recon_dev["v014-baseline"]
            return {
                "correctReactions": (block.get("productMatch") or {}).get("tp"),
                "predReactions": block.get("predExamples"),
                "nGt": block.get("goldExamplesResolved"),
            }
        if label == "reconDevOptimized":
            block = recon_dev["v015-opt"]
            return {
                "correctReactions": (block.get("productMatch") or {}).get("tp"),
                "predReactions": block.get("predExamples"),
                "nGt": block.get("goldExamplesResolved"),
            }
        if label == "reconTestBaseline":
            block = recon_test["v014-baseline"]
            return {
                "correctReactions": (block.get("productMatch") or {}).get("tp"),
                "predReactions": block.get("predExamples"),
                "nGt": block.get("goldExamplesResolved"),
            }
        if label == "reconTestOptimized":
            block = recon_test["v015-opt"]
            return {
                "correctReactions": (block.get("productMatch") or {}).get("tp"),
                "predReactions": block.get("predExamples"),
                "nGt": block.get("goldExamplesResolved"),
            }
        return {}

    measurements: list[dict[str, Any]] = []
    for label, run_id in V015_RUN_LABELS.items():
        block = runs.get(run_id)
        if not isinstance(block, dict) or not block.get("available"):
            continue
        totals = {
            "inputTokens": sum(int((row or {}).get("inputTokens") or 0) for row in (block.get("perTask") or {}).values()),
            "cacheReadTokens": sum(
                int((row or {}).get("cacheReadTokens") or 0) for row in (block.get("perTask") or {}).values()
            ),
            "outputTokens": sum(int((row or {}).get("outputTokens") or 0) for row in (block.get("perTask") or {}).values()),
        }
        row = {
            "label": label,
            "source": "benchmark/reports/v015/COST.json + score reports (measured)",
            "track": label.replace("Dev", " dev").split()[0].lower(),
            "runId": run_id,
            "phase": block.get("phase"),
            "totalTokens": int(block.get("totalTokens") or 0),
            "inputTokens": totals["inputTokens"],
            "cacheReadTokens": totals["cacheReadTokens"],
            "outputTokens": totals["outputTokens"],
            "tasks": block.get("tasks"),
            "wallTimeSeconds": block.get("totalWallTimeSeconds"),
        }
        row.update(accuracy(label, "dev" if "Dev" in label else "test"))
        measurements.append(row)
    return measurements


def load_measurements(path: str | None) -> dict[str, Any]:
    if not path:
        return {
            "source": "V0.1.5 measured runs (default input)",
            "measured": True,
            "runs": default_v015_measurements(),
        }
    data = read_json(Path(path))
    runs = data.get("runs")
    if not isinstance(runs, list):
        raise SystemExit(f"{path}: expected an object with a 'runs' list")
    for index, row in enumerate(runs):
        for key in ("label", "totalTokens", "correctReactions"):
            if key not in row:
                raise SystemExit(f"{path}: runs[{index}] is missing required field {key!r}")
    return data


# ---------------------------------------------------------------------------
# Model
# ---------------------------------------------------------------------------
def review_model(run: dict[str, Any], defaults: dict[str, Any] | None = None) -> dict[str, Any]:
    """Human-review workload for one run (MODELLED, from the v015 per-record model).

    Only evidence-classified records get a modelled time.  The v015 reports classify
    document records and do not classify figure/reconstruction predictions; for those
    tracks the model returns ``reviewHours: null`` and says so, instead of inventing a
    per-record time.  Supply a measured audit (``--human-audit``) to fill them.
    """
    defaults = defaults or {}
    evidence = run.get("evidence") or {}
    supported = int(evidence.get("supported") or 0)
    partial = int(evidence.get("partial") or 0)
    missing = int(evidence.get("missing") or 0)
    classified = supported + partial + missing
    predicted = int(run.get("predReactions") or run.get("correctReactions") or 0)
    unclassified = max(0, predicted - classified)
    if classified == 0:
        return {
            "mode": "modelled-not-applicable",
            "source": (
                "no evidence classification exists for this track in the V0.1.5 reports, so no modelled "
                "per-record time is applied; supply a measured human audit (--human-audit)"
            ),
            "predictedReactions": predicted,
            "evidenceSupported": supported,
            "evidencePartial": partial,
            "evidenceMissing": missing,
            "evidenceUnclassified": unclassified,
            "reviewSeconds": None,
            "reviewHours": None,
            "assumptionsSeconds": {
                "supported": SECONDS_SUPPORTED,
                "partial": SECONDS_PARTIAL,
                "missing": SECONDS_MISSING,
            },
        }
    seconds = supported * SECONDS_SUPPORTED + partial * SECONDS_PARTIAL + missing * SECONDS_MISSING
    return {
        "mode": "modelled",
        "source": (
            "declared per-record review-time model carried from benchmark/v015/cost_vrph.py "
            "(25 s evidence-supported, 150 s partial, 180 s missing); planning estimate, not a measured "
            "human study; records with no evidence classification are counted but not timed"
        ),
        "predictedReactions": predicted,
        "evidenceSupported": supported,
        "evidencePartial": partial,
        "evidenceMissing": missing,
        "evidenceUnclassified": unclassified,
        "reviewSeconds": seconds,
        "reviewHours": round(seconds / 3600.0, 4) if seconds else None,
        "assumptionsSeconds": {
            "supported": SECONDS_SUPPORTED,
            "partial": SECONDS_PARTIAL,
            "missing": SECONDS_MISSING,
        },
    }


def apply_measured_human_audit(
    review: dict[str, Any], measured: dict[str, Any] | None, run_label: str | None = None
) -> dict[str, Any]:
    """Replace the modelled review workload with a real measurement when supplied.

    Accepted shapes for ``--human-audit`` JSON::

        {"source": "audit session 2026-12-05", "reviewHours": 1.5}
        {"source": "...", "reviewSeconds": 5400}
        {"source": "...", "runs": {"documentDevBaseline": {"reviewHours": 1.2}, ...}}
        {"source": "...", "secondsPerRecord": 30, "reviewedRecords": 111}
    """
    if not measured:
        return review
    entry: dict[str, Any] = measured
    per_run = measured.get("runs")
    if isinstance(per_run, dict) and run_label:
        entry = {**measured, **per_run.get(run_label, {})}
        if not any(key in entry for key in ("reviewHours", "reviewSeconds", "secondsPerRecord")):
            return review  # no measurement for this run: keep the modelled value
    hours = entry.get("reviewHours")
    if hours is None:
        seconds = entry.get("reviewSeconds")
        if seconds is None and entry.get("secondsPerRecord") is not None and entry.get("reviewedRecords"):
            seconds = float(entry["secondsPerRecord"]) * float(entry["reviewedRecords"])
        if seconds is None:
            raise SystemExit(
                "--human-audit needs 'reviewHours' or 'reviewSeconds' (or secondsPerRecord+reviewedRecords) "
                "plus a 'source'; refusing to guess"
            )
        hours = float(seconds) / 3600.0
    updated = dict(review)
    updated.update(
        {
            "mode": "measured",
            "source": entry.get("source") or measured.get("source") or "supplied human-audit measurement",
            "reviewHours": round(float(hours), 4),
            "reviewSeconds": round(float(hours) * 3600.0, 1),
            "measuredPerRecordSeconds": entry.get("secondsPerRecord"),
        }
    )
    return updated


def machine_cost(tokens: dict[str, int], pricing: dict[str, Any] | None) -> dict[str, Any]:
    if not pricing:
        return {
            "mode": "unpriced",
            "usd": None,
            "note": "no pricing supplied; machine cost is reported as measured tokens, never as an invented price",
        }
    in_price = pricing.get("inputUsdPerMTok")
    cached_price = pricing.get("cachedInputUsdPerMTok", in_price)
    out_price = pricing.get("outputUsdPerMTok")
    if in_price is None or out_price is None:
        return {
            "mode": "unpriced",
            "usd": None,
            "note": "pricing needs at least inputUsdPerMTok and outputUsdPerMTok",
        }
    usd = (
        tokens["inputTokens"] / 1_000_000.0 * float(in_price)
        + tokens["cacheReadTokens"] / 1_000_000.0 * float(cached_price)
        + tokens["outputTokens"] / 1_000_000.0 * float(out_price)
    )
    effective = usd / (tokens["totalTokens"] / 1_000_000.0) if tokens["totalTokens"] else None
    return {
        "mode": "priced",
        "usd": round(usd, 6),
        "effectiveUsdPerMTok": round(effective, 6) if effective is not None else None,
        "prices": {
            "inputUsdPerMTok": in_price,
            "cachedInputUsdPerMTok": cached_price,
            "outputUsdPerMTok": out_price,
        },
    }


def evaluate_run(
    run: dict[str, Any],
    *,
    pricing: dict[str, Any] | None,
    human_audit_override: dict[str, Any] | None,
    tokens_per_human_hour: float | None,
) -> dict[str, Any]:
    tokens = {
        "inputTokens": int(run.get("inputTokens") or 0),
        "cacheReadTokens": int(run.get("cacheReadTokens") or 0),
        "outputTokens": int(run.get("outputTokens") or 0),
        "totalTokens": int(run.get("totalTokens") or 0),
    }
    correct = int(run.get("correctReactions") or 0)
    review = apply_measured_human_audit(review_model(run), human_audit_override, run.get("label"))
    machine = machine_cost(tokens, pricing)
    human_hourly = (pricing or {}).get("humanHourlyRateUsd")
    human_cost = (
        round(review["reviewHours"] * float(human_hourly), 6)
        if human_hourly is not None and review.get("reviewHours") is not None
        else None
    )
    result: dict[str, Any] = {
        "label": run.get("label"),
        "runId": run.get("runId"),
        "phase": run.get("phase"),
        "track": run.get("track"),
        "source": run.get("source"),
        "tokens": tokens,
        "correctReactions": correct,
        "predReactions": run.get("predReactions"),
        "nGt": run.get("nGt"),
        "tokensPerCorrectReaction": round(tokens["totalTokens"] / correct, 1) if correct else None,
        "machineCost": machine,
        "humanAudit": {**review, "usd": human_cost},
    }
    # Combined cost: only with a declared unit; never invent prices or timings.
    if machine["mode"] == "priced" and human_cost is not None and correct:
        result["C_reaction"] = {
            "value": round((machine["usd"] + human_cost) / correct, 8),
            "unit": "usd_per_correct_reaction",
            "components": {"machineUsd": machine["usd"], "humanAuditUsd": human_cost},
            "humanComponentMode": review["mode"],
        }
    elif tokens_per_human_hour and review.get("reviewHours") is not None and correct:
        human_tokens = review["reviewHours"] * float(tokens_per_human_hour)
        result["C_reaction"] = {
            "value": round((tokens["totalTokens"] + human_tokens) / correct, 1),
            "unit": "token_equivalent_per_correct_reaction",
            "components": {
                "machineTokens": tokens["totalTokens"],
                "humanAuditTokenEquivalent": round(human_tokens, 1),
                "tokensPerHumanHour": tokens_per_human_hour,
            },
            "humanComponentMode": review["mode"],
            "modelledConversion": True,
        }
    else:
        result["C_reaction"] = {
            "value": None,
            "unit": None,
            "missing": [
                item
                for item in (
                    None if machine["mode"] == "priced" else "machine pricing (--pricing)",
                    None if human_cost is not None else "human hourly rate (--pricing humanHourlyRateUsd)",
                )
                if item
            ],
            "note": (
                "the human-audit component is explicitly modelled until a real audit measurement is supplied; "
                "C_reaction is null rather than mixing tokens with an unpriced hour"
            ),
        }
    result["humanReview"] = {
        "reviewHours": review.get("reviewHours"),
        "vrph": round(correct / review["reviewHours"], 2) if review.get("reviewHours") else None,
        "vrphEvidenceSupported": round(review.get("evidenceSupported", 0) / review["reviewHours"], 2)
        if review.get("reviewHours")
        else None,
        "note": (
            "VRPH = correctly extracted reactions per human-review hour; vrphEvidenceSupported reproduces "
            "the v015 COST_AND_VRPH convention (evidence-supported records per modelled review hour)"
        ),
    }
    return result


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------
def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="V0.1.6 cost per correctly extracted reaction")
    parser.add_argument("--measurements", default=None, help="JSON with a 'runs' list of new measurements")
    parser.add_argument("--pricing", default=None, help="JSON with inputUsdPerMTok/cachedInputUsdPerMTok/outputUsdPerMTok/humanHourlyRateUsd")
    parser.add_argument("--human-audit", default=None, help="JSON with reviewHours or reviewSeconds + source (measured audit)")
    parser.add_argument("--tokens-per-human-hour", type=float, default=None)
    parser.add_argument("--out", default=str(OUT))
    args = parser.parse_args(argv)

    measurements = load_measurements(args.measurements)
    pricing = read_json(Path(args.pricing)) if args.pricing else None
    human_audit = read_json(Path(args.human_audit)) if args.human_audit else None

    runs = measurements.get("runs") or []
    evaluated = [
        evaluate_run(
            run,
            pricing=pricing,
            human_audit_override=human_audit,
            tokens_per_human_hour=args.tokens_per_human_hour,
        )
        for run in runs
    ]
    by_label = {row["label"]: row for row in evaluated}

    def pair(base: str, optimized: str) -> dict[str, Any] | None:
        left = by_label.get(base)
        right = by_label.get(optimized)
        if not left or not right:
            return None
        return {
            "baselineLabel": base,
            "optimizedLabel": optimized,
            "tokens": {
                "baseline": left["tokens"]["totalTokens"],
                "optimized": right["tokens"]["totalTokens"],
                "reductionPct": round(
                    100 * (1 - right["tokens"]["totalTokens"] / left["tokens"]["totalTokens"]), 2
                )
                if left["tokens"]["totalTokens"]
                else None,
            },
            "tokensPerCorrectReaction": {
                "baseline": left["tokensPerCorrectReaction"],
                "optimized": right["tokensPerCorrectReaction"],
                "reductionPct": round(
                    100 * (1 - right["tokensPerCorrectReaction"] / left["tokensPerCorrectReaction"]), 2
                )
                if left["tokensPerCorrectReaction"] and right["tokensPerCorrectReaction"]
                else None,
            },
            "C_reaction": {
                "unit": right["C_reaction"]["unit"],
                "baseline": left["C_reaction"]["value"],
                "optimized": right["C_reaction"]["value"],
                "reductionPct": round(
                    100 * (1 - right["C_reaction"]["value"] / left["C_reaction"]["value"]), 2
                )
                if left["C_reaction"]["value"] and right["C_reaction"]["value"]
                else None,
            },
        }

    report = {
        "schema": "chemex.v016.cost-model/1",
        "generatedAt": utc_now(),
        "formula": {
            "C_reaction": "(machine_cost + human_audit_cost) / correctly_extracted_reactions",
            "machine_cost": (
                "inputTokens/1e6*inputUsdPerMTok + cacheReadTokens/1e6*cachedInputUsdPerMTok "
                "+ outputTokens/1e6*outputUsdPerMTok"
            ),
            "human_review_hours": (
                "(evidence_supported*25 + evidence_partial*150 + evidence_missing*180) / 3600; "
                "records with no evidence classification are counted but not timed, and a track with no "
                "classification reports null review hours instead of an invented per-record time"
            ),
            "VRPH": "verified_reactions / human_review_hours",
            "tokens_per_correct": "measured_tokens / correctly_extracted_reactions",
            "definitions": {
                "correctly_extracted_reaction": (
                    "figure tracks: hard one-to-one ChemEAGLE reaction match; document tracks: union-reference "
                    "true positive (the Reaxys reference is incomplete, so union precision is a lower bound); "
                    "reconstruction tracks: product-match true positive"
                ),
                "unit": (
                    "usd_per_correct_reaction only when pricing is supplied; otherwise token counts per correct "
                    "reaction with the human component reported separately"
                ),
            },
        },
        "inputs": {
            "measurements": {
                "source": measurements.get("source"),
                "runCount": len(runs),
                "humanAuditFiles": args.human_audit,
            },
            "pricingSupplied": pricing is not None,
            "pricing": pricing,
            "humanAudit": {
                "mode": "measured" if human_audit else "modelled",
                "source": human_audit.get("source") if human_audit else "V0.1.5 declared per-record model",
                "pluggableFile": "--human-audit JSON with reviewHours/reviewSeconds and a source",
                "tokensPerHumanHour": args.tokens_per_human_hour,
            },
        },
        "runs": evaluated,
        "comparisons": {
            "figureDev": pair("figureDevBaseline", "figureDevOptimized"),
            "figureTest": pair("figureTestBaseline", "figureTestOptimized"),
            "documentDev": pair("documentDevBaseline", "documentDevOptimized"),
            "documentTest": pair("documentTestBaseline", "documentTestOptimized"),
            "reconDev": pair("reconDevBaseline", "reconDevOptimized"),
            "reconTest": pair("reconTestBaseline", "reconTestOptimized"),
        },
        "v016BaselineToUse": {
            "figure": {
                "tokensPerTask": by_label.get("figureDevBaseline", {}).get("tokens", {}).get("totalTokens")
                and round(
                    by_label["figureDevBaseline"]["tokens"]["totalTokens"]
                    / by_label["figureDevBaseline"].get("tasks", 12),
                    1,
                ),
                "tokensPerCorrectReaction": by_label.get("figureDevBaseline", {}).get("tokensPerCorrectReaction"),
                "C_reaction": by_label.get("figureDevBaseline", {}).get("C_reaction"),
            },
            "document": {
                "tokensPerPaper": round(
                    by_label["documentDevBaseline"]["tokens"]["totalTokens"] / 2, 1
                )
                if by_label.get("documentDevBaseline")
                else None,
                "tokensPerCorrectReaction": by_label.get("documentDevBaseline", {}).get("tokensPerCorrectReaction"),
                "C_reaction": by_label.get("documentDevBaseline", {}).get("C_reaction"),
            },
            "note": (
                "V0.1.6 must be compared on the same track and the same accuracy denominator; the >=50% token "
                "target is a statement about tokens per correctly extracted reaction, not about task totals."
            ),
        },
        "limitations": [
            "The human-audit component is a declared planning model (V0.1.5 constants), not a measured human "
            "study; it is marked modelled and can be replaced with --human-audit.",
            "Machine tokens are provider token volume, not price: cached input tokens are cheaper, so a token "
            "reduction does not translate one-to-one into USD without --pricing.",
            "n is small (2 papers for document tracks, 7-12 tasks for other tracks); per-correct ratios are run "
            "level, not stable per-item rates.",
            "The document union reference is incomplete, so union correctness is a lower bound on true correctness.",
        ],
    }
    write_json(Path(args.out), report)
    print(f"wrote {args.out}")
    for row in evaluated:
        print(
            f"{row['label']:26s} tokens={row['tokens']['totalTokens']:>10d} correct={row['correctReactions']:>4} "
            f"tok/correct={row['tokensPerCorrectReaction']} humanH={row['humanAudit']['reviewHours']} "
            f"VRPH={row['humanReview']['vrph']} C={row['C_reaction']['value']} ({row['C_reaction']['unit']})"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
