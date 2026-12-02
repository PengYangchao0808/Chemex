"""``POST /api/v2/chem/render`` — RenderRequest -> RenderResult, alignment included.

W1-A mounted a native-only handler and answered ``501 unsupported`` for
``alignment != null``; this module owns the real endpoint. ``register_depiction_routes``
removes any previously registered ``POST .../chem/render`` route before adding
this one, so the Lead's integration is a single call regardless of ordering
inside ``chemex_local.api.routes.register_routes``.

Template selection needs the paper's templates and the reaction's
``scope_label``/role; both are read from the workspace projection, never from
the request body (the frozen ``RenderRequest`` carries no such fields).
"""

from __future__ import annotations

from typing import Any

from fastapi import FastAPI

from ..api.errors import ok
from ..review.errors import ReviewError
from .align import AlignResult, align_to_template
from .molblocks import (
    DepictionError,
    mol_from_molblock,
    normalise_depiction,
    prepare_depiction,
)
from .render import render_native, validate_dimensions

__all__ = [
    "API_PREFIX",
    "RENDER_PATH",
    "register_depiction_routes",
    "render_result",
    "validate_render_request",
]

API_PREFIX = "/api/v2"
RENDER_PATH = f"{API_PREFIX}/chem/render"


def validate_render_request(body: Any) -> dict[str, Any]:
    """Validate a wire ``RenderRequest``; raise ``ReviewError`` (400) when malformed."""
    if not isinstance(body, dict):
        raise ReviewError("invalid_payload", "RenderRequest must be an object")
    project_id = body.get("project_id")
    paper_id = body.get("paper_id")
    for name, value in (("project_id", project_id), ("paper_id", paper_id)):
        if not isinstance(value, str) or not value.strip():
            raise ReviewError("invalid_payload", f"RenderRequest.{name} is required")
    structure = body.get("structure")
    if not isinstance(structure, dict):
        raise ReviewError("invalid_payload", "RenderRequest.structure is required")
    try:
        depiction = normalise_depiction(structure.get("depiction"))
        width, height = validate_dimensions(body.get("width"), body.get("height"))
    except DepictionError as error:
        raise ReviewError("invalid_payload", str(error)) from None
    alignment = body.get("alignment")
    if alignment is not None:
        if not isinstance(alignment, dict):
            raise ReviewError("invalid_payload", "RenderRequest.alignment must be an object or null")
        template_id = alignment.get("template_id")
        revision = alignment.get("template_revision")
        if not isinstance(template_id, str) or not template_id.strip():
            raise ReviewError("invalid_payload", "RenderRequest.alignment.template_id is required")
        if isinstance(revision, bool) or not isinstance(revision, int) or revision < 0:
            raise ReviewError(
                "invalid_payload", "RenderRequest.alignment.template_revision must be a non-negative integer"
            )
        alignment = {"template_id": template_id, "template_revision": revision}
    return {
        "project_id": project_id,
        "paper_id": paper_id,
        "structure": structure,
        "alignment": alignment,
        "width": width,
        "height": height,
        "depiction": depiction,
    }


def _match_participant(
    state: Any, structure: dict[str, Any]
) -> tuple[str | None, str | None]:
    """Find the reaction/participant this structure belongs to (scope/role)."""
    smiles = structure.get("canonical_smiles")
    block = structure.get("molblock_v3000")
    reactions = getattr(state, "reactions", None) or {}
    keys = sorted(reactions) if isinstance(reactions, dict) else []
    for reaction_id in keys:
        reaction = reactions[reaction_id]
        if not isinstance(reaction, dict):
            continue
        for bucket in ("reactants", "reagents", "products"):
            for participant in reaction.get(bucket) or []:
                if not isinstance(participant, dict):
                    continue
                value = (participant.get("structure") or {}).get("value") or {}
                if not isinstance(value, dict):
                    continue
                if isinstance(smiles, str) and smiles.strip() and value.get("canonical_smiles") == smiles:
                    return reaction.get("scope_label"), participant.get("role")
                if isinstance(block, str) and block.strip() and value.get("molblock_v3000") == block:
                    return reaction.get("scope_label"), participant.get("role")
    return None, None


