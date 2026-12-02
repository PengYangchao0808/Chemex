"""``/api/v2`` route registration and the catalog endpoints.

``register_routes(app, ws=None)`` is the single integration point
``chemex_local.app._register_workspace_layer`` calls. It resolves the workspace
from ``app.state`` when not given, installs the envelope error handlers, and
registers the catalog, review and content routers.

Success bodies are ``{ok:true,value}`` and errors are the five-field envelope;
paging cursors are opaque (``api.paging``).
"""

from __future__ import annotations

from typing import Any

from fastapi import FastAPI, Request

from ..review.claims import ClaimStore
from ..review.errors import ReviewError
from ..workspace import Workspace, open_workspace, status_counts
from ..workspace.paths import PathEscapeError, safe_segment
from .errors import failure, install_error_handlers, ok
from .live import LiveHub
from .paging import paginate, parse_limit, parse_query

__all__ = ["API_PREFIX", "register_routes", "resolve_workspace", "session_actor"]

API_PREFIX = "/api/v2"

#: Fallback reviewer identity when the app has no injected one. Mirrors
#: ``chemex_local.app.LOCAL_ACTOR``; the import is lazy to avoid a cycle.
_FALLBACK_ACTOR = {"actor_id": "local-dev", "display_name": "Local Reviewer"}


def session_actor(request) -> dict[str, str]:
    """The acting subject for this request.

    Local mode is single-user: the app carries the identity (``app.state.actor``,
    injected by the host / tests), otherwise the local reviewer is used. The
    public deployment injects a Cloudflare Access JWT in the same slot, so the
    review layer never trusts a body-supplied actor.
    """
    actor = getattr(request.app.state, "actor", None)
    if isinstance(actor, dict) and actor.get("actor_id"):
        return {"actor_id": actor["actor_id"], "display_name": actor.get("display_name") or actor["actor_id"]}
    try:  # pragma: no cover - app.py is always importable in practice
        from ..app import LOCAL_ACTOR

        return dict(LOCAL_ACTOR)
    except Exception:  # pragma: no cover - defensive
        return dict(_FALLBACK_ACTOR)

_PAPER_QUERY = ("cursor", "limit", "query", "year", "journal", "corresponding_author", "status")
_REACTION_QUERY = ("cursor", "limit", "status", "abnormal_only", "scope_label")
_PAGE_QUERY = ("cursor", "limit")


def resolve_workspace(app: FastAPI, ws: Workspace | None = None) -> Workspace | None:
    """Workspace for this app: explicit argument, then ``app.state``."""
    if ws is not None:
        return ws
    existing = getattr(app.state, "chemex_workspace", None)
    if existing is not None:
        return existing
    root = getattr(app.state, "workspace", None)
    if root is None:
        return None
    opener = getattr(app.state, "workspace_opener", None) or open_workspace
    return opener(root)


def _ref(project_id: str, paper_id: str) -> dict[str, str]:
    try:
        return {
            "project_id": safe_segment(project_id, kind="project_id"),
            "paper_id": safe_segment(paper_id, kind="paper_id"),
        }
    except PathEscapeError as error:
        raise ReviewError("invalid_payload", str(error)) from None


def _require_project(workspace: Workspace, project_id: str) -> dict[str, Any]:
    project = workspace.read_project(project_id)
    if project is None:
        raise ReviewError("not_found", f"project {project_id!r} does not exist")
    return project


def _require_paper(workspace: Workspace, ref: dict[str, str]) -> dict[str, Any]:
    paper = workspace.paper_state(ref).paper
    if paper is None:
        raise ReviewError("not_found", f"paper {ref['paper_id']!r} does not exist")
    return paper


def resolve_reaction_id(state, raw: str) -> str:
    """Find the canonical reaction id for a path segment.

    A canonical id contains percent escapes (``B02%2Dp05%2Dr1``), and a URL path
    is percent-decoded by the server before routing — once, or twice depending on
    the transport. Rather than depend on how many times it happened, accept the
    exact canonical spelling first and then re-encode the five segments, which is
    injective and therefore cannot pick a different reaction.
    """
    from ..workspace import encode_reaction_id

    if raw in state.reactions:
        return raw
    segments = raw.split(".")
    if len(segments) == 5 and segments[0] == "rx":
        candidate = encode_reaction_id(
            dict(zip(("project_id", "paper_id", "run_id", "experiment_id"), segments[1:]))
        )
        if candidate in state.reactions:
            return candidate
    raise ReviewError("not_found", f"reaction {raw!r} does not exist")


