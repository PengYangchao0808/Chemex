"""Run health: validity, failure accounting, cost and review throughput.

Input is the ``run.json`` produced by ``benchmark/run.py`` plus, optionally, ReviewEvents from the
Workbench review loop.  Every value is computed from artefacts; nothing is estimated.
VRPH (verified experiments per hour) needs human review events, so it is ``None`` with a reason when
no review has happened -- never a stand-in number.
"""

from __future__ import annotations

from statistics import mean, median


def _tokens(usage: dict | None) -> int | None:
    usage = usage or {}
    total = usage.get("totalTokens")
    if isinstance(total, int):
        return total
    prompt, completion = usage.get("promptTokens"), usage.get("completionTokens")
    if isinstance(prompt, int) or isinstance(completion, int):
        return (prompt or 0) + (completion or 0)
    return None


def compute(run: dict, contract_valid: dict[str, bool] | None = None, review_events: list[dict] | None = None) -> dict:
    tasks = run.get("tasks") or []
    attempted = [t for t in tasks if t.get("status") not in ("skipped",)]
    completed = [t for t in attempted if t.get("status") == "ok"]
    contract_valid = contract_valid or {}
    with_package = [t for t in attempted if t.get("hasReviewPackage")]
    valid_json = [
        t for t in with_package if (t.get("errorKind") not in ("invalid_json", "missing_fixture"))
    ]
    timeouts = [t for t in attempted if t.get("errorKind") == "timeout"]
    failures = [t for t in attempted if t.get("status") == "error"]
    blocked = [t for t in attempted if t.get("status") == "blocked"]
    retries = sum(int(t.get("attempts") or 1) - 1 for t in attempted)

    token_totals = [tok for tok in (_tokens(t.get("usage")) for t in attempted) if tok is not None]
    walls = [float(t.get("wallTimeSeconds") or 0.0) for t in attempted]
    figures = sum(int(t.get("figureCount") or 0) for t in attempted)
    total_wall = round(sum(walls), 6)

    confirmed = 0
    review_ms = 0
    if review_events:
        for event in review_events:
            if event.get("actor") != "human":
                continue
            review_ms += int(event.get("elapsedMs") or 0)
            if event.get("action") == "confirm":
                confirmed += 1
    vrph = None
    vrph_reason = "no human review events supplied: VRPH needs the Workbench review loop"
    if confirmed and review_ms > 0:
        vrph = round(confirmed / (review_ms / 3_600_000.0), 3)
        vrph_reason = None

    return {
        "tasksAttempted": len(attempted),
        "tasksOk": len(completed),
        "tasksBlocked": len(blocked),
        "tasksFailed": len(failures),
        "validJsonRate": (len(valid_json) / len(with_package)) if with_package else None,
        "validJsonCount": len(valid_json),
        "contractValidRate": (
            sum(1 for tid, ok in contract_valid.items() if ok) / len(contract_valid) if contract_valid else None
        ),
        "contractInvalidTasks": sorted(tid for tid, ok in contract_valid.items() if not ok),
        "timeoutCount": len(timeouts),
        "failureCount": len(failures),
        "blockedCount": len(blocked),
        "retryCount": retries,
        "averageTokens": (sum(token_totals) / len(token_totals)) if token_totals else None,
        "totalTokens": sum(token_totals) if token_totals else None,
        "tokenSource": "reported" if token_totals else "unreported",
        "totalWallTimeSeconds": total_wall,
        "meanTaskWallTimeSeconds": round(mean(walls), 6) if walls else None,
        "medianTaskWallTimeSeconds": round(median(walls), 6) if walls else None,
        "figureCount": figures,
        "timePerFigureSeconds": (round(total_wall / figures, 6) if figures else None),
        "vrph": vrph,
        "vrphNote": vrph_reason,
        "reviewEvents": len(review_events or []),
        "humanConfirmedFromEvents": confirmed,
    }