def _template_context(
    workspace: Any, request: dict[str, Any]
) -> tuple[list[dict[str, Any]], str | None, str | None]:
    if workspace is None:
        return [], None, None
    ref = {"project_id": request["project_id"], "paper_id": request["paper_id"]}
    try:
        state = workspace.paper_state(ref)
    except Exception:  # noqa: BLE001 - an unreadable paper means "no templates", not a 500
        return [], None, None
    paper = getattr(state, "paper", None)
    templates = paper.get("templates") if isinstance(paper, dict) else None
    if not isinstance(templates, list):
        templates = []
    scope_label, role = _match_participant(state, request["structure"])
    return templates, scope_label, role


def _draw_alignment(result: AlignResult, request: dict[str, Any]) -> str:
    """Render the aligned structure when there is one, else the native depiction."""
    mol = mol_from_molblock(result.aligned_molblock_v3000 or "")
    if mol is None:
        try:
            mol = prepare_depiction(request["structure"])["mol"]
        except DepictionError as error:
            raise ReviewError("invalid_payload", str(error)) from None
    from .render import _renderer  # local import: RDKit load is the expensive part

    data_attrs: dict[str, Any] = {
        "chemex": "depiction",
        "basis": result.depiction.get("basis", "native"),
        "alignment": result.alignment,
    }
    if result.template_id is not None:
        data_attrs["template-id"] = result.template_id
        data_attrs["template-revision"] = result.template_revision
    return _renderer().mol_svg(
        mol,
        width=request["width"],
        height=request["height"],
        kind="molecule",
        data_attrs=data_attrs,
    )


def render_result(body: Any, workspace: Any = None) -> dict[str, Any]:
    """Full ``RenderRequest -> RenderResult`` pipeline (also used directly by tests)."""
    request = validate_render_request(body)
    if request["alignment"] is None:
        rendered = render_native(request)
        # ``render_native`` also returns the coordinate provenance for callers that
        # need it; the wire shape is frozen to RenderResult's four members.
        return {
            "svg": rendered["svg"],
            "depiction": rendered["depiction"],
            "alignment": rendered["alignment"],
            "matched_atoms": rendered["matched_atoms"],
        }
    templates, scope_label, role = _template_context(workspace, request)
    alignment = request["alignment"]
    result = align_to_template(
        request["structure"],
        templates,
        template_id=alignment["template_id"],
        template_revision=alignment["template_revision"],
        scope_label=scope_label,
        role=role,
    )
    svg = _draw_alignment(result, request)
    return {
        "svg": svg,
        "depiction": result.depiction,
        "alignment": result.alignment,
        "matched_atoms": [[int(a), int(b)] for a, b in result.matched_atoms],
    }


def _drop_existing_render_routes(app: FastAPI) -> None:
    """Let this module own the endpoint even if W1-A's 501 stub was mounted first."""
    kept = []
    for route in app.router.routes:
        path = getattr(route, "path", None)
        methods = getattr(route, "methods", None) or set()
        if path == RENDER_PATH and "POST" in methods:
            continue
        kept.append(route)
    app.router.routes[:] = kept


def _move_before_web_mount(app: FastAPI) -> None:
    """Keep the API reachable when ``app.mount("/", StaticFiles(...))`` comes last.

    ``register_depiction_routes`` may be called after ``create_app`` has mounted
    the built workbench at ``/``; a route appended behind that mount would never
    see a POST (Starlette answers 405), so the handler is inserted in front.
    """
    from starlette.routing import Mount

    routes = app.router.routes
    if not routes:
        return
    created = routes[-1]
    insert_at = len(routes) - 1
    for index, route in enumerate(routes[:-1]):
        if isinstance(route, Mount):
            insert_at = index
            break
    if insert_at < len(routes) - 1:
        routes.remove(created)
        routes.insert(insert_at, created)


def register_depiction_routes(app: FastAPI, workspace: Any = None) -> None:
    """Mount ``POST /api/v2/chem/render`` (native + template alignment)."""
    from ..api.routes import resolve_workspace  # local import avoids an import cycle

    _drop_existing_render_routes(app)

    @app.post(RENDER_PATH)
    async def chem_render(body: dict[str, Any]) -> Any:
        try:
            return ok(render_result(body, resolve_workspace(app, workspace)))
        except DepictionError as error:
            raise ReviewError("invalid_payload", str(error)) from None

    _move_before_web_mount(app)
