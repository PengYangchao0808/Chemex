"""A storage stub for the cloud side of the publication bridge (W3-C).

**This is a stub, not W3-A's implementation.** ``apps/cloud/src/**`` (W3-A) owns
the real Cloudflare Worker + SQLite Durable Object; it was not available when
W3-C landed, so this module models the same observable state machine so the
``publish → 两人审核 → 导出补丁 → 本地回流`` chain can be exercised end to end
without network access or Cloudflare credentials:

* publications are invisible until ``commit`` succeeds;
* assets are content-addressed and rejected when the digest does not match;
* a review needs a claim on the paper, CAS-checks ``expected_version`` and is
  idempotent per ``(actor, client_op_id)``;
* ``export_patch`` emits a v2 ``Patch`` bound to the published snapshot digest.

When W3-A's DO lands, ``publication.publish.PublicationClient`` is the only
interface a real client must implement: ``put_asset`` + ``commit``. The review
and patch-export calls here are test-support only.
"""

from __future__ import annotations

import copy
import hashlib
import json
from dataclasses import dataclass, field
from typing import Any

from ..workspace.hashing import canonical_json, sha256_hex, utc_now
from .errors import PublicationError
from .manifest import load_schema


class StubCloudError(RuntimeError):
    """A stub-side rejection (mirrors the cloud's 4xx/5xx answers)."""

    def __init__(self, code: str, message: str, **details: Any) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details


@dataclass
class _Publication:
    publication_id: str
    commit: dict[str, Any] | None = None
    committed_at: str | None = None
    media: dict[str, str] = field(default_factory=dict)  # media_id -> sha256
    blobs: dict[str, bytes] = field(default_factory=dict)  # sha256 -> payload
    reactions: dict[str, dict[str, dict[str, Any]]] = field(default_factory=dict)  # paper -> rid -> reaction
    events: dict[str, list[dict[str, Any]]] = field(default_factory=dict)  # paper -> ordered events
    seen_ops: dict[tuple[str, str], dict[str, Any]] = field(default_factory=dict)


@dataclass
class Claim:
    claim_id: str
    actor_id: str
    paper_id: str


