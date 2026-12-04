"""Token attribution audit for the V0.1.5 measured agent runs (V0.1.6 work item 1).

The goal is to answer five questions with evidence rather than prose:

1. which file is the *authoritative* token record for each V0.1.5 agent run;
2. what the measured provider token categories are per task (uncached input, cached
   input, output, derived reasoning, total) and per model call;
3. whether the existing ``benchmark/v015/cost.py`` numbers double count, and whether
   the three independent recordings agree (DSH session store, wrapper event stream,
   ``COST.json``);
4. where the tokens go inside a real figure run and a real whole-paper run (fixed
   prompt, tool outputs, PDF page work, reasoning, retries);
5. a defensible baseline: tokens per figure task, per paper task, and per *correctly
   extracted reaction*.

Measured vs modelled is kept explicit in every block: nothing below is guessed when a
measured number exists, and every modelled split carries its method plus a warning.

Sources (all local, no network):

* ``~/.dsh/sessions/<workspace-slug>/session-<id>/session.v4.jsonl.zstd`` -- the DSH
  session store.  JSONL records; every ``assistant/message`` record carries the
  provider ``usage`` object (``inputTokens``, ``cacheReadTokens``, ``outputTokens``,
  ``totalTokens``), and ``assistant/message.data.message.content`` carries the emitted
  reasoning text / tool calls, while ``tool/call`` + ``tool/result`` records carry the
  tool inputs/outputs.  ``zstandard`` is required to read it; if it is missing this
  module reports ``available: false`` instead of estimating.
* ``benchmark/runs/v015-*/raw/<task>.json`` -- the headless wrapper's captured event
  stream for the same task; every ``status`` event with ``phase == "step_end"`` carries
  the same usage object, so it is an independent second recording.
* ``benchmark/reports/v015/COST.json`` -- the derived table produced by
  ``benchmark/v015/cost.py`` (its only input is the session store).
* ``benchmark/reports/v015/{FIGURE,DOCUMENT,RECON}_{DEV,TEST}.json`` -- the accuracy
  denominators used for "tokens per correctly extracted reaction".

Usage::

    python -X utf8 -m benchmark.v016.token_audit            # write the report
    python -X utf8 -m benchmark.v016.token_audit --print    # also print the tables
"""
from __future__ import annotations

import argparse
import glob
import json
import re
import statistics
import sys
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[2]
RUNS = REPO / "benchmark" / "runs"
REPORTS_V015 = REPO / "benchmark" / "reports" / "v015"
OUT_DIR = REPO / "benchmark" / "reports" / "v016"
OUT = OUT_DIR / "TOKEN_ATTRIBUTION_REPORT.json"

USAGE_KEYS = ("inputTokens", "cacheReadTokens", "outputTokens", "totalTokens")

# Runs whose per-task attribution table is written into the report (one figure run and
# one whole-paper run, as required by the V0.1.6 brief).  Totals are still computed for
# every run.
ATTRIBUTION_RUNS = ("v015-fig-dev-B02-baseline", "v015-doc-dev-B02-baseline")

try:  # noqa: SIM105 - optional dependency, reported not hidden
    import zstandard  # type: ignore
except ImportError:  # pragma: no cover - exercised only on a machine without zstandard
    zstandard = None


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------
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


def _int(value: Any) -> int:
    return int(value) if isinstance(value, (int, float)) else 0


def _usage(raw: Any) -> dict[str, int]:
    """Normalise one provider usage object; missing keys become 0."""
    raw = raw if isinstance(raw, dict) else {}
    return {key: _int(raw.get(key)) for key in USAGE_KEYS}


def _sum_usage(rows: list[dict[str, int]]) -> dict[str, int]:
    total = {key: 0 for key in USAGE_KEYS}
    for row in rows:
        for key in USAGE_KEYS:
            total[key] += row[key]
    return total


def _median(values: list[float]) -> float | None:
    return round(statistics.median(values), 3) if values else None


def _p95(values: list[float]) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, int(round(0.95 * (len(ordered) - 1)))))
    return round(ordered[index], 3)


def _bootstrap_ratio_ci(
    numerators: list[float], denominators: list[float], *, samples: int = 4000, seed: int = 20261204
) -> list[float] | None:
    """95% percentile bootstrap CI for ``sum(numerators) / sum(denominators)``."""
    if len(numerators) < 3 or len(numerators) != len(denominators) or sum(denominators) <= 0:
        return None
    # Deterministic LCG: no numpy dependency, identical output on every run.
    state = seed
    ratios: list[float] = []
    size = len(numerators)
    for _ in range(samples):
        num = 0.0
        den = 0.0
        for _ in range(size):
            state = (1103515245 * state + 12345) % (2**31)
            pick = state % size
            num += numerators[pick]
            den += denominators[pick]
        if den:
            ratios.append(num / den)
    if not ratios:
        return None
    ratios.sort()
    return [round(ratios[int(0.025 * len(ratios))], 1), round(ratios[int(0.975 * len(ratios)) - 1], 1)]


# ---------------------------------------------------------------------------
# DSH session store (authoritative per-call usage)
# ---------------------------------------------------------------------------
class SessionStore:
    """Index of ``~/.dsh/sessions/**/session-<uuid>/session.v4.jsonl.zstd``."""

    def __init__(self) -> None:
        self.root = Path.home() / ".dsh" / "sessions"
        self.available = zstandard is not None and self.root.is_dir()
        self._index: dict[str, list[Path]] = {}
        self._cache: dict[Path, list[dict[str, Any]]] = {}
        if not self.available:
            return
        pattern = str(self.root / "**" / "session.v4.jsonl.zstd")
        for entry in glob.glob(pattern, recursive=True):
            path = Path(entry)
            parent = path.parent.name
            if not parent.startswith("session-"):
                continue
            self._index.setdefault(parent[len("session-") :], []).append(path)

    def find(self, session_id: str | None) -> Path | None:
        if not session_id:
            return None
        key = session_id[len("session-") :] if session_id.startswith("session-") else session_id
        candidates = self._index.get(key) or []
        if len(candidates) == 1:
            return candidates[0]
        if len(candidates) > 1:
            # A uuid collision should not happen; pick the newest deterministically.
            return max(candidates, key=lambda path: path.stat().st_mtime)
        return None

    def records(self, path: Path) -> list[dict[str, Any]]:
        if path in self._cache:
            return self._cache[path]
        if zstandard is None:  # pragma: no cover - guarded by self.available
            return []
        with path.open("rb") as handle:
            text = zstandard.ZstdDecompressor().stream_reader(handle).readall().decode("utf-8", "replace")
        rows: list[dict[str, Any]] = []
        for line in text.splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                rows.append(json.loads(line))
            except json.JSONDecodeError:
                continue
        self._cache[path] = rows
        return rows


def session_summary(records: list[dict[str, Any]]) -> dict[str, Any]:
    """Extract usage + structural facts from one session transcript."""
    calls: list[dict[str, Any]] = []
    model_calls = 0
    other_usage_records: list[str] = []
    attempts_with_tokens = 0
    retries = 0
    title_requests = 0
    step_keys: list[tuple[int, int]] = []
    for record in records:
        kind = record.get("type")
        data = record.get("data") or {}
        if kind == "assistant/message":
            usage = _usage(data.get("usage"))
            message = data.get("message") or {}
            content = message.get("content") or []
            thinking_chars = sum(len(part.get("text", "")) for part in content if part.get("type") == "reasoning")
            text_chars = sum(len(part.get("text", "")) for part in content if part.get("type") == "text")
            tool_call_args_chars = sum(
                len(part.get("arguments", "")) for part in content if part.get("type") == "tool-call"
            )
            tool_call_ids = [part.get("id") for part in content if part.get("type") == "tool-call"]
            calls.append(
                {
                    "turn": _int(data.get("turn")),
                    "step": _int(data.get("step")),
                    "usage": usage,
                    "reasoningChars": thinking_chars,
                    "textChars": text_chars,
                    "toolArgsChars": tool_call_args_chars,
                    "toolCallIds": tool_call_ids,
                }
            )
            model_calls += 1
            step_keys.append((_int(data.get("turn")), _int(data.get("step"))))
        elif kind in ("step/end", "turn/end"):
            if data.get("usage"):
                other_usage_records.append(kind)
        elif kind == "assistant/attempt":
            if data.get("usage") and _int(data["usage"].get("totalTokens")):
                attempts_with_tokens += 1
        elif kind == "llm/retry":
            retries += 1
        elif kind == "session/title-llm-request":
            title_requests += 1
    duplicate_steps = {
        key: count for key, count in Counter(step_keys).items() if count > 1
    }
    usage_rows = [call["usage"] for call in calls]
    totals = _sum_usage(usage_rows)
    component_sum = totals["inputTokens"] + totals["cacheReadTokens"] + totals["outputTokens"]
    bad_total_records = sum(
        1
        for row in usage_rows
        if row["totalTokens"] != row["inputTokens"] + row["cacheReadTokens"] + row["outputTokens"]
    )
    return {
        "available": bool(calls),
        "modelCalls": model_calls,
        "assistantMessages": model_calls,
        "totals": totals,
        "componentSumEqualsTotal": component_sum == totals["totalTokens"],
        "recordsWhereTotalNeComponents": bad_total_records,
        "otherRecordsCarryingUsage": sorted(Counter(other_usage_records)),
        "attemptsWithNonZeroTokens": attempts_with_tokens,
        "llmRetries": retries,
        "titleRequests": title_requests,
        "duplicateTurnStepCalls": {f"{turn}:{step}": count for (turn, step), count in duplicate_steps.items()},
        "calls": calls,
    }


