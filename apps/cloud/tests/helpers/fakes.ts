/**
 * In-memory replacements for the three Cloudflare bindings the Worker needs:
 * static assets, R2 and the Durable Object namespace. The Durable Object stub runs
 * the *real* `handleDoRequest` + `ReviewState` on `node:sqlite`, so HTTP tests
 * exercise the same state machine as `state.test.ts`.
 */

import { digestJson, sha256Hex, type Paper } from "../../src/contracts";
import { handleDoRequest } from "../../src/do-handler";
import type { Identity } from "../../src/auth";
import type {
  AssetsFetcherLike,
  DurableObjectIdLike,
  DurableObjectNamespaceLike,
  DurableObjectStubLike,
  Env,
  R2BucketLike,
  R2ObjectBodyLike,
} from "../../src/env";
import { ApiError } from "../../src/errors";
import { failureResponse } from "../../src/http";
import { ReviewState } from "../../src/state/engine";
import { MemoryStorage } from "./sqlite";

interface StoredObject {
  bytes: Uint8Array;
  contentType: string;
}

export class MemoryR2 implements R2BucketLike {
  readonly objects = new Map<string, StoredObject>();

  async put(key: string, value: ArrayBuffer | Uint8Array | string, options?: Record<string, unknown>): Promise<unknown> {
    const bytes =
      typeof value === "string"
        ? new TextEncoder().encode(value)
        : value instanceof Uint8Array
          ? new Uint8Array(value)
          : new Uint8Array(value);
    const metadata = (options?.httpMetadata ?? {}) as { contentType?: string };
    this.objects.set(key, { bytes, contentType: metadata.contentType ?? "application/octet-stream" });
    return { key };
  }

  async get(key: string): Promise<R2ObjectBodyLike | null> {
    const object = this.objects.get(key);
    if (object === undefined) return null;
    const bytes = object.bytes;
    return {
      arrayBuffer: async () => bytes.buffer.slice(bytes.byteOffset, bytes.byteOffset + bytes.byteLength) as ArrayBuffer,
      text: async () => new TextDecoder().decode(bytes),
      httpMetadata: { contentType: object.contentType },
    };
  }

  async head(key: string): Promise<{ key: string } | null> {
    return this.objects.has(key) ? { key } : null;
  }

  async delete(key: string): Promise<void> {
    this.objects.delete(key);
  }

  async list(options: { prefix?: string; cursor?: string; limit?: number } = {}) {
    const prefix = options.prefix ?? "";
    const keys = [...this.objects.keys()].filter((key) => key.startsWith(prefix)).sort();
    const offset = options.cursor === undefined ? 0 : Number(options.cursor);
    const limit = options.limit ?? 1000;
    const slice = keys.slice(offset, offset + limit);
    const next = offset + slice.length;
    return {
      objects: slice.map((key) => ({ key })),
      truncated: next < keys.length,
      ...(next < keys.length ? { cursor: String(next) } : {}),
    };
  }
}

export class InlinePaperObjects implements DurableObjectNamespaceLike {
  readonly storages = new Map<string, MemoryStorage>();
  readonly engines = new Map<string, ReviewState>();

  constructor(private readonly now: () => Date) {}

  idFromName(name: string): DurableObjectIdLike {
    return { toString: () => name };
  }

  get(id: DurableObjectIdLike): DurableObjectStubLike {
    const name = id.toString();
    return {
      fetch: async (request: Request): Promise<Response> => {
        try {
          return await handleDoRequest(this.engine(name), request);
        } catch (error) {
          return failureResponse(error);
        }
      },
    };
  }

  engine(name: string): ReviewState {
    const existing = this.engines.get(name);
    if (existing !== undefined) return existing;
    const storage = new MemoryStorage();
    const engine = new ReviewState(storage, { clock: this.now });
    this.storages.set(name, storage);
    this.engines.set(name, engine);
    return engine;
  }
}

export class FakeAssets implements AssetsFetcherLike {
  calls: string[] = [];
  async fetch(request: Request): Promise<Response> {
    this.calls.push(new URL(request.url).pathname);
    return new Response("<!doctype html><html><body><div id=\"root\"></div></body></html>", {
      status: 200,
      headers: { "content-type": "text/html; charset=utf-8" },
    });
  }
}

export interface TestHarness {
  env: Env;
  assets: FakeAssets;
  media: MemoryR2;
  objects: InlinePaperObjects;
  now: () => Date;
  advance(seconds: number): void;
}

export function createHarness(overrides: Partial<Env> = {}): TestHarness {
  let clock = new Date("2026-12-01T00:00:00Z");
  const now = (): Date => clock;
  const media = new MemoryR2();
  const objects = new InlinePaperObjects(now);
  const assets = new FakeAssets();
  const env: Env = {
    ASSETS: assets,
    PAPER_DO: objects,
    MEDIA: media,
    CHEM_SERVICE_URL: "http://127.0.0.1:8765",
    CHEM_SERVICE_TOKEN: "test-service-token",
    ACCESS_AUD: "chemex-review",
    ACCESS_TEAM_DOMAIN: "chemex.cloudflareaccess.com",
    CHEMEX_ENV: "test",
    ...overrides,
  };
  return {
    env,
    assets,
    media,
    objects,
    now,
    advance: (seconds: number) => {
      clock = new Date(clock.getTime() + seconds * 1000);
    },
  };
}