def _project_counts(workspace: Workspace, project_id: str) -> dict[str, int]:
    papers = workspace.list_papers(project_id)
    totals = {"papers": len(papers), "reactions": 0, "pending": 0, "verified": 0, "flagged": 0, "rejected": 0}
    for paper in papers:
        state = workspace.paper_state({"project_id": project_id, "paper_id": paper["paper_id"]})
        counts = status_counts(list(state.reactions.values()))
        for key in ("reactions", "pending", "verified", "flagged", "rejected"):
            totals[key] += counts[key]
    return totals


def _paper_counts(workspace: Workspace, ref: dict[str, str]) -> dict[str, int]:
    counts = status_counts(list(workspace.paper_state(ref).reactions.values()))
    counts["papers"] = 1 if workspace.paper_state(ref).paper is not None else 0
    return counts


def _is_abnormal(reaction: dict[str, Any]) -> bool:
    if reaction.get("status") in ("flagged", "rejected"):
        return True
    return any(flag.get("severity") in ("warning", "error") for flag in reaction.get("auto_flags") or [])


def _scope_labels(workspace: Workspace, ref: dict[str, str]) -> dict[str, str]:
    paper = workspace.paper_state(ref).paper or {}
    return {template["template_id"]: template.get("scope_label") for template in paper.get("templates") or []}


def register_routes(app: FastAPI, ws: Workspace | None = None) -> None:
    """Register every local ``/api/v2`` route (idempotent per app)."""
    workspace = resolve_workspace(app, ws)
    app.state.chemex_workspace = workspace
    # Install the envelope handlers even without a workspace: a misconfigured
    # service must still answer `{ok:false,error:{...}}`, never a bare 404 body.
    install_error_handlers(app)

    # W2-D: OCSR registers before the workspace check because the multipart
    # "paste an image" entry needs no workspace at all; only the crop-box entry
    # resolves one, and it degrades to a structured error when there is none.
    from ..ocsr import register_ocsr_routes

    register_ocsr_routes(app, workspace)

    # W2-C: clipboard text parsing plus the Windows native bridge. Stateless and
    # process-local, so it also registers before the workspace check.
    from ..clipboard.routes import register_clipboard_routes

    register_clipboard_routes(app, workspace)

    if workspace is None:
        app.state.features["workspace"] = False
        app.state.features["workspace_reason"] = (
            "no workspace root configured: pass create_app(workspace=...) or set CHEMEX_WORKSPACE"
        )
        return

    app.state.features["workspace"] = True
    app.state.features["workspace_reason"] = None
    app.state.chemex_claims = ClaimStore()
    app.state.chemex_live = LiveHub(workspace)

    _register_catalog(app, workspace)
    from .content_routes import register_content_routes

    register_content_routes(app, workspace)
    from .review_routes import register_review_routes

    register_review_routes(app, workspace)

    # W2-A: real depiction (native render + template alignment + pose). The stub
    # POST /chem/render in content_routes answered 501 for alignment requests;
    # register_depiction_routes replaces that path, so it must run last and
    # before the SPA mount.
    from ..depiction.routes import register_depiction_routes

    register_depiction_routes(app, workspace)