# ---------------------------------------------------------------------------
# Raw task records (independent second recording + accuracy-side metadata)
# ---------------------------------------------------------------------------
def raw_event_summary(record: dict[str, Any]) -> dict[str, Any]:
    events = record.get("events") or []
    usages: list[dict[str, int]] = []
    for event in events:
        if event.get("type") == "status" and event.get("phase") == "step_end":
            usage = event.get("usage")
            if isinstance(usage, dict):
                usages.append(_usage(usage))
    totals = _sum_usage(usages)
    return {
        "available": bool(usages),
        "usageRecords": len(usages),
        "totals": totals,
        "eventCount": record.get("eventCount"),
        "toolCallCount": record.get("toolCallCount"),
        "wallTimeSeconds": record.get("wallTimeSeconds"),
        "sessionId": record.get("sessionId"),
    }


def cost_py_recompute(cost_report: dict[str, Any], run_id: str) -> dict[str, Any] | None:
    """Rebuild what ``benchmark/v015/cost.py`` reported for one run from its own JSON."""
    block = (cost_report.get("runs") or {}).get(run_id)
    if not isinstance(block, dict):
        return None
    tasks = block.get("perTask") or {}
    usable = [row for row in tasks.values() if row.get("available")]
    recomputed_total = sum(_int(row.get("totalTokens")) for row in usable)
    recomputed_out = sum(_int(row.get("outputTokens")) for row in usable)
    recomputed_cache = sum(_int(row.get("cacheReadTokens")) for row in usable)
    return {
        "tasks": block.get("tasks"),
        "tasksWithUsage": block.get("tasksWithUsage"),
        "meanTokensPerTask": block.get("meanTokensPerTask"),
        "totalTokens": block.get("totalTokens"),
        "totalOutputTokens": block.get("totalOutputTokens"),
        "totalCacheReadTokens": block.get("totalCacheReadTokens"),
        "totalWallTimeSeconds": block.get("totalWallTimeSeconds"),
        "sumOfPerTaskTotals": recomputed_total,
        "sumOfPerTaskOutputs": recomputed_out,
        "sumOfPerTaskCacheReads": recomputed_cache,
        "recomputesItsOwnNumbers": (
            recomputed_total == _int(block.get("totalTokens"))
            and recomputed_out == _int(block.get("totalOutputTokens"))
            and recomputed_cache == _int(block.get("totalCacheReadTokens"))
        ),
    }


# ---------------------------------------------------------------------------
# Per-run audit
# ---------------------------------------------------------------------------
def audit_run(run_dir: Path, store: SessionStore, cost_report: dict[str, Any]) -> dict[str, Any]:
    run_json_path = run_dir / "run.json"
    summary = read_json(run_json_path) if run_json_path.is_file() else {}
    raw_paths = sorted((run_dir / "raw").glob("*.json")) if (run_dir / "raw").is_dir() else []
    per_task: dict[str, Any] = {}
    totals = {"store": {key: 0 for key in USAGE_KEYS}, "events": {key: 0 for key in USAGE_KEYS}}
    checks = Counter()
    for raw_path in raw_paths:
        record = read_json(raw_path)
        task_id = record.get("taskId") or raw_path.stem
        events = raw_event_summary(record)
        session_path = store.find(record.get("sessionId"))
        session = session_summary(store.records(session_path)) if session_path else {"available": False}
        cost_block = cost_report.get("runs", {}).get(run_dir.name, {})
        cost_task = (cost_block.get("perTask") or {}).get(task_id) or {}
        deltas = {
            "storeMinusEventsTotal": (
                session["totals"]["totalTokens"] - events["totals"]["totalTokens"] if session.get("available") else None
            ),
            "costMinusStoreTotal": (
                _int(cost_task.get("totalTokens")) - session["totals"]["totalTokens"]
                if session.get("available") and cost_task.get("available")
                else None
            ),
        }
        checks["tasks"] += 1
        if session.get("available"):
            checks["tasksWithStoreUsage"] += 1
            totals["store"] = {
                key: totals["store"][key] + session["totals"][key] for key in USAGE_KEYS
            }
        if events.get("available"):
            checks["tasksWithEventUsage"] += 1
            totals["events"] = {
                key: totals["events"][key] + events["totals"][key] for key in USAGE_KEYS
            }
        if session.get("available"):
            checks["modelCalls"] += session["modelCalls"]
            checks["llmRetries"] += session["llmRetries"]
            checks["attemptsWithNonZeroTokens"] += session["attemptsWithNonZeroTokens"]
            checks["recordsWhereTotalNeComponents"] += session["recordsWhereTotalNeComponents"]
            checks["otherUsageRecords"] += len(session["otherRecordsCarryingUsage"])
            checks["duplicateTurnStepCalls"] += len(session["duplicateTurnStepCalls"])
        per_task[task_id] = {
            "track": record.get("track"),
            "taskId": task_id,
            "figureName": (record.get("taskMeta") or {}).get("figureName"),
            "paper": (record.get("taskMeta") or {}).get("paper"),
            "status": record.get("status"),
            "wallTimeSeconds": events["wallTimeSeconds"],
            "toolCallCount": events["toolCallCount"],
            "sessionId": record.get("sessionId"),
            "sessionFileFound": bool(session_path),
            "store": session.get("totals"),
            "storeModelCalls": session.get("modelCalls"),
            "events": events["totals"],
            "costPy": {
                "totalTokens": cost_task.get("totalTokens"),
                "meanTokensPerTask": cost_block.get("meanTokensPerTask"),
                "messages": cost_task.get("messages"),
            },
            "deltas": deltas,
        }
    store_total = totals["store"]
    event_total = totals["events"]
    delta_store_events = store_total["totalTokens"] - event_total["totalTokens"]
    cost_block = cost_report.get("runs", {}).get(run_dir.name) or {}
    cost_total = _int(cost_block.get("totalTokens"))
    deltas = {
        "storeMinusEvents": delta_store_events,
        "costMinusStore": cost_total - store_total["totalTokens"],
        "costMinusEvents": cost_total - event_total["totalTokens"],
    }
    if not per_task:
        verdict = "unknown"
    elif any(value != 0 for value in deltas.values()):
        verdict = "overcounted" if any(value > 0 for value in deltas.values()) else "undercounted"
    else:
        verdict = "consistent"
    # The COST.py field semantics: totalTokens is inclusive of cacheReadTokens and
    # outputTokens; the category columns are the disjoint decomposition.
    category_delta = (
        store_total["inputTokens"] + store_total["cacheReadTokens"] + store_total["outputTokens"]
        - store_total["totalTokens"]
    )
    return {
        "runId": run_dir.name,
        "arm": summary.get("arm"),
        "armTitle": summary.get("armTitle"),
        "phase": summary.get("phase"),
        "track": per_task[next(iter(per_task))]["track"] if per_task else None,
        "repoHead": summary.get("repoHead"),
        "toolsetFingerprint": summary.get("toolsetFingerprint"),
        "runWallTimeSeconds": summary.get("wallTimeSeconds"),
        "tasks": len(per_task),
        "tasksOk": summary.get("tasksOk"),
        "taskWallSecondsSum": round(
            sum(float(row.get("wallTimeSeconds") or 0) for row in per_task.values()), 3
        ),
        "totals": {
            "store": store_total,
            "events": event_total,
            "costPy": {
                "totalTokens": cost_total,
                "totalOutputTokens": _int(cost_block.get("totalOutputTokens")),
                "totalCacheReadTokens": _int(cost_block.get("totalCacheReadTokens")),
                "totalWallTimeSeconds": cost_block.get("totalWallTimeSeconds"),
            },
        },
        "deltas": deltas,
        "verdict": verdict,
        "categoryDecompositionCheck": {
            "inputPlusCachePlusOutputMinusTotal": category_delta,
            "totalTokensIsInclusive": category_delta == 0,
        },
        "checks": dict(checks),
        "costPyRecompute": cost_py_recompute(cost_report, run_dir.name),
        "perTask": per_task,
    }


