"""Benchmark scorers.

`BenchmarkScorer` is the third benchmark interface: a pure function from predictions + references to a
score dict, wrapped in a small named object so the CLI and the reports agree on what was run.

* `reaction_f1.ReactionF1Scorer` - strict / connectivity Macro-F1 with one-to-one matching;
* `fields.FieldScorer`          - condition, yield, qualifier, failed-reaction and evidence metrics;
* `run_health.RunHealthScorer`  - validity, failure accounting, tokens, wall time, VRPH.
"""

from __future__ import annotations

from typing import Any, Protocol, runtime_checkable


@runtime_checkable
class BenchmarkScorer(Protocol):
    """Predictions + references in, a score dict out. Never invents a measurement."""

    name: str

    def score(self, *args: Any, **kwargs: Any) -> dict:  # pragma: no cover - protocol
        ...


from . import fields, reaction_f1, run_health  # noqa: E402  (after the protocol for clarity)


class ReactionF1Scorer:
    name = "reaction_f1"

    def score(self, predictions: dict[str, list[str]], references: dict[str, list[str]], **kwargs: Any) -> dict:
        return reaction_f1.score(predictions, references, **kwargs)


class FieldScorer:
    name = "fields"

    def score(self, prediction_records: list[dict], gold_records: list[dict], **kwargs: Any) -> dict:
        return fields.score_records(prediction_records, gold_records)


class RunHealthScorer:
    name = "run_health"

    def score(self, run: dict, **kwargs: Any) -> dict:
        return run_health.compute(run, **kwargs)


SCORERS: tuple[BenchmarkScorer, ...] = (ReactionF1Scorer(), FieldScorer(), RunHealthScorer())


def get_scorer(name: str) -> BenchmarkScorer:
    for scorer in SCORERS:
        if scorer.name == name:
            return scorer
    raise KeyError(f"unknown scorer {name!r}; known: {[s.name for s in SCORERS]}")
