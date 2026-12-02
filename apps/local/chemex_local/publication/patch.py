"""``apply-patch`` — paper-level patch replay with two-phase validation (W3-C).

The TASKBOOK rule is strict: *「导入端预演整份纸级补丁，逐事件验证版本、基线、
归属、前后内容和依赖。任何冲突返回冲突事件清单，整份本次导入无新增提交。」*

So the plan is computed **inside** the writer transaction (``append_guarded``):
validation and append observe the same committed state, and a single conflict
aborts the append before a byte is journalled. The whole patch commits as one
paper-level ``apply_patch`` journal line, which the projection replays as a
sequence of accepted ReviewEvents.
"""

from __future__ import annotations

import copy
import json
from dataclasses import dataclass, field
from typing import Any

from ..workspace.hashing import canonical_json
from ..workspace.store import TransactionNoop, append_guarded
from .errors import PublicationError
from .manifest import PublishedRecord, load_schema, read_publication
from .snapshot import paper_digest


@dataclass
class PatchPlan:
    """Outcome of validating a whole patch against one committed paper state."""

    patch_id: str
    publication_id: str
    project_id: str
    paper_id: str
    duplicates: list[str] = field(default_factory=list)
    applicable: list[dict[str, Any]] = field(default_factory=list)
    conflicts: list[dict[str, Any]] = field(default_factory=list)
    baseline: dict[str, Any] = field(default_factory=dict)
    local_versions: dict[str, int | None] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return {
            "patch_id": self.patch_id,
            "publication_id": self.publication_id,
            "project_id": self.project_id,
            "paper_id": self.paper_id,
            "baseline": self.baseline,
            "duplicates": list(self.duplicates),
            "duplicate_event_ids": list(self.duplicates),
            "would_commit": [event["event_id"] for event in self.applicable],
            "committed_event_ids": [],
            "conflicts": list(self.conflicts),
            "conflict_event_ids": [item["event_id"] for item in self.conflicts],
            "local_versions": dict(self.local_versions),
        }


class PatchConflict(PublicationError):
    """The patch cannot be applied as a whole; nothing was committed."""

    def __init__(self, plan: PatchPlan, code: str | None = None) -> None:
        resolved = code or ("baseline_mismatch" if plan.baseline.get("match") is False else "patch_conflict")
        super().__init__(
            resolved,
            "the patch conflicts with the local state; no event was committed",
            conflicts=plan.conflicts,
            local_versions=plan.local_versions,
            baseline=plan.baseline,
            patch_id=plan.patch_id,
            publication_id=plan.publication_id,
        )
        self.plan = plan


def validate_patch(patch: object, *, project_id: str, paper_id: str) -> dict[str, Any]:
    """Structural validation against the frozen v2 ``Patch`` schema."""
    import jsonschema

    if not isinstance(patch, dict):
        raise PublicationError("invalid_payload", "a Patch must be a JSON object")
    validator = jsonschema.Draft202012Validator(load_schema("model.patch.schema.json"))
    errors = sorted(validator.iter_errors(patch), key=lambda error: list(error.absolute_path))
    if errors:
        first = errors[0]
        location = "/".join(str(part) for part in first.absolute_path) or "$"
        raise PublicationError(
            "invalid_payload",
            f"Patch is not contract-valid; first at {location}: {first.message}",
        )
    if patch["project_id"] != project_id or patch["paper_id"] != paper_id:
        raise PublicationError(
            "invalid_payload",
            "the Patch belongs to a different project/paper than the import route",
            patch_project=patch["project_id"],
            patch_paper=patch["paper_id"],
        )
    event_ids = [event["event_id"] for event in patch["events"]]
    if len(set(event_ids)) != len(event_ids):
        raise PublicationError("invalid_payload", "a Patch must not repeat an event_id")
    return patch


def _load_publication(workspace: Any, patch: dict[str, Any], paper_id: str) -> PublishedRecord:
    try:
        return read_publication(workspace, patch["publication_id"])
    except PublicationError as error:
        if error.code != "publication_unknown":
            raise
        raise PublicationError(
            "baseline_mismatch",
            f"publication {patch['publication_id']!r} is not a committed local publication, "
            "so the patch baseline cannot be proven",
            conflicts=[
                {
                    "event_id": event["event_id"],
                    "reaction_id": event["reaction_id"],
                    "code": "publication_unknown",
                    "local_version": None,
                }
                for event in patch["events"]
            ],
            local_versions={},
        ) from error