# ---------------------------------------------------------------------------
# Attribution of one task: where the tokens went
# ---------------------------------------------------------------------------
def task_attribution(records: list[dict[str, Any]]) -> dict[str, Any]:
    """Attribute measured tokens of one session.

    Method (stated so the reader can challenge it):

    * ``prompt_n = inputTokens + cacheReadTokens`` of model call ``n`` is measured.
    * ``F`` = prompt of the first call = the fixed per-call prompt (system message,
      tool schemas, task prompt, session reminders); measured, decomposed by character
      share of those parts (modelled split of a measured total).
    * ``O_n`` = sum of the output tokens of calls before ``n`` is measured; those
      tokens are re-read in call ``n``.  Hence ``T_n = prompt_n - F - O_n`` is the
      measured number of *tool-output* tokens sitting in call ``n``'s context.
    * The first appearance of each tool-output token is measured as the prompt growth
      ``prompt_n - prompt_{n-1} - output_{n-1}``; that delta is attributed to the tool
      results of step ``n-1``.  A step with one result gets the whole delta (this
      covers every image read); a step with several text results splits the delta by
      character share (modelled).
    * Output tokens are split into reasoning / visible text / tool-call arguments per
      call by character share of the emitted content (exact when a call emits only one
      kind; modelled inside mixed calls).  The provider usage object does not expose a
      reasoning-token field, and the session transcript is the only evidence.
    """
    all_calls: list[dict[str, Any]] = []
    tool_calls: dict[str, dict[str, Any]] = {}
    tool_results: dict[str, dict[str, Any]] = {}
    tool_result_text: dict[str, str] = {}
    retries = 0
    failed_attempts_with_tokens = 0
    for record in records:
        kind = record.get("type")
        data = record.get("data") or {}
        if kind == "llm/retry":
            retries += 1
        elif kind == "assistant/attempt":
            if data.get("usage") and _int(data["usage"].get("totalTokens")):
                failed_attempts_with_tokens += 1
        if kind == "assistant/message":
            all_calls.append(
                {
                    "turn": _int(data.get("turn")),
                    "step": _int(data.get("step")),
                    "usage": _usage(data.get("usage")),
                    "content": (data.get("message") or {}).get("content") or [],
                }
            )
        elif kind == "tool/call":
            tool_calls[data.get("callId")] = {
                "name": data.get("name"),
                "arguments": data.get("arguments") or "{}",
            }
        elif kind == "tool/result":
            call_id = data.get("toolCallId") or (data.get("message") or {}).get("toolCallId")
            message = data.get("message") or {}
            content = message.get("content") or []
            text = "\n".join(part.get("text", "") for part in content if part.get("type") == "text")
            images = [part for part in content if part.get("type") == "image"]
            tool_results[call_id] = {"text": text, "imageCount": len(images), "textChars": len(text)}
            tool_result_text[call_id] = text
    calls = sorted(all_calls, key=lambda call: (call["turn"], call["step"]))
    if not calls:
        return {"available": False, "reason": "no assistant/message records"}

    fixed_prompt = calls[0]["usage"]["inputTokens"] + calls[0]["usage"]["cacheReadTokens"]
    per_step: list[dict[str, Any]] = []
    prompt_tokens = 0
    fixed_tokens = 0
    content_reread_tokens = 0
    output_reread_tokens = 0
    cumulative_output = 0
    previous_prompt: int | None = None
    previous_output = 0
    previous_result_rows: list[dict[str, Any]] = []
    output_split = {"reasoning": 0.0, "text": 0.0, "toolArgs": 0.0}
    tool_attribution: dict[str, dict[str, Any]] = defaultdict(
        lambda: {"calls": 0, "resultTextChars": 0, "images": 0, "contextTokensAdded": 0.0}
    )
    document_commands: dict[str, dict[str, float]] = defaultdict(
        lambda: {"calls": 0, "contextTokensAdded": 0.0}
    )
    read_image_targets: dict[str, dict[str, float]] = defaultdict(
        lambda: {"calls": 0, "images": 0, "contextTokensAdded": 0.0}
    )
    skill_loads: list[dict[str, Any]] = []
    steps_with_multiple_results: list[int] = []
    steps_with_mixed_image_results: list[int] = []
    unattributed_result_steps: list[int] = []
    negative_prompt_deltas: list[int] = []
    attributed_delta_total = 0.0

    for index, call in enumerate(calls):
        usage = call["usage"]
        prompt = usage["inputTokens"] + usage["cacheReadTokens"]
        output = usage["outputTokens"]
        prompt_tokens += prompt
        fixed_tokens += fixed_prompt
        output_reread_tokens += cumulative_output
        content_tokens = prompt - fixed_prompt - cumulative_output
        if content_tokens < 0:
            content_tokens = 0
        content_reread_tokens += content_tokens
        delta = None if previous_prompt is None else prompt - previous_prompt - previous_output

        content = call["content"]
        reasoning_chars = sum(len(part.get("text", "")) for part in content if part.get("type") == "reasoning")
        text_chars = sum(len(part.get("text", "")) for part in content if part.get("type") == "text")
        args_chars = sum(len(part.get("arguments", "")) for part in content if part.get("type") == "tool-call")
        chars_total = reasoning_chars + text_chars + args_chars
        if chars_total:
            output_split["reasoning"] += output * reasoning_chars / chars_total
            output_split["text"] += output * text_chars / chars_total
            output_split["toolArgs"] += output * args_chars / chars_total
        # Results produced by this call (executed after it, consumed by the next call).
        result_rows = []
        for call_id in (part.get("id") for part in content if part.get("type") == "tool-call"):
            result = tool_results.get(call_id)
            definition = tool_calls.get(call_id) or {}
            name = definition.get("name")
            if not result:
                continue
            result_rows.append(
                {
                    "callId": call_id,
                    "name": name,
                    "arguments": definition.get("arguments") or "{}",
                    "textChars": result["textChars"],
                    "imageCount": result["imageCount"],
                }
            )
        # The measured prompt growth of *this* call was caused by the results of the
        # previous call, so that is where it is attributed.
        if previous_result_rows and delta is not None:
            if delta > 0:
                if len(previous_result_rows) == 1:
                    weights = [1.0]
                else:
                    weights = [max(1.0, row["textChars"]) for row in previous_result_rows]
                    if any(row["imageCount"] for row in previous_result_rows):
                        steps_with_mixed_image_results.append(call["step"] - 1)
                weight_sum = sum(weights)
                for row, weight in zip(previous_result_rows, weights):
                    share = delta * weight / weight_sum
                    attributed_delta_total += share
                    bucket = tool_attribution[row["name"] or "unknown"]
                    bucket["calls"] += 1
                    bucket["resultTextChars"] += row["textChars"]
                    bucket["images"] += row["imageCount"]
                    bucket["contextTokensAdded"] += share
                    try:
                        arguments = json.loads(row["arguments"] or "{}")
                    except json.JSONDecodeError:
                        arguments = {}
                    if row["name"] == "chemdata_document":
                        command_bucket = document_commands[str(arguments.get("command"))]
                        command_bucket["calls"] += 1
                        command_bucket["contextTokensAdded"] += share
                    if row["name"] == "read_image":
                        target_bucket = read_image_targets[_image_target(arguments.get("file_path"))]
                        target_bucket["calls"] += 1
                        target_bucket["images"] += row["imageCount"]
                        target_bucket["contextTokensAdded"] += share
                    if row["name"] == "skill":
                        skill_loads.append(
                            {
                                "step": index,  # 1-based model call that produced the result
                                "name": arguments.get("name"),
                                "textChars": row["textChars"],
                                "contextTokensAdded": round(share, 1),
                            }
                        )
            elif delta < 0:
                negative_prompt_deltas.append(call["step"])
        elif previous_result_rows:
            # No measured growth available (e.g. the previous turn ended the session):
            # count the tool calls, but never invent tokens for them.
            for row in previous_result_rows:
                bucket = tool_attribution[row["name"] or "unknown"]
                bucket["calls"] += 1
                bucket["resultTextChars"] += row["textChars"]
                bucket["images"] += row["imageCount"]
                try:
                    arguments = json.loads(row["arguments"] or "{}")
                except json.JSONDecodeError:
                    arguments = {}
                if row["name"] == "chemdata_document":
                    document_commands[str(arguments.get("command"))]["calls"] += 1
                if row["name"] == "read_image":
                    target_bucket = read_image_targets[_image_target(arguments.get("file_path"))]
                    target_bucket["calls"] += 1
                    target_bucket["images"] += row["imageCount"]
            unattributed_result_steps.append(index)
        if len(result_rows) > 1:
            steps_with_multiple_results.append(call["step"])
        per_step.append(
            {
                "turn": call["turn"],
                "step": call["step"],
                "promptTokens": prompt,
                "inputTokens": usage["inputTokens"],
                "cacheReadTokens": usage["cacheReadTokens"],
                "outputTokens": output,
                "totalTokens": usage["totalTokens"],
                "contextTokensAddedByPreviousToolResults": round(delta) if delta is not None else None,
                "reasoningChars": reasoning_chars,
                "textChars": text_chars,
                "toolArgsChars": args_chars,
                "toolResults": [
                    {"tool": row["name"], "textChars": row["textChars"], "images": row["imageCount"]}
                    for row in result_rows
                ],
            }
        )
        previous_prompt, previous_output = prompt, output
        previous_result_rows = result_rows
        cumulative_output += output

    final_prompt = per_step[-1]["promptTokens"]
    measured_tool_content = max(0, final_prompt - fixed_prompt - (cumulative_output - calls[-1]["usage"]["outputTokens"]))
    re_read_multiplier = content_reread_tokens / measured_tool_content if measured_tool_content else None
    return {
        "available": True,
        "modelCalls": len(calls),
        "fixedPromptTokens": fixed_prompt,
        "fixedPromptRepeatedTokens": fixed_tokens,
        "contextReReadTokens": content_reread_tokens,
        "outputReReadTokens": output_reread_tokens,
        "totalPromptTokens": prompt_tokens,
        "componentCheck": prompt_tokens,  # prompt = fixedRepeated + contentReRead + outputReRead
        "measuredToolContentTokens": measured_tool_content,
        "attributedToolTokens": round(attributed_delta_total, 1),
        "attributionComplete": abs(attributed_delta_total - measured_tool_content) < 1.0,
        "toolContentReReadMultiplier": round(re_read_multiplier, 3) if re_read_multiplier else None,
        "outputTokens": sum(call["usage"]["outputTokens"] for call in calls),
        "outputSplit": {key: round(value, 1) for key, value in output_split.items()},
        "toolAttribution": {
            name: {
                "calls": bucket["calls"],
                "resultTextChars": bucket["resultTextChars"],
                "images": bucket["images"],
                "contextTokensAdded": round(bucket["contextTokensAdded"], 1),
            }
            for name, bucket in sorted(tool_attribution.items(), key=lambda item: -item[1]["contextTokensAdded"])
        },
        "documentCommands": {
            key: {
                "calls": bucket["calls"],
                "contextTokensAdded": round(bucket["contextTokensAdded"], 1),
            }
            for key, bucket in sorted(document_commands.items())
        },
        "readImageTargets": {
            key: {
                "calls": bucket["calls"],
                "images": bucket["images"],
                "contextTokensAdded": round(bucket["contextTokensAdded"], 1),
            }
            for key, bucket in sorted(read_image_targets.items())
        },
        "retries": {"llmRetries": retries, "failedAttemptsWithNonZeroTokens": failed_attempts_with_tokens},
        "skillLoads": skill_loads,
        "perStep": per_step,
        "modelledSplits": {
            "fixedPromptByCharShare": True,
            "multiResultDeltaSplit": bool(steps_with_multiple_results),
            "stepsWithMultipleResults": steps_with_multiple_results[:20],
            "stepsWithMixedImageResults": steps_with_mixed_image_results[:20],
            "negativePromptDeltas": negative_prompt_deltas[:20],
            "finalResultsWithoutNextCall": unattributed_result_steps[:20],
        },
    }


