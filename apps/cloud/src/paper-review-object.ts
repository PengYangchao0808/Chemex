/**
 * `PaperReviewObject` — one SQLite-backed Durable Object per published paper,
 * addressed as `publication_id|project_id|paper_id`.
 *
 * All rules live in `src/state/*`; all transport logic in `src/do-handler.ts`. This
 * class is the workerd shell: it constructs the real `ctx.storage` adapter, adds
 * the WebSocket upgrade (replay then stream) and converts throws into the JSON
 * error envelope. The Worker is the only caller and forwards the authenticated
 * actor, so the object never parses JWTs itself.
 */

// @ts-ignore -- provided by the workerd runtime; not resolvable under plain Node/vitest.
import { DurableObject } from "cloudflare:workers";

import type { LiveEvent } from "./contracts";
import { DO_ROUTES } from "./do-client";
import { handleDoRequest } from "./do-handler";
import type { Env } from "./env";
import { failureResponse } from "./http";
import { ReviewState } from "./state/engine";
import type { SqlStorage } from "./state/sql";

interface SocketContext {
  storage: { sql: SqlStorage; transactionSync<T>(fn: () => T): T };
  acceptWebSocket(socket: WebSocket): void;
  getWebSockets(): WebSocket[];
}

export class PaperReviewObject extends DurableObject {
  private readonly state: ReviewState;
  private readonly socketContext: SocketContext;

  constructor(ctx: DurableObjectState, env: Env) {
    super(ctx, env);
    const storage = ctx.storage as unknown as SocketContext["storage"];
    this.socketContext = ctx as unknown as SocketContext;
    this.state = new ReviewState({
      sql: storage.sql,
      transactionSync: <T>(fn: () => T): T => storage.transactionSync(fn),
    });
  }

  async fetch(request: Request): Promise<Response> {
    try {
      const url = new URL(request.url);
      if (url.pathname === DO_ROUTES.live && request.method === "GET") {
        return this.upgradeWebSocket(url);
      }
      return await handleDoRequest(this.state, request, {
        onCommit: (seq, reactionId, eventId) => this.broadcast(seq, reactionId, eventId),
      });
    } catch (error) {
      return failureResponse(error);
    }
  }

  /**
   * Replay from `after_seq` (or a single `resync` when the cursor cannot be
   * continued), then stream new commits. TASKBOOK §3.3 protocol 5.
   */
  private upgradeWebSocket(url: URL): Response {
    const ref = this.state.ref();
    const afterSeq = Number(url.searchParams.get("after_seq") ?? "0");
    const backlog = this.state.backlog(afterSeq);
    const pair = new WebSocketPair();
    const client = pair[0] as WebSocket;
    const server = pair[1] as WebSocket;
    this.socketContext.acceptWebSocket(server);
    if (backlog.resync) {
      const resync: LiveEvent = {
        project_id: ref.project_id,
        paper_id: ref.paper_id,
        seq: backlog.seq,
        kind: "resync",
        reaction_ids: [],
        event_ids: [],
      };
      server.send(JSON.stringify(resync));
    } else {
      for (const event of backlog.events) server.send(JSON.stringify(event));
    }
    return new Response(null, { status: 101, webSocket: client });
  }

  /** Push a freshly committed event to every open socket of this paper. */
  private broadcast(seq: number, reactionId: string, eventId: string): void {
    const ref = this.state.ref();
    const event: LiveEvent = {
      project_id: ref.project_id,
      paper_id: ref.paper_id,
      seq,
      kind: "review_committed",
      reaction_ids: [reactionId],
      event_ids: [eventId],
    };
    for (const socket of this.socketContext.getWebSockets()) {
      try {
        socket.send(JSON.stringify(event));
      } catch {
        // A broken socket must never fail the committed command.
      }
    }
  }

  /* Hibernation hooks: the stream is server-push only, client frames are ignored. */
  webSocketMessage(): void {}

  webSocketClose(ws: WebSocket, code: number, reason: string): void {
    try {
      ws.close(code, reason);
    } catch {
      // Already closed.
    }
  }

  webSocketError(ws: WebSocket): void {
    try {
      ws.close(1011, "websocket error");
    } catch {
      // Already closed.
    }
  }
}
