"""Claim, review and live-stream routes (TASKBOOK 3.3).

* ``POST R/claim`` / ``PATCH R/claim/{id}`` / ``DELETE R/claim/{id}`` — the
  120 s lease; a lease held by someone else answers ``423``;
* ``POST X/review`` — the frozen command transaction (``review.commands``);
* ``GET R/live?after_seq=n`` — WebSocket replay-then-stream with ``resync``.
"""

from __future__ import annotations

import asyncio
from typing import Any

from fastapi import FastAPI, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import JSONResponse, Response

from ..review.commands import apply_review_command
from ..review.errors import ReviewError
from ..workspace import Workspace
from .errors import ok
from .live import backlog, resync_event
from .routes import API_PREFIX, _ref, _require_paper, resolve_reaction_id, session_actor

__all__ = ["register_review_routes"]


def register_review_routes(app: FastAPI, workspace: Workspace) -> None:
    claims = app.state.chemex_claims

    @app.post(f"{API_PREFIX}/projects/{{project_id}}/papers/{{paper_id}}/claim")
    async def create_claim(project_id: str, paper_id: str, request: Request):
        ref = _ref(project_id, paper_id)
        _require_paper(workspace, ref)
        actor = session_actor(request)
        return ok(claims.acquire(ref, actor["actor_id"]))

    @app.patch(f"{API_PREFIX}/projects/{{project_id}}/papers/{{paper_id}}/claim/{{claim_id}}")
    async def renew_claim(project_id: str, paper_id: str, claim_id: str, request: Request):
        ref = _ref(project_id, paper_id)
        actor = session_actor(request)
        return ok(claims.renew(ref, claim_id, actor["actor_id"]))

    @app.delete(
        f"{API_PREFIX}/projects/{{project_id}}/papers/{{paper_id}}/claim/{{claim_id}}",
        status_code=204,
    )
    async def release_claim(
        project_id: str,
        paper_id: str,
        claim_id: str,
        request: Request,
        expires_at: str | None = None,
    ):
        ref = _ref(project_id, paper_id)
        actor = session_actor(request)
        claims.release(ref, claim_id, actor["actor_id"], expected_expires_at=expires_at)
        return Response(status_code=204)

    @app.post(
        f"{API_PREFIX}/projects/{{project_id}}/papers/{{paper_id}}"
        f"/reactions/{{reaction_id}}/review"
    )
    async def submit_review(project_id: str, paper_id: str, reaction_id: str, body: dict[str, Any], request: Request):
        ref = _ref(project_id, paper_id)
        _require_paper(workspace, ref)
        if not isinstance(body, dict):
            raise ReviewError("invalid_payload", "ReviewCommand must be a JSON object")
        canonical = resolve_reaction_id(workspace.paper_state(ref), reaction_id)
        command = {
            "project_id": ref["project_id"],
            "paper_id": ref["paper_id"],
            "reaction_id": canonical,
            "client_op_id": body.get("client_op_id"),
            "claim_id": body.get("claim_id"),
            "expected_version": body.get("expected_version"),
            "operation": body.get("operation"),
        }
        extra = set(body) - set(command)
        if extra:
            raise ReviewError("invalid_payload", f"unknown ReviewCommand fields: {sorted(extra)}")
        return ok(
            apply_review_command(
                workspace,
                command,
                claims=claims,
                actor=session_actor(request),
            )
        )

    @app.websocket(f"{API_PREFIX}/projects/{{project_id}}/papers/{{paper_id}}/live")
    async def live_stream(websocket: WebSocket, project_id: str, paper_id: str, after_seq: int = 0):
        await websocket.accept()
        try:
            ref = _ref(project_id, paper_id)
            if after_seq < 0:
                raise ReviewError("invalid_payload", "after_seq must be >= 0")
            _require_paper(workspace, ref)
        except ReviewError as error:
            await websocket.send_json(error.to_envelope())
            await websocket.close(code=1008)
            return

        hub = app.state.chemex_live
        # Subscribe *before* reading the backlog so no committed change can fall
        # into the gap between the two.
        queue, unsubscribe = hub.subscribe(ref)
        receiver = asyncio.create_task(_receive_until_closed(websocket))
        last_sent = after_seq
        try:
            replay = backlog(workspace, ref, after_seq)
            if replay["resync"]:
                last_sent = replay["seq"]
                await websocket.send_json(resync_event(ref, replay["seq"]))
            else:
                for event in replay["events"]:
                    await websocket.send_json(event)
                    last_sent = event["seq"]
            while True:
                getter = asyncio.create_task(queue.get())
                done, _pending = await asyncio.wait(
                    {getter, receiver}, return_when=asyncio.FIRST_COMPLETED
                )
                if receiver in done:
                    getter.cancel()
                    break
                event = getter.result()
                if event["seq"] <= last_sent:
                    continue
                await websocket.send_json(event)
                last_sent = event["seq"]
        except (WebSocketDisconnect, RuntimeError):
            return
        finally:
            receiver.cancel()
            unsubscribe()


async def _receive_until_closed(websocket: WebSocket) -> None:
    """Drain client frames so a disconnect is noticed promptly."""
    try:
        while True:
            await websocket.receive_text()
    except Exception:
        return