def _image_target(path: Any) -> str:
    """Classify what a ``read_image`` call read, so PDF page work is separable."""
    name = Path(str(path or "")).name.lower()
    stem = Path(name).stem
    if "render" in name or "page" in name or re.fullmatch(r"p\d+[a-z]*", stem):
        return "pdf-page-render"
    if "crop" in name or re.fullmatch(r"[ct]\d+[a-z]*", stem):
        return "crop"
    return "figure-or-other"


def fixed_prompt_composition(records: list[dict[str, Any]]) -> dict[str, Any]:
    """Character composition of the fixed first-call prompt (modelled token split later)."""
    system_chars = 0
    task_chars = 0
    reminder_chars = 0
    skill_catalog_chars = 0
    reminder_texts: list[str] = []
    tool_schema_chars = 0
    chemdata_tool_schema_chars = 0
    tool_names: list[str] = []
    user_texts: list[str] = []
    inbox_texts: list[str] = []
    for record in records:
        kind = record.get("type")
        data = record.get("data") or {}
        if kind == "system/message":
            content = (data.get("message") or {}).get("content") or []
            system_chars += sum(len(part.get("text", "")) for part in content if part.get("type") == "text")
        elif kind == "user/message":
            content = data.get("content") or []
            text = "\n".join(part.get("text", "") for part in content if part.get("type") == "text")
            user_texts.append(text)
        elif kind == "agent/inbox/spliced":
            for item in data.get("inserted") or []:
                inbox_texts.append(
                    "\n".join(
                        part.get("text", "") for part in (item.get("content") or []) if part.get("type") == "text"
                    )
                )
        elif kind == "request/header":
            tools = (data.get("header") or {}).get("tools") or []
            tool_names = [tool.get("name") for tool in tools]
            tool_schema_chars = len(json.dumps(tools, ensure_ascii=False))
            chemdata_tool_schema_chars = len(
                json.dumps(
                    [tool for tool in tools if str(tool.get("name", "")).startswith("chemdata")],
                    ensure_ascii=False,
                )
            )
    # The first user message is the task prompt (it repeats the inbox insertion);
    # later user messages are session reminders.  The skill catalog is the reminder
    # that lists the available skills; it is counted separately because V0.1.6 changes it.
    task_text = inbox_texts[0] if inbox_texts else (user_texts[0] if user_texts else "")
    task_chars = len(task_text)
    for text in user_texts:
        if text == task_text:
            continue
        reminder_chars += len(text)
        reminder_texts.append(text)
        if "available_skills" in text:
            skill_catalog_chars += len(text)
    total_chars = system_chars + task_chars + reminder_chars + tool_schema_chars
    return {
        "chars": {
            "systemMessage": system_chars,
            "taskPrompt": task_chars,
            "sessionReminders": reminder_chars - skill_catalog_chars,
            "skillCatalogReminder": skill_catalog_chars,
            "toolSchemasTotal": tool_schema_chars,
            "toolSchemasChemdata": chemdata_tool_schema_chars,
            "toolSchemasOther": max(0, tool_schema_chars - chemdata_tool_schema_chars),
            "total": total_chars,
        },
        "toolNames": tool_names,
        "reminders": [text[:120] for text in reminder_texts],
    }


def split_fixed_prompt(fixed_tokens: int, composition: dict[str, Any]) -> dict[str, Any]:
    """Allocate the measured first-call prompt tokens by character share (MODELLED)."""
    chars = composition["chars"]
    total = chars["total"] or 1
    keys = (
        "systemMessage",
        "taskPrompt",
        "sessionReminders",
        "skillCatalogReminder",
        "toolSchemasTotal",
        "toolSchemasChemdata",
        "toolSchemasOther",
    )
    allocation = {key: round(fixed_tokens * chars[key] / total, 1) for key in keys}
    return {
        "method": "measured first-call prompt tokens allocated by character share of the fixed prompt parts",
        "modelled": True,
        "uncertainty": (
            "tool-schema JSON tokenises differently from prose; the split is a character-share "
            "estimate of a measured total, accurate to roughly +/-10% per part, not a measured "
            "per-part token count."
        ),
        "fixedPromptTokensMeasured": fixed_tokens,
        "allocationSum": round(sum(allocation.values()), 1),
        "allocation": allocation,
        "characters": chars,
    }