class StubCloud:
    """In-memory DO-equivalent used by the round-trip gate and the release CLI."""

    def __init__(self, *, now: Any = None) -> None:
        self._publications: dict[str, _Publication] = {}
        self._claims: dict[tuple[str, str], Claim] = {}
        self._now = now or utc_now
        #: media ids (or -1-based upload indexes) the next ``put_asset`` must fail on
        self.fail_asset_ids: set[str] = set()
        self.fail_asset_at: int | None = None
        self.upload_attempts = 0

    # -- publish -----------------------------------------------------------
    def _get(self, publication_id: str) -> _Publication:
        publication = self._publications.get(publication_id)
        if publication is None:
            publication = _Publication(publication_id=publication_id)
            self._publications[publication_id] = publication
        return publication

    def put_asset(
        self, publication_id: str, media_id: str, digest: str, payload: bytes
    ) -> dict[str, Any]:
        index = self.upload_attempts
        self.upload_attempts += 1
        if media_id in self.fail_asset_ids or index == self.fail_asset_at:
            raise StubCloudError("storage_unavailable", f"stub refused asset {media_id}")
        actual = hashlib.sha256(payload).hexdigest()
        if actual != digest:
            raise StubCloudError(
                "checksum_mismatch",
                f"asset {media_id} declares {digest} but hashes to {actual}",
            )
        publication = self._get(publication_id)
        publication.media[media_id] = actual
        publication.blobs[actual] = payload
        return {"media_id": media_id, "sha256": actual, "bytes": len(payload)}

    def commit(self, publication_id: str, commit: dict[str, Any]) -> dict[str, Any]:
        # A publication without media is legitimate (e.g. a workbook-only paper),
        # so the record is created here as well as in ``put_asset``.
        publication = self._get(publication_id)
        if commit.get("publication_id") != publication_id:
            raise StubCloudError("invalid_payload", "commit publication_id does not match the route")
        self._validate("api.publish-commit", commit, "PublishCommit")
        missing: list[str] = []
        reactions: dict[str, dict[str, dict[str, Any]]] = {}
        for entry in commit.get("papers") or []:
            paper = entry["paper"]
            paper_id = paper["paper_id"]
            # W3-A's DO refuses a commit whose digest is not sha256(JCS(paper));
            # the stub enforces the same rule so a passing chain is a real one.
            expected = sha256_hex(canonical_json(paper))
            if entry["paper_snapshot_sha256"] != expected:
                raise StubCloudError(
                    "invalid_payload",
                    f"papers[{paper_id}].paper_snapshot_sha256 is not sha256(canonicalJson(paper))",
                    expected=expected,
                    actual=entry["paper_snapshot_sha256"],
                )
            for media_id in entry.get("media_ids") or []:
                if media_id not in publication.media:
                    missing.append(media_id)
            referenced = _referenced_media(paper, entry["reactions"])
            declared = list(entry.get("media_ids") or [])
            if len(set(declared)) != len(declared):
                raise StubCloudError("invalid_payload", "a media_id is declared twice")
            for media_id in declared:
                if media_id not in referenced:
                    raise StubCloudError(
                        "invalid_payload",
                        f"media_id {media_id!r} is not referenced by the paper snapshot",
                    )
            undeclared = sorted(set(referenced) - set(declared))
            if undeclared:
                raise StubCloudError(
                    "invalid_payload",
                    f"referenced media_id(s) missing from media_ids: {undeclared}",
                )
            reactions[paper_id] = {
                reaction["reaction_id"]: copy.deepcopy(reaction) for reaction in entry["reactions"]
            }
        if missing:
            raise StubCloudError(
                "asset_missing", "the commit references media that were not uploaded", media_ids=missing
            )
        publication.commit = copy.deepcopy(commit)
        publication.committed_at = self._now()
        publication.reactions = reactions
        publication.events = {paper_id: [] for paper_id in reactions}
        return {
            "publication_id": publication_id,
            "committed_at": publication.committed_at,
            "paper_count": len(reactions),
            "asset_count": len(publication.media),
        }

    # -- reads -------------------------------------------------------------
    def list_publications(self) -> list[dict[str, Any]]:
        """Only committed publications are readable (TASKBOOK §3.3)."""
        published: list[dict[str, Any]] = []
        for item in sorted(self._publications.values(), key=lambda entry: entry.publication_id):
            if item.committed_at is None or item.commit is None:
                continue
            published.append(
                {
                    "publication_id": item.publication_id,
                    "committed_at": item.committed_at,
                    "papers": sorted(
                        entry["paper"]["paper_id"] for entry in item.commit.get("papers") or []
                    ),
                    "asset_count": len(item.media),
                }
            )
        return published

    def asset_bytes(self, digest: str) -> bytes | None:
        for publication in self._publications.values():
            if digest in publication.blobs:
                return publication.blobs[digest]
        return None

    def publication(self, publication_id: str) -> dict[str, Any]:
        publication = self._publications.get(publication_id)
        if publication is None or publication.committed_at is None:
            raise StubCloudError("publication_unknown", f"{publication_id} is not committed")
        return publication.commit or {}

    def reaction(self, publication_id: str, paper_id: str, reaction_id: str) -> dict[str, Any]:
        publication = self._publications.get(publication_id)
        if publication is None or publication.committed_at is None:
            raise StubCloudError("publication_unknown", f"{publication_id} is not committed")
        return publication.reactions[paper_id][reaction_id]

    # -- claims ------------------------------------------------------------
    def acquire_claim(self, publication_id: str, paper_id: str, actor: dict[str, str]) -> Claim:
        self.publication(publication_id)
        key = (publication_id, paper_id)
        holder = self._claims.get(key)
        if holder is not None and holder.actor_id != actor["actor_id"]:
            raise StubCloudError("claim_held", f"{paper_id} is claimed by {holder.actor_id}")
        claim = Claim(
            claim_id=holder.claim_id if holder else f"clm_{paper_id}_{actor['actor_id']}",
            actor_id=actor["actor_id"],
            paper_id=paper_id,
        )
        self._claims[key] = claim
        return claim

    def release_claim(self, publication_id: str, paper_id: str, claim_id: str) -> None:
        key = (publication_id, paper_id)
        holder = self._claims.get(key)
        if holder is not None and holder.claim_id != claim_id:
            raise StubCloudError("claim_required", f"claim {claim_id} is not the current lease")
        self._claims.pop(key, None)

    # -- reviews -----------------------------------------------------------
    def submit_review(
        self,
        publication_id: str,
        paper_id: str,
        *,
        actor: dict[str, str],
        command: dict[str, Any],
        expected_version: int,
        client_op_id: str,
    ) -> dict[str, Any]:
        publication = self._publications.get(publication_id)
        if publication is None or publication.committed_at is None:
            raise StubCloudError("publication_unknown", f"{publication_id} is not committed")
        claim = self._claims.get((publication_id, paper_id))
        if claim is None or claim.actor_id != actor["actor_id"]:
            raise StubCloudError("claim_required", f"{actor['actor_id']} does not hold the claim")
        reaction_id = command["reaction_id"]
        current = publication.reactions[paper_id].get(reaction_id)
        if current is None:
            raise StubCloudError("not_found", f"reaction {reaction_id} is not published")

        key = (actor["actor_id"], client_op_id)
        payload_sha = sha256_hex(json.dumps(command, sort_keys=True, ensure_ascii=False).encode("utf-8"))
        previous = publication.seen_ops.get(key)
        if previous is not None:
            if previous["payload_sha256"] != payload_sha:
                raise StubCloudError("client_op_conflict", "same client_op_id with a different payload")
            return {"event": copy.deepcopy(previous["event"]), "replayed": True, "seq": previous["seq"]}

        if expected_version != current["version"]:
            raise StubCloudError(
                "version_conflict",
                f"reaction {reaction_id} is at version {current['version']}, not {expected_version}",
                current_version=current["version"],
            )

        events = publication.events.setdefault(paper_id, [])
        event_id = f"evt_{paper_id}_{len(events) + 1:04d}"
        now = self._now()
        after = _apply_command(
            current,
            command,
            now=now,
            event_id=event_id,
            actor_id=actor["actor_id"],
        )
        event = {
            "project_id": current["project_id"],
            "paper_id": current["paper_id"],
            "reaction_id": reaction_id,
            "event_id": event_id,
            "client_op_id": client_op_id,
            "actor": {
                "actor_id": actor["actor_id"],
                "display_name": actor.get("display_name") or actor["actor_id"],
            },
            "created_at": self._now(),
            "base_version": current["version"],
            "next_version": after["version"],
            "baseline_sha256": _baseline_sha(current, publication.commit, paper_id),
            "operation": copy.deepcopy(command["operation"]),
            "before": copy.deepcopy(current),
            "after": after,
            "template_added": None,
        }
        self._validate("model.review-event", event, "ReviewEvent")
        publication.reactions[paper_id][reaction_id] = after
        events.append(event)
        publication.seen_ops[key] = {
            "event": copy.deepcopy(event),
            "payload_sha256": payload_sha,
            "seq": len(events),
        }
        return {"event": event, "replayed": False, "seq": len(events)}

    # -- patch export ------------------------------------------------------
    def export_patch(self, publication_id: str, paper_id: str) -> dict[str, Any]:
        publication = self._publications.get(publication_id)
        if publication is None or publication.commit is None:
            raise StubCloudError("publication_unknown", f"{publication_id} is not committed")
        entry = None
        for candidate in publication.commit["papers"]:
            if candidate["paper"]["paper_id"] == paper_id:
                entry = candidate
        if entry is None:
            raise StubCloudError("not_found", f"paper {paper_id} is not part of the publication")
        events = publication.events.get(paper_id) or []
        if not events:
            raise StubCloudError("invalid_payload", "no reviewed events to export yet")
        patch = {
            "project_id": entry["paper"]["project_id"],
            "paper_id": paper_id,
            "schema_version": "2.0.0",
            "patch_id": f"patch_{publication_id}_{paper_id}_{len(events):03d}",
            "publication_id": publication_id,
            "paper_snapshot_sha256": entry["paper_snapshot_sha256"],
            "exported_at": self._now(),
            "events": copy.deepcopy(events),
        }
        self._validate("model.patch", patch, "Patch")
        return patch

    # -- helpers -----------------------------------------------------------
    def _validate(self, schema_name: str, value: object, label: str) -> None:
        import jsonschema

        validator = jsonschema.Draft202012Validator(load_schema(f"{schema_name}.schema.json"))
        errors = sorted(validator.iter_errors(value), key=lambda error: list(error.absolute_path))
        if errors:
            first = errors[0]
            location = "/".join(str(part) for part in first.absolute_path) or "$"
            raise StubCloudError(
                "invalid_payload",
                f"{label} is not contract-valid; first at {location}: {first.message}",
            )