def _register_catalog(app: FastAPI, workspace: Workspace) -> None:
    @app.get(f"{API_PREFIX}/projects")
    async def list_projects(request: Request, cursor: str | None = None, limit: str | None = None):
        parse_query(dict(request.query_params), _PAGE_QUERY)
        projects = [
            {**project, "counts": _project_counts(workspace, project["project_id"])}
            for project in workspace.list_projects()
        ]
        return ok(paginate(projects, cursor, parse_limit(limit)))

    @app.post(f"{API_PREFIX}/projects", status_code=201)
    async def create_project(body: dict[str, Any]):
        project_id = body.get("project_id")
        if not isinstance(project_id, str) or not project_id:
            return failure("invalid_payload", "project_id is required")
        try:
            safe_segment(project_id, kind="project_id")
        except PathEscapeError as error:
            return failure("invalid_payload", str(error))
        title = body.get("title")
        description = body.get("description")
        if not isinstance(title, str) or not title:
            return failure("invalid_payload", "title is required")
        if description is not None and not isinstance(description, str):
            return failure("invalid_payload", "description must be a string")
        existing = workspace.read_project(project_id)
        if existing is not None:
            # Idempotent create: the first definition wins, nothing is overwritten.
            return ok(existing)
        project = workspace.ensure_project(project_id, title=title, description=description or "")
        return ok(project, status_code=201)

    @app.get(f"{API_PREFIX}/projects/{{project_id}}/papers")
    async def list_papers(
        project_id: str,
        request: Request,
        cursor: str | None = None,
        limit: str | None = None,
        query: str | None = None,
        year: int | None = None,
        journal: str | None = None,
        corresponding_author: str | None = None,
        status: str | None = None,
    ):
        parse_query(dict(request.query_params), _PAPER_QUERY)
        project_id = safe_segment(project_id, kind="project_id")
        _require_project(workspace, project_id)
        papers = workspace.list_papers(project_id)
        if query:
            needle = query.lower()
            papers = [
                paper
                for paper in papers
                if needle in (paper.get("title") or "").lower()
                or needle in (paper.get("doi") or "").lower()
                or needle in paper["paper_id"].lower()
            ]
        if year is not None:
            papers = [paper for paper in papers if paper.get("year") == year]
        if journal:
            papers = [paper for paper in papers if (paper.get("journal") or "") == journal]
        if corresponding_author:
            papers = [
                paper
                for paper in papers
                if corresponding_author in (paper.get("corresponding_authors") or [])
            ]
        items = []
        for paper in papers:
            ref = {"project_id": project_id, "paper_id": paper["paper_id"]}
            counts = _paper_counts(workspace, ref)
            if status is not None and counts.get(status, 0) == 0:
                continue
            items.append({**paper, "counts": counts})
        return ok(paginate(items, cursor, parse_limit(limit)))

    @app.get(f"{API_PREFIX}/projects/{{project_id}}/papers/{{paper_id}}")
    async def get_paper(project_id: str, paper_id: str):
        ref = _ref(project_id, paper_id)
        return ok(_require_paper(workspace, ref))

    @app.get(f"{API_PREFIX}/projects/{{project_id}}/papers/{{paper_id}}/reactions")
    async def list_reactions(
        project_id: str,
        paper_id: str,
        request: Request,
        cursor: str | None = None,
        limit: str | None = None,
        status: str | None = None,
        abnormal_only: bool = False,
        scope_label: str | None = None,
    ):
        parse_query(dict(request.query_params), _REACTION_QUERY)
        ref = _ref(project_id, paper_id)
        state = workspace.paper_state(ref)
        if state.paper is None:
            raise ReviewError("not_found", f"paper {ref['paper_id']!r} does not exist")
        reactions = list(state.reactions.values())
        if status is not None:
            reactions = [reaction for reaction in reactions if reaction.get("status") == status]
        if abnormal_only:
            reactions = [reaction for reaction in reactions if _is_abnormal(reaction)]
        if scope_label is not None:
            labels = _scope_labels(workspace, ref)
            reactions = [
                reaction
                for reaction in reactions
                if labels.get(reaction.get("template_ref")) == scope_label
            ]
        return ok(paginate(reactions, cursor, parse_limit(limit)))

    @app.get(f"{API_PREFIX}/projects/{{project_id}}/papers/{{paper_id}}/reactions/{{reaction_id}}")
    async def get_reaction(project_id: str, paper_id: str, reaction_id: str):
        ref = _ref(project_id, paper_id)
        state = workspace.paper_state(ref)
        canonical = resolve_reaction_id(state, reaction_id)
        return ok(
            {
                "reaction": state.reactions[canonical],
                "proposals": list(state.proposals.values()),
                "seq": state.seq,
            }
        )