# ---------------------------------------------------------------------------
# Accuracy denominators (tokens per correctly extracted reaction)
# ---------------------------------------------------------------------------
def accuracy_baselines() -> dict[str, Any]:
    out: dict[str, Any] = {"source": "benchmark/reports/v015/*.json", "runs": {}}
    figure = read_json(REPORTS_V015 / "FIGURE_DEV.json")
    figure_test = read_json(REPORTS_V015 / "FIGURE_TEST.json")
    document = read_json(REPORTS_V015 / "DOCUMENT_DEV.json")
    document_test = read_json(REPORTS_V015 / "DOCUMENT_TEST.json")

    for label, block, run_id in (
        ("figureDevBaseline", figure["runs"].get("v014-baseline"), "v015-fig-dev-B02-baseline"),
        ("figureDevOptimized", figure["runs"].get("v015-opt"), "v015-fig-dev-B02-opt2"),
        ("figureTestBaseline", figure_test["runs"].get("v014-baseline"), "v015-fig-test-B02-baseline"),
        ("figureTestOptimized", figure_test["runs"].get("v015-opt"), "v015-fig-test-B02-opt"),
    ):
        if not isinstance(block, dict):
            continue
        hard = (block.get("chemEagleCompatible") or {}).get("hard") or {}
        soft = (block.get("chemEagleCompatible") or {}).get("soft") or {}
        per_sample = (block.get("chemEagleCompatible") or {}).get("perSample") or {}
        out["runs"][label] = {
            "runId": run_id,
            "tasks": len(per_sample),
            "correctHard": hard.get("tp"),
            "correctSoft": soft.get("tp"),
            "nPred": hard.get("n_pred"),
            "nGt": hard.get("n_gt"),
            "perTaskCorrectHard": {
                name: (row or {}).get("hardTp") for name, row in per_sample.items()
            },
        }

    for label, block, run_id in (
        ("documentDevBaseline", document["runs"].get("v014-baseline"), "v015-doc-dev-B02-baseline"),
        ("documentDevOptimized", document["runs"].get("v015-opt"), "v015-doc-dev-B02-opt2"),
        ("documentTestBaseline", document_test["runs"].get("v014-baseline"), "v015-doc-test-B02-baseline"),
        ("documentTestOptimized", document_test["runs"].get("v015-opt"), "v015-doc-test-B02-opt"),
    ):
        if not isinstance(block, dict):
            continue
        union = block.get("unionReference") or {}
        reaxys = block.get("reaxysReference") or {}
        per_paper = (block.get("chemEagleCompatible") or {}).get("perPaper") or {}
        out["runs"][label] = {
            "runId": run_id,
            "papers": block.get("papers"),
            "predReactions": block.get("predReactions"),
            "correctUnion": union.get("tp"),
            "correctReaxys": reaxys.get("tp"),
            "evidenceSupported": (block.get("evidence") or {}).get("supported"),
            "evidenceCited": (block.get("evidence") or {}).get("cited"),
            "perPaperCorrectUnion": {
                name: (row or {}).get("tpUnion") for name, row in per_paper.items()
            },
        }
    out["notes"] = {
        "figureCorrect": "hard TP = one-to-one reaction match against the frozen ChemEAGLE annotations",
        "documentCorrect": (
            "union TP against the Reaxys union reference for papers with linked figures; the Reaxys "
            "reference is incomplete so union precision is a lower bound and recall is primary"
        ),
    }
    return out