def _referenced_media(paper: dict[str, Any], reactions: list[dict[str, Any]]) -> dict[str, str]:
    """``media_id -> sha256`` exactly as W3-A's DO computes it.

    Only ``Source.media_id`` and ``SourceCrop.media_id`` are part of the public
    media model; a contradictory mapping is refused.
    """
    referenced: dict[str, str] = {}

    def add(media_id: Any, digest: Any, where: str) -> None:
        if media_id is None:
            return
        if not isinstance(digest, str):
            raise StubCloudError("invalid_payload", f"{where} has a media_id but no sha256")
        known = referenced.get(media_id)
        if known is not None and known != digest:
            raise StubCloudError("invalid_payload", f"media_id {media_id!r} maps to two different digests")
        referenced[media_id] = digest

    for source in paper.get("sources") or []:
        add(source.get("media_id"), source.get("sha256"), f"source {source.get('source_id')}")
    for reaction in reactions:
        for crop in reaction.get("source_crops") or []:
            add(crop.get("media_id"), crop.get("sha256"), f"source_crop {crop.get('crop_id')}")
    return referenced


def _baseline_sha(reaction: dict[str, Any], commit: dict[str, Any] | None, paper_id: str) -> str:
    legacy = reaction.get("legacy") or {}
    digest = legacy.get("baseline_sha256")
    if isinstance(digest, str) and len(digest) == 64:
        return digest
    # A reaction without a V1 baseline is bound to the published snapshot instead
    # of inventing a package digest.
    for entry in (commit or {}).get("papers") or []:
        if entry["paper"]["paper_id"] == paper_id:
            return entry["paper_snapshot_sha256"]
    raise StubCloudError("invalid_payload", "the reaction carries no baseline digest")


