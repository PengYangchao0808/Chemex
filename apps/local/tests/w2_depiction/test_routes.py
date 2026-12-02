"""Gate: /api/v2/chem/render serves RenderResult, alignment included (no 501 left)."""

from __future__ import annotations

from fastapi import FastAPI
from fastapi.testclient import TestClient

from chemex_local.api.errors import install_error_handlers
from chemex_local.depiction.routes import RENDER_PATH, register_depiction_routes

TEMPLATE_SMILES = "O=C(O)c1ccc(Cl)cc1"
TARGET_SMILES = "COC(=O)c1ccc(Cl)cc1"


def _body(structure, *, alignment=None, width=320, height=240):
    return {
        "project_id": "proj-1",
        "paper_id": "paper-1",
        "structure": structure,
        "alignment": alignment,
        "width": width,
        "height": height,
    }


def test_native_render_endpoint_returns_envelope(make_client, make_structure) -> None:
    client = make_client(None)
    response = client.post(RENDER_PATH, json=_body(make_structure(TARGET_SMILES)))
    assert response.status_code == 200
    payload = response.json()
    assert payload["ok"] is True
    value = payload["value"]
    assert value["svg"].startswith("<svg")
    assert value["alignment"] == "native"
    assert value["matched_atoms"] == []
    assert set(value) == {"svg", "depiction", "alignment", "matched_atoms"}


def test_alignment_endpoint_no_longer_returns_501(make_client, make_reaction_state, make_template) -> None:
    template = make_template(TEMPLATE_SMILES)
    workspace = make_reaction_state(TARGET_SMILES, templates=[template])
    client = make_client(workspace)
    response = client.post(
        RENDER_PATH,
        json=_body(
            workspace.paper_state({}) .reactions["rxn-1"]["reactants"][0]["structure"]["value"],
            alignment={"template_id": template["template_id"], "template_revision": template["revision"]},
        ),
    )
    assert response.status_code == 200
    value = response.json()["value"]
    assert value["alignment"] == "aligned"
    assert value["depiction"]["basis"] == "template"
    assert value["depiction"]["template_id"] == template["template_id"]
    assert len(value["matched_atoms"]) >= 4
    assert value["svg"].startswith("<svg")
    assert 'data-alignment="aligned"' in value["svg"]


def test_unknown_template_returns_no_match_instead_of_error(make_client, make_reaction_state, make_template) -> None:
    workspace = make_reaction_state(TARGET_SMILES, templates=[make_template(TEMPLATE_SMILES)])
    client = make_client(workspace)
    structure = workspace.paper_state({}).reactions["rxn-1"]["reactants"][0]["structure"]["value"]
    response = client.post(
        RENDER_PATH,
        json=_body(structure, alignment={"template_id": "missing", "template_revision": 9}),
    )
    assert response.status_code == 200
    value = response.json()["value"]
    assert value["alignment"] == "no_match"
    assert value["depiction"]["basis"] == "native"
    assert value["svg"].startswith("<svg")


def test_alignment_without_workspace_is_a_no_match_not_a_500(make_client, make_structure) -> None:
    client = make_client(None)
    response = client.post(
        RENDER_PATH,
        json=_body(
            make_structure(TARGET_SMILES),
            alignment={"template_id": "tpl-1", "template_revision": 1},
        ),
    )
    assert response.status_code == 200
    assert response.json()["value"]["alignment"] == "no_match"


def test_invalid_payload_uses_the_error_envelope(make_client, make_structure) -> None:
    client = make_client(None)
    response = client.post(RENDER_PATH, json=_body(make_structure("CCO"), width=10))
    assert response.status_code == 400
    payload = response.json()
    assert payload["ok"] is False
    assert payload["error"]["code"] == "invalid_payload"


def test_alignment_revision_must_be_an_integer(make_client, make_structure) -> None:
    client = make_client(None)
    response = client.post(
        RENDER_PATH,
        json=_body(make_structure("CCO"), alignment={"template_id": "t", "template_revision": "1"}),
    )
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "invalid_payload"


def test_our_route_replaces_a_previously_mounted_stub(make_structure) -> None:
    """W1-A's 501 handler must not shadow this one, whichever mounts first."""
    from chemex_local.depiction.routes import render_result

    app = FastAPI()
    install_error_handlers(app)

    @app.post(RENDER_PATH)
    async def old_stub():  # pragma: no cover - replaced before any request
        return {"ok": True, "value": {"alignment": "native", "svg": "<svg>stub</svg>",
                                      "depiction": {}, "matched_atoms": []}}

    register_depiction_routes(app, None)
    paths = [route.path for route in app.router.routes if getattr(route, "path", None) == RENDER_PATH]
    assert paths == [RENDER_PATH], "exactly one POST handler for the render path"

    client = TestClient(app)
    response = client.post(RENDER_PATH, json=_body(make_structure("CCO")))
    value = response.json()["value"]
    assert value["svg"] != "<svg>stub</svg>"
    # Direct call proves the replacement serves the real pipeline.
    direct = render_result(_body(make_structure("CCO")), None)
    assert direct["alignment"] == "native"


def test_mounted_on_the_real_app_replaces_the_w1a_501_stub(tmp_path, make_structure) -> None:
    """The Lead's one-line integration must retire W1-A's ``501 unsupported``."""
    import shutil

    from chemex_local.app import create_app

    root = tmp_path / "ws"
    try:
        app = create_app(root)
        register_depiction_routes(app)  # workspace comes from app.state
        client = TestClient(app)
        native = client.post(RENDER_PATH, json=_body(make_structure("CCO")))
        assert native.status_code == 200
        assert native.json()["value"]["alignment"] == "native"
        aligned = client.post(
            RENDER_PATH,
            json=_body(
                make_structure(TARGET_SMILES),
                alignment={"template_id": "tpl-absent", "template_revision": 1},
            ),
        )
        assert aligned.status_code == 200, "alignment must no longer answer 501"
        assert aligned.json()["value"]["alignment"] == "no_match"
    finally:
        shutil.rmtree(tmp_path, ignore_errors=True)