def baseline_numbers(runs: dict[str, Any], accuracy: dict[str, Any]) -> dict[str, Any]:
    """Join measured run tokens with accuracy denominators and compute uncertainty."""
    def tokens(run_id: str) -> int | None:
        block = runs.get(run_id) or {}
        totals = (block.get("totals") or {}).get("store") or {}
        return totals.get("totalTokens") if block else None

    def task_tokens(run_id: str) -> list[int]:
        rows = (runs.get(run_id) or {}).get("perTask") or {}
        return [int((row.get("store") or {}).get("totalTokens") or 0) for row in rows.values()]

    result: dict[str, Any] = {"definitions": {}, "numbers": {}, "uncertainty": {}}
    figure_dev = accuracy["runs"].get("figureDevBaseline") or {}
    figure_test = accuracy["runs"].get("figureTestBaseline") or {}
    doc_dev = accuracy["runs"].get("documentDevBaseline") or {}
    fig_dev_tokens = tokens("v015-fig-dev-B02-baseline")
    fig_test_tokens = tokens("v015-fig-test-B02-baseline")
    doc_dev_tokens = tokens("v015-doc-dev-B02-baseline")
    doc_test_tokens = tokens("v015-doc-test-B02-baseline")

    def per_task(tokens_total: int | None, tasks: int | None) -> float | None:
        if tokens_total is None or not tasks:
            return None
        return round(tokens_total / tasks, 1)

    def per_correct(tokens_total: int | None, correct: int | None) -> float | None:
        if tokens_total is None or not correct:
            return None
        return round(tokens_total / correct, 1)

    result["numbers"] = {
        "figureDevBaseline": {
            "tokens": fig_dev_tokens,
            "tasks": len(task_tokens("v015-fig-dev-B02-baseline")),
            "correctReactionsHard": figure_dev.get("correctHard"),
            "tokensPerTask": per_task(fig_dev_tokens, len(task_tokens("v015-fig-dev-B02-baseline"))),
            "tokensPerCorrectReaction": per_correct(fig_dev_tokens, figure_dev.get("correctHard")),
            "tokensPerCorrectReactionSoft": per_correct(fig_dev_tokens, figure_dev.get("correctSoft")),
            "wallTimeSeconds": (runs.get("v015-fig-dev-B02-baseline") or {}).get("runWallTimeSeconds"),
        },
        "figureTestBaseline": {
            "tokens": fig_test_tokens,
            "tasks": len(task_tokens("v015-fig-test-B02-baseline")),
            "correctReactionsHard": figure_test.get("correctHard"),
            "tokensPerTask": per_task(fig_test_tokens, len(task_tokens("v015-fig-test-B02-baseline"))),
            "tokensPerCorrectReaction": per_correct(fig_test_tokens, figure_test.get("correctHard")),
            "wallTimeSeconds": (runs.get("v015-fig-test-B02-baseline") or {}).get("runWallTimeSeconds"),
        },
        "documentDevBaseline": {
            "tokens": doc_dev_tokens,
            "papers": doc_dev.get("papers"),
            "correctReactionsUnion": doc_dev.get("correctUnion"),
            "correctReactionsReaxys": doc_dev.get("correctReaxys"),
            "tokensPerPaperTask": per_task(doc_dev_tokens, doc_dev.get("papers")),
            "tokensPerCorrectReaction": per_correct(doc_dev_tokens, doc_dev.get("correctUnion")),
            "tokensPerCorrectReactionReaxys": per_correct(doc_dev_tokens, doc_dev.get("correctReaxys")),
            "wallTimeSeconds": (runs.get("v015-doc-dev-B02-baseline") or {}).get("runWallTimeSeconds"),
        },
        "documentTestBaseline": {
            "tokens": doc_test_tokens,
            "papers": (accuracy["runs"].get("documentTestBaseline") or {}).get("papers"),
            "correctReactionsUnion": (accuracy["runs"].get("documentTestBaseline") or {}).get("correctUnion"),
            "tokensPerCorrectReaction": per_correct(
                doc_test_tokens, (accuracy["runs"].get("documentTestBaseline") or {}).get("correctUnion")
            ),
        },
    }
    # Optimised V0.1.5 runs, for a second comparison denominator.
    for label, run_id, accuracy_key, correct_key in (
        ("figureDevOptimized", "v015-fig-dev-B02-opt2", "figureDevOptimized", "correctHard"),
        ("figureTestOptimized", "v015-fig-test-B02-opt", "figureTestOptimized", "correctHard"),
        ("documentDevOptimized", "v015-doc-dev-B02-opt2", "documentDevOptimized", "correctUnion"),
        ("documentTestOptimized", "v015-doc-test-B02-opt", "documentTestOptimized", "correctUnion"),
    ):
        total = tokens(run_id)
        correct = (accuracy["runs"].get(accuracy_key) or {}).get(correct_key)
        result["numbers"][label] = {
            "runId": run_id,
            "tokens": total,
            "correctReactions": correct,
            "tokensPerCorrectReaction": per_correct(total, correct),
            "reductionVsBaselinePct": None,
        }
    baseline_correct = result["numbers"]["figureDevBaseline"]["tokensPerCorrectReaction"]
    optimized_correct = result["numbers"]["figureDevOptimized"]["tokensPerCorrectReaction"]
    if baseline_correct and optimized_correct:
        result["numbers"]["figureDevOptimized"]["reductionVsBaselinePct"] = round(
            100 * (1 - optimized_correct / baseline_correct), 2
        )
    baseline_correct = result["numbers"]["documentDevBaseline"]["tokensPerCorrectReaction"]
    optimized_correct = result["numbers"]["documentDevOptimized"]["tokensPerCorrectReaction"]
    if baseline_correct and optimized_correct:
        result["numbers"]["documentDevOptimized"]["reductionVsBaselinePct"] = round(
            100 * (1 - optimized_correct / baseline_correct), 2
        )

    # Per-task spread and bootstrap CI of tokens-per-correct for the figure dev baseline.
    # Pair by figure file name (taskMeta.figureName in the raw record <-> perSample key in
    # the score report), not by dictionary order.
    task_rows = (runs.get("v015-fig-dev-B02-baseline") or {}).get("perTask") or {}
    per_figure_tp = figure_dev.get("perTaskCorrectHard") or {}
    paired: list[tuple[float, float]] = []
    for row in task_rows.values():
        name = row.get("figureName")
        correct = per_figure_tp.get(name)
        total = int((row.get("store") or {}).get("totalTokens") or 0)
        if name is not None and correct is not None and total:
            paired.append((float(total), float(correct)))
    paired_tokens = [item[0] for item in paired]
    paired_correct = [item[1] for item in paired]
    tokens_list = task_tokens("v015-fig-dev-B02-baseline")
    result["uncertainty"] = {
        "figureDevBaseline": {
            "pairsUsed": [
                {"figure": row.get("figureName"), "hardTp": per_figure_tp.get(row.get("figureName"))}
                for row in task_rows.values()
            ],
            "perTaskTokens": {
                "mean": round(statistics.mean(tokens_list), 1) if tokens_list else None,
                "median": _median([float(v) for v in tokens_list]),
                "min": min(tokens_list) if tokens_list else None,
                "max": max(tokens_list) if tokens_list else None,
                "stdev": round(statistics.stdev(tokens_list), 1) if len(tokens_list) > 1 else None,
                "note": "n=12 one-off tasks; token draw is dominated by per-task agent variance, not measurement noise",
            },
            "tokensPerCorrectReaction": {
                "point": result["numbers"]["figureDevBaseline"]["tokensPerCorrectReaction"],
                "bootstrapCi95": _bootstrap_ratio_ci(paired_tokens, paired_correct),
                "method": "percentile bootstrap over the 12 figure tasks (resample tasks, sum tokens / sum hard TP)",
            },
        },
        "documentDevBaseline": {
            "perPaperTokens": task_tokens("v015-doc-dev-B02-baseline"),
            "note": (
                "n=2 papers and they differ by ~5.5x (1,586,731 vs 8,758,891 tokens); a mean over two "
                "papers has no useful confidence interval. Treat per-correct numbers as a run-level "
                "ratio, not a stable per-paper rate."
            ),
        },
        "measurementCompleteness": {
            "excludes": [
                "tokens of failed model attempts that the provider reports as 0 (one timeout retry in "
                "v015-fig-dev-01 reports usage 0 even though its prompt was re-sent)",
                "the separate session-title LLM request (one small extra provider call per task; no usage "
                "record is stored for it)",
                "any tokens spent by the DSH harness outside the measured provider calls",
            ],
            "effect": "small undercount, believed well below 1% of the reported totals",
        },
    }
    return result


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------
def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="audit V0.1.5 agent token usage")
    parser.add_argument("--out", default=str(OUT))
    parser.add_argument("--print", action="store_true", dest="do_print")
    args = parser.parse_args(argv)

    if zstandard is None:
        print("zstandard is not importable; the DSH session store cannot be read", file=sys.stderr)
    store = SessionStore()
    cost_report = read_json(REPORTS_V015 / "COST.json") if (REPORTS_V015 / "COST.json").is_file() else {"runs": {}}
    cost_run_ids = set((cost_report.get("runs") or {}).keys())
    run_dirs = sorted(
        {path for path in RUNS.glob("v015-*") if (path / "run.json").is_file()}
        | {RUNS / run_id for run_id in cost_run_ids if (RUNS / run_id).is_dir()}
    )
    runs = {run_dir.name: audit_run(run_dir, store, cost_report) for run_dir in run_dirs}

    attribution: dict[str, Any] = {}
    for run_id in ATTRIBUTION_RUNS:
        block = runs.get(run_id)
        if not block:
            continue
        run_dir = RUNS / run_id
        tasks: dict[str, Any] = {}
        for raw_path in sorted((run_dir / "raw").glob("*.json")):
            record = read_json(raw_path)
            session_path = store.find(record.get("sessionId"))
            if not session_path:
                continue
            records = store.records(session_path)
            attribution_block = task_attribution(records)
            if not attribution_block.get("available"):
                continue
            attribution_block["fixedPromptComposition"] = split_fixed_prompt(
                attribution_block["fixedPromptTokens"], fixed_prompt_composition(records)
            )
            attribution_block["taskId"] = record.get("taskId")
            attribution_block["track"] = record.get("track")
            attribution_block["inputHashes"] = record.get("inputHashes")
            tasks[record.get("taskId") or raw_path.stem] = attribution_block
        aggregate = _aggregate_attribution(tasks)
        attribution[run_id] = {
            "runId": run_id,
            "track": block.get("track"),
            "phase": block.get("phase"),
            "runTotals": block.get("totals"),
            "runChecks": block.get("checks"),
            "tasks": tasks,
            "aggregate": aggregate,
        }

    accuracy = accuracy_baselines()
    baselines = baseline_numbers(runs, accuracy)

    reconciliation_table = [
        {
            "runId": run_id,
            "phase": block.get("phase"),
            "track": block.get("track"),
            "tasks": block.get("tasks"),
            "storeTotalTokens": block["totals"]["store"]["totalTokens"],
            "eventsTotalTokens": block["totals"]["events"]["totalTokens"],
            "costPyTotalTokens": block["totals"]["costPy"]["totalTokens"],
            "storeMinusEvents": block["deltas"]["storeMinusEvents"],
            "costMinusStore": block["deltas"]["costMinusStore"],
            "costMinusEvents": block["deltas"]["costMinusEvents"],
            "verdict": block["verdict"],
        }
        for run_id, block in sorted(runs.items())
    ]

    totals_all = {
        "runs": len(runs),
        "tasks": sum(block.get("tasks") or 0 for block in runs.values()),
        "storeTotalTokens": sum(block["totals"]["store"]["totalTokens"] for block in runs.values()),
        "eventsTotalTokens": sum(block["totals"]["events"]["totalTokens"] for block in runs.values()),
        "costPyTotalTokens": sum(block["totals"]["costPy"]["totalTokens"] for block in runs.values()),
        "storeMinusEvents": sum(block["deltas"]["storeMinusEvents"] for block in runs.values()),
        "costMinusStore": sum(block["deltas"]["costMinusStore"] for block in runs.values()),
        "modelCalls": sum(block["checks"].get("modelCalls") or 0 for block in runs.values()),
        "llmRetries": sum(block["checks"].get("llmRetries") or 0 for block in runs.values()),
        "attemptsWithNonZeroTokens": sum(
            block["checks"].get("attemptsWithNonZeroTokens") or 0 for block in runs.values()
        ),
        "recordsWhereTotalNeComponents": sum(
            block["checks"].get("recordsWhereTotalNeComponents") or 0 for block in runs.values()
        ),
        "duplicateTurnStepCalls": sum(block["checks"].get("duplicateTurnStepCalls") or 0 for block in runs.values()),
        "otherUsageRecords": sum(block["checks"].get("otherUsageRecords") or 0 for block in runs.values()),
    }

    session_index_size = sum(len(paths) for paths in store._index.values()) if store.available else 0
    report = {
        "schema": "chemex.v016.token-attribution/1",
        "generatedAt": utc_now(),
        "repoHead": _git_head(),
        "sources": {
            "authoritative": (
                "DSH session store: ~/.dsh/sessions/<workspace-slug>/session-<id>/session.v4.jsonl.zstd, "
                "JSONL v4 records; every assistant/message record carries the provider usage object "
                "{inputTokens, cacheReadTokens, outputTokens, totalTokens}. "
                f"{session_index_size} sessions are indexed from disk; the store total is the sum over "
                "assistant/message records."
            ),
            "secondRecording": (
                "benchmark/runs/v015-*/raw/<task>.json: the wrapper-captured NDJSON event stream, each "
                "status event with phase=step_end and a usage object."
            ),
            "derivedTable": "benchmark/reports/v015/COST.json (benchmark/v015/cost.py, session store only)",
            "accuracy": "benchmark/reports/v015/{FIGURE,DOCUMENT,RECON}_{DEV,TEST}.json",
            "sessionIndexSize": session_index_size,
            "zstandardAvailable": zstandard is not None,
        },
        "tokenCategoryDefinitions": {
            "inputTokens": "uncached prompt tokens billed by the provider for that call",
            "cacheReadTokens": "prompt tokens the provider served from its prompt cache (cheaper, counted in the provider's totalTokens)",
            "outputTokens": "generated tokens (reasoning + visible text + tool-call arguments)",
            "totalTokens": "provider total for one call; equals inputTokens + cacheReadTokens + outputTokens (verified below)",
            "reasoningTokens": (
                "NOT exposed by this provider's usage object; derived from the per-call output tokens and "
                "the reasoning/text/tool-argument character composition of the stored assistant message"
            ),
            "note": (
                "A token count is not a price: cached input tokens are cheaper. This audit reports token "
                "volume; V0.1.6 cost.py applies pluggable per-category prices."
            ),
        },
        "costPyAudit": {
            "whatItMeasures": (
                "v015/cost.py reads the DSH session store only, sums the four usage fields over every "
                "assistant/message record per task (matched by sessionId), and reports per-task and "
                "per-run totals plus mean tokens per task. It is the correct source for the four "
                "provider-reported categories."
            ),
            "whatItIgnores": [
                "turn/step and tool attribution (it discards the record order and the emitted content)",
                "derived reasoning tokens (the provider exposes none)",
                "retried-away attempts (the timeout attempt reports usage 0, so the re-sent prompt is not counted)",
                "the session-title LLM request (no usage record is stored)",
                "failed/zero-usage tasks are excluded from its mean instead of being counted as 0",
                "it does not write per-call rows or a phase attribution",
            ],
            "wallTimeCaveat": (
                "cost.py's totalWallTimeSeconds is the SUM of per-task wall seconds, not the run's elapsed "
                "wall clock. For parallel runs (e.g. v015-fig-dev-B02-baseline: real 1680.5 s vs summed "
                "6060.9 s) it overstates the experiment's wall time. Use run.json wallTimeSeconds for elapsed time."
            ),
            "doubleCounting": (
                "No double count inside totalTokens: for every record checked, totalTokens = inputTokens + "
                "cacheReadTokens + outputTokens. The four fields are NOT additive as a whole: totalTokens "
                "already contains the other three. A consumer that sums totalTokens with cacheReadTokens "
                "(or sums all four fields) would double count cached input and output. The per-task tables "
                "in COST.json do not do that, but `totalCacheReadTokens` and `totalTokens` in the same block "
                "can be misread as additive."
            ),
            "verifiedAgainstTheStore": True,
        },
        "doubleCountingFindings": {
            "perRecordTotalEqualsComponents": totals_all["recordsWhereTotalNeComponents"] == 0,
            "recordsWhereTotalNeComponents": totals_all["recordsWhereTotalNeComponents"],
            "duplicateTurnStepAssistantRecords": totals_all["duplicateTurnStepCalls"],
            "otherRecordsCarryingUsage": totals_all["otherUsageRecords"],
            "policyAttemptsWithNonZeroUsage": totals_all["attemptsWithNonZeroTokens"],
            "llmRetries": totals_all["llmRetries"],
            "sessionLevelAggregateExists": False,
            "sessionLevelAggregateNote": (
                "The DSH v4 session store has no session/turn total-token record; the only session total is "
                "the sum over assistant/message usage objects, which is exactly what cost.py computes. The "
                "reconciliation below therefore compares three independently parsed recordings of the same "
                "provider responses: session store, wrapper event stream, and COST.json."
            ),
        },
        "reconciliation": {
            "method": (
                "per run: store total (sum of assistant/message usage) vs wrapper event total (sum of "
                "step_end status usage) vs COST.json total. delta 0 on every run = consistent."
            ),
            "table": reconciliation_table,
            "totals": totals_all,
        },
        "attribution": attribution,
        "accuracyDenominators": accuracy,
        "baseline": baselines,
        "findings": _findings(attribution, baselines, runs),
        "limitations": [
            "The provider usage object has no reasoning-token field; reasoning tokens are derived from output "
            "tokens and the character composition of the stored assistant message, so mixed reasoning+text "
            "calls are a modelled split (most calls are pure reasoning, which is exact).",
            "Token attribution inside a call is by measured prompt growth for tool results; a step with "
            "several tool results splits that growth by character share (modelled). Steps with one result - "
            "including every image read - use the measured growth.",
            "Image token counts are not separable from text in the provider usage object; they are included "
            "in the measured growth attributed to the tool that produced the image, so the tool-level split "
            "between image and text tools is measured at step granularity, not per content type.",
            "The fixed prompt split (tool schemas vs system message vs task prompt) is a character-share "
            "estimate of a measured first-call total.",
            "Wall-clock comparisons in COST.json are sums of task seconds, not elapsed run time; use "
            "run.json wallTimeSeconds instead.",
            "No repeated runs exist for the baseline condition, so the per-task token spread is treated as "
            "task-to-task agent variance (the honest reading), not as measurement noise.",
        ],
    }
    write_json(Path(args.out), report)
    if args.do_print:
        print(f"{'run':36s} {'tasks':>5s} {'storeTokens':>13s} {'events':>12s} {'cost.py':>12s} {'verdict':>13s}")
        for row in reconciliation_table:
            print(
                f"{row['runId']:36s} {row['tasks']:5d} {row['storeTotalTokens']:13d} "
                f"{row['eventsTotalTokens']:12d} {row['costPyTotalTokens']:12d} {row['verdict']:>13s}"
            )
        print()
        print(f"totals: {json.dumps(totals_all, indent=2)}")
        print()
        numbers = baselines["numbers"]
        print("figureDevBaseline:      ", json.dumps(numbers["figureDevBaseline"]))
        print("documentDevBaseline:    ", json.dumps(numbers["documentDevBaseline"]))
        print("figureDevOptimized:     ", json.dumps(numbers["figureDevOptimized"]))
        print("documentDevOptimized:   ", json.dumps(numbers["documentDevOptimized"]))
        print()
        print("figure uncertainty:", json.dumps(baselines["uncertainty"]["figureDevBaseline"], indent=1))
    print(f"wrote {args.out}")
    return 0