def _baseline_check(publication: PublishedRecord, patch: dict[str, Any], paper_id: str) -> dict[str, Any]:
    entry = publication.paper_entry(paper_id)
    recorded = entry["paper_snapshot_sha256"]
    baseline = {
        "publication_snapshot_sha256": recorded,
        "patch_snapshot_sha256": patch["paper_snapshot_sha256"],
        "match": recorded == patch["paper_snapshot_sha256"],
    }
    # Recompute the record's digest from the snapshot bytes stored at publish
    # time (sha256(JCS(paper))): a locally tampered record must not be trusted.
    paper_path = publication.directory / "snapshots" / f"{paper_id}.paper.json"
    if not paper_path.is_file():
        baseline["match"] = False
        baseline["local_snapshot_missing"] = True
        return baseline
    try:
        stored = json.loads(paper_path.read_text(encoding="utf-8"))
        baseline["local_snapshot_sha256"] = paper_digest(stored)
    except (OSError, UnicodeError, json.JSONDecodeError, TypeError, ValueError):
        baseline["match"] = False
        baseline["local_snapshot_invalid"] = True
        return baseline
    if baseline["local_snapshot_sha256"] != recorded:
        baseline["match"] = False
        baseline["local_snapshot_stale"] = True
    return baseline


def _conflict(
    event: dict[str, Any],
    code: str,
    virtual: dict[str, dict[str, Any]],
    detail: str | None = None,
) -> dict[str, Any]:
    local = virtual.get(event["reaction_id"])
    item = {
        "event_id": event["event_id"],
        "reaction_id": event["reaction_id"],
        "code": code,
        "local_version": local["version"] if local else None,
        "base_version": event.get("base_version"),
        "next_version": event.get("next_version"),
    }
    if detail:
        item["detail"] = detail
    return item


def plan_patch(
    state: Any,
    patch: dict[str, Any],
    publication: PublishedRecord,
) -> PatchPlan:
    """Validate every event of *patch* against *state* without writing anything.

    *state* is a ``PaperState``; the caller guarantees it is the committed
    projection observed under the writer transaction.
    """
    paper_id = patch["paper_id"]
    plan = PatchPlan(
        patch_id=patch["patch_id"],
        publication_id=patch["publication_id"],
        project_id=patch["project_id"],
        paper_id=paper_id,
    )
    plan.baseline = _baseline_check(publication, patch, paper_id)
    plan.local_versions = {
        reaction_id: reaction.get("version") for reaction_id, reaction in state.reactions.items()
    }

    if not plan.baseline["match"]:
        plan.conflicts = [
            _conflict(
                event,
                "paper_snapshot_mismatch",
                state.reactions,
                "the patch was exported from a different published snapshot",
            )
            for event in patch["events"]
        ]
        return plan

    virtual: dict[str, dict[str, Any]] = {
        reaction_id: copy.deepcopy(reaction) for reaction_id, reaction in state.reactions.items()
    }
    seen_patch_events: dict[str, dict[str, Any]] = {}

    for event in patch["events"]:
        event_id = event["event_id"]
        reaction_id = event["reaction_id"]
        if event.get("project_id") != state.project_id or event.get("paper_id") != state.paper_id:
            plan.conflicts.append(_conflict(event, "foreign_event", virtual))
            continue
        known = state.events.get(event_id)
        if known is not None:
            if canonical_json(known) == canonical_json(event):
                plan.duplicates.append(event_id)
            else:
                plan.conflicts.append(
                    _conflict(event, "event_content_conflict", virtual, "same event_id, different content")
                )
            continue
        duplicate_in_patch = seen_patch_events.get(event_id)
        if duplicate_in_patch is not None:
            plan.conflicts.append(_conflict(event, "duplicate_event_id", virtual))
            continue

        current = virtual.get(reaction_id)
        if current is None:
            plan.conflicts.append(_conflict(event, "unknown_reaction", virtual))
            continue
        base_version = event["base_version"]
        if base_version != current.get("version"):
            plan.conflicts.append(_conflict(event, "version_conflict", virtual))
            continue
        if event["next_version"] != base_version + 1:
            plan.conflicts.append(_conflict(event, "version_conflict", virtual, "next_version is not base+1"))
            continue
        before = event.get("before")
        if not isinstance(before, dict) or canonical_json(before) != canonical_json(current):
            plan.conflicts.append(
                _conflict(event, "before_mismatch", virtual, "before does not match the local reaction")
            )
            continue
        after = event.get("after")
        if not isinstance(after, dict):
            plan.conflicts.append(_conflict(event, "after_mismatch", virtual, "after is missing"))
            continue
        if (
            after.get("reaction_id") != reaction_id
            or after.get("project_id") != state.project_id
            or after.get("paper_id") != state.paper_id
            or after.get("version") != event["next_version"]
        ):
            plan.conflicts.append(_conflict(event, "after_mismatch", virtual))
            continue
        dependency = _dependency_problem(event, state, seen_patch_events)
        if dependency is not None:
            plan.conflicts.append(_conflict(event, "dependency_missing", virtual, dependency))
            continue

        virtual[reaction_id] = after
        seen_patch_events[event_id] = event
        plan.applicable.append(event)

    plan.local_versions = {
        reaction_id: reaction.get("version") for reaction_id, reaction in state.reactions.items()
    }
    return plan