export const IDENTITY = {
  alice: {
    actor_id: "user_alice",
    display_name: "Alice Publisher",
    email: "alice@example.org",
    roles: ["publisher", "reviewer"],
  } satisfies Identity,
  bob: {
    actor_id: "user_bob",
    display_name: "Bob Reviewer",
    email: "bob@example.org",
    roles: ["reviewer"],
  } satisfies Identity,
  viewer: {
    actor_id: "user_viewer",
    display_name: "Vera Viewer",
    email: "vera@example.org",
    roles: [],
  } satisfies Identity,
};

export const TOKENS: Record<string, Identity> = {
  "token-alice": IDENTITY.alice,
  "token-bob": IDENTITY.bob,
  "token-viewer": IDENTITY.viewer,
};

/** Access-token driven authenticator: the `Cf-Access-Jwt-Assertion` header selects an identity. */
export function tokenAuthenticator(tokens: Record<string, Identity> = TOKENS) {
  return async (request: Request): Promise<Identity> => {
    const token = request.headers.get("Cf-Access-Jwt-Assertion");
    if (token === null || tokens[token] === undefined) {
      throw new ApiError("invalid_payload", "an Access identity is required for /api/v2", { status: 401 });
    }
    return tokens[token] as Identity;
  };
}

/* ------------------------ publication test data ------------------------ */

export interface PublishableFixture {
  paper: Paper;
  reactions: unknown[];
  snapshotSha256: string;
  media: Array<{ media_id: string; sha256: string; bytes: Uint8Array; contentType: string }>;
  pages: Array<{ media_id: string; source_id: string; page: number; sha256: string; bytes: Uint8Array; contentType: string }>;
}

/**
 * A snapshot whose `sha256` values are real digests of printable fixtures.
 *
 * The frozen contract fixture keeps real PDF hashes that cannot be re-created in a
 * test, so the helper substitutes `sha256(content:<media_id>)` everywhere the media
 * digest appears and re-hashes the paper snapshot consistently. The publication
 * protocol under test is unchanged.
 */
export function makePublishable(fixture: { paper: Paper; reactions: unknown[] }): PublishableFixture {
  const encoder = new TextEncoder();
  const media: PublishableFixture["media"] = [];
  const byId = new Map<string, { sha256: string; bytes: Uint8Array; contentType: string }>();
  const register = (mediaId: string | null, contentType: string): void => {
    if (mediaId === null || byId.has(mediaId)) return;
    const bytes = encoder.encode(`content:${mediaId}`);
    const sha256 = sha256Hex(bytes);
    byId.set(mediaId, { sha256, bytes, contentType });
    media.push({ media_id: mediaId, sha256, bytes, contentType });
  };
  for (const source of fixture.paper.sources) register(source.media_id, "application/pdf");
  for (const reaction of fixture.reactions as Array<{ source_crops: Array<{ media_id: string }> }>) {
    for (const crop of reaction.source_crops) register(crop.media_id, "image/png");
  }
  const paper: Paper = JSON.parse(JSON.stringify(fixture.paper)) as Paper;
  for (const source of paper.sources) {
    if (source.media_id !== null) source.sha256 = byId.get(source.media_id)?.sha256 ?? source.sha256;
  }
  const reactions = JSON.parse(JSON.stringify(fixture.reactions)) as Array<{
    source_crops: Array<{ media_id: string; sha256: string }>;
  }>;
  for (const reaction of reactions) {
    for (const crop of reaction.source_crops) crop.sha256 = byId.get(crop.media_id)?.sha256 ?? crop.sha256;
  }
  const pages: PublishableFixture["pages"] = [];
  const wanted = new Map<string, { source_id: string; page: number }>();
  const addPage = (sourceId: string | null, page: number | null): void => {
    if (sourceId === null || page === null || !Number.isInteger(page) || page < 1) return;
    wanted.set(`${sourceId}\u0000${page}`, { source_id: sourceId, page });
  };
  for (const reaction of reactions as unknown as Array<{
    source_crops: Array<{ source_id: string | null; page: number | null }>;
    evidence: Array<{ source_id: string | null; anchor?: { kind: string; page: number | null } }>;
  }>) {
    for (const crop of reaction.source_crops) addPage(crop.source_id, crop.page);
    for (const evidence of reaction.evidence) {
      if (evidence.anchor?.kind === "page") addPage(evidence.source_id, evidence.anchor.page);
    }
  }
  const sourceIds = new Set(paper.sources.map((source) => source.source_id));
  for (const wantedPage of [...wanted.values()].filter((entry) => sourceIds.has(entry.source_id))) {
    const bytes = Uint8Array.from(Buffer.from(
      "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=",
      "base64",
    ));
    pages.push({
      media_id: `page__${wantedPage.source_id}__${wantedPage.page}`,
      ...wantedPage,
      sha256: sha256Hex(bytes),
      bytes,
      contentType: "image/png",
    });
  }
  return { paper, reactions, snapshotSha256: digestJson(paper), media, pages };
}

export function buildCommitRequest(fixture: PublishableFixture, publicationId = "pub_test_01", seq = 4) {
  return {
    publication_id: publicationId,
    project: {
      schema_version: "2.0.0",
      project_id: fixture.paper.project_id,
      title: "Published fixture project",
      description: "Fixture project used by the cloud tests",
      created_at: "2026-12-01T00:00:00Z",
    },
    papers: [
      {
        paper: fixture.paper,
        reactions: fixture.reactions,
        seq,
        paper_snapshot_sha256: fixture.snapshotSha256,
        media_ids: fixture.media.map((entry) => entry.media_id),
      },
    ],
  };
}