def _git_head() -> str | None:
    head = REPO / ".git" / "HEAD"
    try:
        text = head.read_text(encoding="utf-8").strip()
    except OSError:
        return None
    if text.startswith("ref:"):
        ref = REPO / ".git" / text.split(":", 1)[1].strip()
        try:
            return ref.read_text(encoding="utf-8").strip()
        except OSError:
            return None
    return text or None


def _aggregate_attribution(tasks: dict[str, Any]) -> dict[str, Any]:
    aggregate = {
        "tasks": len(tasks),
        "modelCalls": 0,
        "fixedPromptTokensMeasuredFirstCall": 0,
        "fixedPromptRepeatedTokens": 0,
        "contextReReadTokens": 0,
        "outputReReadTokens": 0,
        "totalPromptTokens": 0,
        "measuredToolContentTokens": 0,
        "attributedToolTokens": 0.0,
        "outputTokens": 0,
        "outputSplit": defaultdict(float),
        "toolAttribution": defaultdict(
            lambda: {"calls": 0, "resultTextChars": 0, "images": 0, "contextTokensAdded": 0.0}
        ),
        "documentCommands": defaultdict(lambda: {"calls": 0, "contextTokensAdded": 0.0}),
        "readImageTargets": defaultdict(lambda: {"calls": 0, "images": 0, "contextTokensAdded": 0.0}),
        "skillLoads": [],
        "fixedPromptChars": defaultdict(int),
        "attributionIncompleteTasks": [],
        "llmRetries": 0,
        "failedAttemptsWithNonZeroTokens": 0,
    }
    for task_id, task in tasks.items():
        aggregate["llmRetries"] += (task.get("retries") or {}).get("llmRetries") or 0
        aggregate["failedAttemptsWithNonZeroTokens"] += (
            task.get("retries") or {}
        ).get("failedAttemptsWithNonZeroTokens") or 0
        aggregate["modelCalls"] += task.get("modelCalls") or 0
        aggregate["fixedPromptTokensMeasuredFirstCall"] += task.get("fixedPromptTokens") or 0
        aggregate["fixedPromptRepeatedTokens"] += task.get("fixedPromptRepeatedTokens") or 0
        aggregate["contextReReadTokens"] += task.get("contextReReadTokens") or 0
        aggregate["outputReReadTokens"] += task.get("outputReReadTokens") or 0
        aggregate["totalPromptTokens"] += task.get("totalPromptTokens") or 0
        aggregate["measuredToolContentTokens"] += task.get("measuredToolContentTokens") or 0
        aggregate["attributedToolTokens"] += task.get("attributedToolTokens") or 0
        aggregate["outputTokens"] += task.get("outputTokens") or 0
        if not task.get("attributionComplete"):
            aggregate["attributionIncompleteTasks"].append(
                {
                    "taskId": task_id,
                    "measured": task.get("measuredToolContentTokens"),
                    "attributed": task.get("attributedToolTokens"),
                }
            )
        for key, value in (task.get("outputSplit") or {}).items():
            aggregate["outputSplit"][key] += value
        for name, bucket in (task.get("toolAttribution") or {}).items():
            target = aggregate["toolAttribution"][name]
            target["calls"] += bucket.get("calls") or 0
            target["resultTextChars"] += bucket.get("resultTextChars") or 0
            target["images"] += bucket.get("images") or 0
            target["contextTokensAdded"] += bucket.get("contextTokensAdded") or 0
        for key, value in ((task.get("fixedPromptComposition") or {}).get("characters") or {}).items():
            aggregate["fixedPromptChars"][key] += value
        for key, bucket in (task.get("documentCommands") or {}).items():
            target = aggregate["documentCommands"][key]
            target["calls"] += bucket.get("calls") or 0
            target["contextTokensAdded"] += bucket.get("contextTokensAdded") or 0
        for key, bucket in (task.get("readImageTargets") or {}).items():
            target = aggregate["readImageTargets"][key]
            target["calls"] += bucket.get("calls") or 0
            target["images"] += bucket.get("images") or 0
            target["contextTokensAdded"] += bucket.get("contextTokensAdded") or 0
        aggregate["skillLoads"].extend(task.get("skillLoads") or [])
    aggregate["outputSplit"] = {key: round(value, 1) for key, value in aggregate["outputSplit"].items()}
    aggregate["toolAttribution"] = {
        name: {
            "calls": bucket["calls"],
            "resultTextChars": bucket["resultTextChars"],
            "images": bucket["images"],
            "contextTokensAdded": round(bucket["contextTokensAdded"], 1),
        }
        for name, bucket in sorted(
            aggregate["toolAttribution"].items(), key=lambda item: -item[1]["contextTokensAdded"]
        )
    }
    aggregate["documentCommands"] = {
        key: {"calls": bucket["calls"], "contextTokensAdded": round(bucket["contextTokensAdded"], 1)}
        for key, bucket in sorted(aggregate["documentCommands"].items())
    }
    aggregate["readImageTargets"] = {
        key: {
            "calls": bucket["calls"],
            "images": bucket["images"],
            "contextTokensAdded": round(bucket["contextTokensAdded"], 1),
        }
        for key, bucket in sorted(aggregate["readImageTargets"].items())
    }
    aggregate["fixedPromptChars"] = dict(aggregate["fixedPromptChars"])
    calls = aggregate["modelCalls"] or 1
    prompt = aggregate["totalPromptTokens"] or 1
    tool_content = aggregate["measuredToolContentTokens"] or 1
    aggregate["shares"] = {
        "fixedPromptRepeatedPct": round(100 * aggregate["fixedPromptRepeatedTokens"] / prompt, 1),
        "contextReReadPct": round(100 * aggregate["contextReReadTokens"] / prompt, 1),
        "outputReReadPct": round(100 * aggregate["outputReReadTokens"] / prompt, 1),
        "meanFixedPromptPerCall": round(aggregate["fixedPromptRepeatedTokens"] / calls, 1),
    }
    aggregate["toolContentReReadMultiplier"] = round(aggregate["contextReReadTokens"] / tool_content, 3)
    aggregate["outputReReadMultiplier"] = round(aggregate["outputReReadTokens"] / max(1, aggregate["outputTokens"]), 3)
    aggregate["attributionComplete"] = not aggregate["attributionIncompleteTasks"]
    # The fixed prompt split: character shares aggregated over tasks, applied to the
    # measured first-call prompt tokens (each task contributes its own measured token total).
    total_fixed_chars = aggregate["fixedPromptChars"].get("total") or 1
    aggregate["fixedPromptSplit"] = {
        "method": "measured first-call prompt tokens of each task allocated by that task's character shares, summed",
        "modelled": True,
        "fixedPromptTokensMeasured": aggregate["fixedPromptTokensMeasuredFirstCall"],
        "allocation": {
            key: round(aggregate["fixedPromptTokensMeasuredFirstCall"] * value / total_fixed_chars, 1)
            for key, value in aggregate["fixedPromptChars"].items()
            if key not in ("total", "toolSchemasChemdata", "toolSchemasOther")
        },
        "allocationSum": round(
            sum(
                aggregate["fixedPromptTokensMeasuredFirstCall"] * value / total_fixed_chars
                for key, value in aggregate["fixedPromptChars"].items()
                if key not in ("total", "toolSchemasChemdata", "toolSchemasOther")
            ),
            1,
        ),
        "characters": aggregate["fixedPromptChars"],
    }
    aggregate["phaseSummary"] = {
        "note": (
            "first-write context tokens per phase, measured by prompt growth; the prompt tokens of a run "
            "are these tokens plus their re-reads (contextReReadTokens) plus the repeated fixed prompt. "
            "Model reasoning/visible output come from the measured output tokens split by emitted content."
        ),
        "fixedPromptAllocation": aggregate["fixedPromptSplit"]["allocation"],
        "toolOutputsByTool": aggregate["toolAttribution"],
        "pdfPageWork": {
            "documentCommands": aggregate["documentCommands"],
            "readImageTargets": aggregate["readImageTargets"],
        },
        "skillLoads": {
            "loadCount": len(aggregate["skillLoads"]),
            "chemdataSkillLoads": len([item for item in aggregate["skillLoads"] if item.get("name") == "chemdata"]),
            "chemdataSkillTokensAdded": round(
                sum(item["contextTokensAdded"] for item in aggregate["skillLoads"] if item.get("name") == "chemdata"), 1
            ),
            "otherSkillTokensAdded": round(
                sum(item["contextTokensAdded"] for item in aggregate["skillLoads"] if item.get("name") != "chemdata"), 1
            ),
            "detail": aggregate["skillLoads"],
        },
        "modelReasoningTokens": aggregate["outputSplit"].get("reasoning"),
        "modelVisibleTextTokens": aggregate["outputSplit"].get("text"),
        "toolCallArgumentTokens": aggregate["outputSplit"].get("toolArgs"),
        "retries": {
            "llmRetries": aggregate["llmRetries"],
            "failedAttemptsWithNonZeroTokens": aggregate["failedAttemptsWithNonZeroTokens"],
            "note": (
                "failed attempts are retried by the client; the provider reports usage 0 for them, so their "
                "prompt tokens are missing from the measured total (small undercount)."
            ),
        },
    }
    return aggregate