def _apply_command(
    reaction: dict[str, Any],
    command: dict[str, Any],
    *,
    now: str,
    event_id: str,
    actor_id: str,
) -> dict[str, Any]:
    after = copy.deepcopy(reaction)
    operation = command.get("operation") or {}
    kind = operation.get("kind")
    status = reaction.get("status")
    checks = copy.deepcopy(reaction.get("checks") or {})
    if kind == "verify":
        checks = copy.deepcopy(operation.get("checks") or {})
        if set(checks) != {"structures", "conditions", "outcomes", "provenance"}:
            raise StubCloudError("invalid_payload", "verify needs all four checks")
        status = "verified"
        tag = "other"
    elif kind == "flag":
        status = "flagged"
        tag = operation.get("tag") or "other"
    elif kind == "reject":
        status = "rejected"
        tag = operation.get("tag") or "other"
    else:
        raise StubCloudError("invalid_payload", f"the stub does not implement operation {kind!r}")
    after["version"] = reaction["version"] + 1
    after["status"] = status
    after["checks"] = checks
    after["last_decision"] = {
        "event_id": event_id,
        "actor_id": actor_id,
        "at": now,
        "tag": tag,
        "note": (operation.get("note") if isinstance(operation, dict) else None),
    }
    after["updated_at"] = now
    return after