def _dependency_problem(
    event: dict[str, Any],
    state: Any,
    seen_patch_events: dict[str, dict[str, Any]],
) -> str | None:
    operation = event.get("operation") or {}
    if operation.get("kind") != "undo":
        return None
    target = operation.get("target_event_id")
    if not isinstance(target, str):
        return "undo carries no target_event_id"
    if target in state.events or target in seen_patch_events:
        return None
    return f"undo target {target!r} is neither applied locally nor earlier in this patch"


def preview_patch(workspace: Any, patch: dict[str, Any], *, project_id: str, paper_id: str) -> dict[str, Any]:
    """Dry run: validate the whole patch, write nothing."""
    validated = validate_patch(patch, project_id=project_id, paper_id=paper_id)
    publication = _load_publication(workspace, validated, paper_id)
    # Preview and commit use the same committed-state snapshot discipline. A
    # concurrent review cannot change a version halfway through the dry run.
    with workspace.lock:
        state = workspace._state_locked(project_id, paper_id)  # noqa: SLF001
        plan = plan_patch(state, validated, publication)
        result = plan.as_dict()
        result["committed"] = False
        result["current_seq"] = state.seq
        return result


def apply_patch(
    workspace: Any,
    patch: dict[str, Any],
    *,
    project_id: str,
    paper_id: str,
) -> dict[str, Any]:
    """Validate the whole patch and commit it as one ``apply_patch`` journal line.

    Raises :class:`PatchConflict` (a :class:`PublicationError`) when any event
    conflicts; the journal and projection are then untouched.
    """
    validated = validate_patch(patch, project_id=project_id, paper_id=paper_id)
    publication = _load_publication(workspace, validated, paper_id)
    ref = {"project_id": project_id, "paper_id": paper_id}
    holder: dict[str, Any] = {}

    def builder(state: Any) -> dict[str, Any]:
        plan = plan_patch(state, validated, publication)
        holder["plan"] = plan
        if plan.conflicts:
            raise PatchConflict(plan)
        result = {
            "patch_id": validated["patch_id"],
            "committed_event_ids": [event["event_id"] for event in plan.applicable],
            "duplicate_event_ids": list(plan.duplicates),
            "seq": state.seq,
        }
        holder["result"] = result
        if not plan.applicable:
            # Every event is already applied: no new journal line (TASKBOOK:
            # 「完整重复导入返回已处理」) and therefore no live event either.
            raise TransactionNoop(result)
        return {
            "kind": "apply_patch",
            "patch_id": validated["patch_id"],
            "events": copy.deepcopy(plan.applicable),
        }

    outcome = append_guarded(workspace, ref, builder)
    plan: PatchPlan = holder["plan"]
    result = holder.get("result") or outcome.result
    if result is None:  # pragma: no cover - defensive
        raise PublicationError("patch_conflict", "the patch produced no result")
    result = dict(result)
    result["seq"] = outcome.line["seq"] if outcome.line is not None else plan_result_seq(outcome, result)
    result["publication_id"] = validated["publication_id"]
    result["created"] = outcome.created
    result["duplicate_count"] = len(plan.duplicates)
    result["committed_count"] = len(result["committed_event_ids"])
    result["local_versions"] = {
        reaction_id: reaction.get("version")
        for reaction_id, reaction in outcome.state.reactions.items()
    }
    result["paper_snapshot_sha256"] = plan.baseline.get("publication_snapshot_sha256")
    return result


def plan_result_seq(outcome: Any, result: dict[str, Any]) -> int:
    """The ``seq`` of an all-duplicate import is the unchanged paper seq."""
    seq = result.get("seq")
    return seq if isinstance(seq, int) and seq >= 1 else outcome.state.seq