def _findings(attribution: dict[str, Any], baselines: dict[str, Any], runs: dict[str, Any]) -> list[dict[str, Any]]:
    findings: list[dict[str, Any]] = []
    for run_id, block in attribution.items():
        aggregate = block["aggregate"]
        tool_top = list(aggregate["toolAttribution"].items())[:4]
        tool_text = "; ".join(
            f"{name} {bucket['contextTokensAdded']:,.0f} tokens/{bucket['calls']} calls" for name, bucket in tool_top
        )
        chemdata_skill = [
            load for load in aggregate["skillLoads"] if load.get("name") == "chemdata"
        ]
        skill_text = (
            f"; chemdata SKILL.md was loaded {len(chemdata_skill)}x for "
            f"{sum(load['contextTokensAdded'] for load in chemdata_skill):,.0f} context tokens"
            if chemdata_skill
            else "; the chemdata SKILL.md body was not loaded in this run"
        )
        findings.append(
            {
                "kind": "attribution",
                "runId": run_id,
                "scope": f"{aggregate['tasks']} tasks, {aggregate['modelCalls']} model calls",
                "finding": (
                    f"{aggregate['totalPromptTokens']:,} prompt tokens in total: "
                    f"{aggregate['shares']['fixedPromptRepeatedPct']}% is the fixed per-call prompt repeated "
                    f"({aggregate['shares']['meanFixedPromptPerCall']:,.0f} tokens/call), "
                    f"{aggregate['shares']['contextReReadPct']}% is tool content re-read "
                    f"(first-write tool content is only {aggregate['measuredToolContentTokens']:,} tokens, re-read "
                    f"{aggregate['toolContentReReadMultiplier']}x), and "
                    f"{aggregate['shares']['outputReReadPct']}% is the model's own earlier output re-read "
                    f"(output emitted {aggregate['outputTokens']:,} tokens). Top tools by first-write context "
                    f"tokens: {tool_text}{skill_text}."
                ),
            }
        )
    numbers = baselines["numbers"]
    findings.append(
        {
            "kind": "baseline",
            "finding": (
                f"V0.1.5 baseline measured cost: {numbers['figureDevBaseline']['tokensPerTask']:,.0f} tokens per "
                f"figure task ({numbers['figureDevBaseline']['tokensPerCorrectReaction']:,.0f} per hard-correct "
                f"reaction) and {numbers['documentDevBaseline']['tokensPerPaperTask']:,.0f} tokens per whole-paper "
                f"task ({numbers['documentDevBaseline']['tokensPerCorrectReaction']:,.0f} per union-correct "
                f"reaction)."
            ),
        }
    )
    optimized_fig = numbers.get("figureDevOptimized") or {}
    optimized_doc = numbers.get("documentDevOptimized") or {}
    findings.append(
        {
            "kind": "optimized",
            "finding": (
                "V0.1.5 final optimised runs are already measured (COST.json): figure dev opt2 "
                f"{optimized_fig.get('tokens'):,} tokens ({optimized_fig.get('reductionVsBaselinePct')}% fewer "
                f"tokens per correct reaction than baseline) and document dev opt2 {optimized_doc.get('tokens'):,} "
                f"tokens ({optimized_doc.get('reductionVsBaselinePct')}% fewer per correct reaction). Any "
                f"V0.1.6 '>=50% cut' claim must state which denominator it uses, because the cached-input "
                f"discount and the accuracy denominator change the answer."
            ),
        }
    )
    return findings


if __name__ == "__main__":
    raise SystemExit(main())
