"""Prediction adapters: contract objects -> benchmark-internal record shapes.

The `PredictionAdapter` protocol is the second of the three benchmark interfaces: it takes one
`ReviewPackage` and produces exactly one downstream representation. Two adapters exist, both pure
functions wrapped in small objects so they can be discovered and type-checked:

* `chemdata_to_official.ChemdataToOfficialAdapter` - ReviewPackage -> RxnMiner V2 unified prediction
  format (`rxnminer-v2-unified`: per-instance `selected_examples[]`, stereo preserved, atom maps only if
  the source had them);
* `reviewpackage_to_gold.ReviewpackageToFieldRecords` - ReviewPackage -> field records for local scoring.
"""

from __future__ import annotations

from typing import Any, Protocol, runtime_checkable


@runtime_checkable
class PredictionAdapter(Protocol):
    """One ReviewPackage in, one benchmark representation out. Never fabricates a value."""

    name: str
    output_kind: str

    def convert(self, package: dict, **kwargs: Any) -> Any:  # pragma: no cover - protocol
        ...


from . import chemdata_to_official, reviewpackage_to_gold  # noqa: E402  (after the protocol for clarity)


class ChemdataToOfficialAdapter:
    name = "chemdata_to_official"
    output_kind = chemdata_to_official.OFFICIAL_FORMAT

    def convert(self, package: dict, **kwargs: Any) -> dict:
        return chemdata_to_official.to_official(package, **kwargs)


class ReviewpackageToFieldRecords:
    name = "reviewpackage_to_gold"
    output_kind = "field-records"

    def convert(self, package: dict, **kwargs: Any) -> list[dict]:
        return reviewpackage_to_gold.reviewpackage_to_gold_records(package)


ADAPTERS: tuple[PredictionAdapter, ...] = (ChemdataToOfficialAdapter(), ReviewpackageToFieldRecords())


def get_adapter(name: str) -> PredictionAdapter:
    for adapter in ADAPTERS:
        if adapter.name == name:
            return adapter
    raise KeyError(f"unknown prediction adapter {name!r}; known: {[a.name for a in ADAPTERS]}")
