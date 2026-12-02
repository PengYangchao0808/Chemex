/**
 * Publications: the immutable, content-addressed read model behind the public
 * catalog, plus the commit protocol.
 *
 * R2 layout:
 *   media/<sha256>                              immutable bytes (see src/media.ts)
 *   publications/<publication_id>/manifest.json committed manifest
 *   publications/<publication_id>/acl.json      publication membership
 *   projects/<project_id>.json                  "this project is public" pointer
 *
 * Commit order matters: validate the whole request, check every referenced asset,
 * seed the per-paper Durable Objects, write the manifest — and only then write the
 * project pointer. A failed or unfinished commit therefore never becomes listable.
 */

import { digestJson, isContractError, runtime, type Paper, type PublishCommitRequest, type PublishCommitResult, type Reaction } from "./contracts";
import { seedPaper } from "./do-client";
import type { Env, R2BucketLike } from "./env";
import { ApiError } from "./errors";
import { hasMedia } from "./media";
import type { PublicationAcl } from "./auth";

export const MANIFEST_SCHEMA = "chemex-publication/1";

export interface PublicationMediaEntry {
  media_id: string;
  sha256: string;
}

export interface PublicationPageEntry {
  media_id: string;
  source_id: string;
  page: number;
  sha256: string;
  content_type: string;
}

export interface PublicationPaperEntry {
  paper_id: string;
  paper_snapshot_sha256: string;
  snapshot_seq: number;
  media: PublicationMediaEntry[];
  /** Optional for manifests committed before context-page mapping was added. */
  pages?: PublicationPageEntry[];
}

export interface PublicationManifest {
  schema: string;
  publication_id: string;
  project: PublishCommitRequest["project"];
  papers: PublicationPaperEntry[];
  committed_at: string;
}

export interface ProjectIndex {
  project_id: string;
  publication_id: string;
  committed_at: string;
  title: string;
  description: string;
  papers: Array<{ paper_id: string; paper_snapshot_sha256: string }>;
}

export function manifestKey(publicationId: string): string {
  return `publications/${publicationId}/manifest.json`;
}

export function aclKey(publicationId: string): string {
  return `publications/${publicationId}/acl.json`;
}

export function projectIndexKey(projectId: string): string {
  return `projects/${projectId}.json`;
}

export interface ContextPageRef {
  media_id: string;
  source_id: string;
  page: number;
}

/** Parse snapshot.py's deterministic `page__<source_id>__<page>` media id. */
export function contextPageRef(mediaId: string): ContextPageRef | null {
  if (!mediaId.startsWith("page__")) return null;
  const match = /^page__(.+)__([1-9]\d*)$/.exec(mediaId);
  const sourceId = match?.[1];
  const page = Number(match?.[2]);
  if (match === null || sourceId === undefined || !/^[A-Za-z0-9][A-Za-z0-9._%-]*$/.test(sourceId) || !Number.isSafeInteger(page)) {
    throw new ApiError("invalid_payload", "context page media_id must be page__<source_id>__<positive page>");
  }
  return { media_id: mediaId, source_id: sourceId, page };
}

function stagedPagePrefix(publicationId: string, page: ContextPageRef): string {
  return `publications/${publicationId}/pages/${page.source_id}/${page.page}/`;
}

function stagedPageKey(publicationId: string, page: ContextPageRef, sha256: string): string {
  return `${stagedPagePrefix(publicationId, page)}${sha256}.json`;
}

/** Record page metadata only after its content-addressed bytes passed validation. */
export async function stageContextPage(
  bucket: R2BucketLike,
  publicationId: string,
  page: ContextPageRef,
  sha256: string,
): Promise<void> {
  const entry: PublicationPageEntry = {
    ...page,
    sha256,
    content_type: "image/png",
  };
  await writeJson(bucket, stagedPageKey(publicationId, page, sha256), entry);
}

async function readStagedContextPage(
  bucket: R2BucketLike,
  publicationId: string,
  page: ContextPageRef,
): Promise<PublicationPageEntry | null> {
  const candidates = new Map<string, PublicationPageEntry>();
  let cursor: string | undefined;
  do {
    const listing = await bucket.list({
      prefix: stagedPagePrefix(publicationId, page),
      ...(cursor === undefined ? {} : { cursor }),
    });
    for (const object of listing.objects) {
      const entry = await readJson<PublicationPageEntry>(bucket, object.key);
      if (entry !== null) candidates.set(entry.sha256, entry);
    }
    cursor = listing.truncated ? listing.cursor : undefined;
  } while (cursor !== undefined);
  if (candidates.size === 0) return null;
  if (candidates.size > 1) {
    throw new ApiError(
      "invalid_payload",
      `context page ${page.media_id} has multiple uploaded byte versions; the legacy upload protocol cannot disambiguate papers`,
    );
  }
  return candidates.values().next().value as PublicationPageEntry;
}

export async function readJson<T>(bucket: R2BucketLike, key: string): Promise<T | null> {
  const object = await bucket.get(key);
  if (object === null) return null;
  try {
    return JSON.parse(await object.text()) as T;
  } catch {
    return null;
  }
}

async function writeJson(bucket: R2BucketLike, key: string, value: unknown): Promise<void> {
  await bucket.put(key, JSON.stringify(value), { httpMetadata: { contentType: "application/json" } });
}

export function readManifest(bucket: R2BucketLike, publicationId: string): Promise<PublicationManifest | null> {
  return readJson<PublicationManifest>(bucket, manifestKey(publicationId));
}

export function readAcl(bucket: R2BucketLike, publicationId: string): Promise<PublicationAcl | null> {
  return readJson<PublicationAcl>(bucket, aclKey(publicationId));
}

export async function readProjectIndex(bucket: R2BucketLike, projectId: string): Promise<ProjectIndex | null> {
  return readJson<ProjectIndex>(bucket, projectIndexKey(projectId));
}

/** Every committed project pointer (the catalog's source of truth). */
export async function listProjectIndexes(bucket: R2BucketLike): Promise<ProjectIndex[]> {
  const indexes: ProjectIndex[] = [];
  let cursor: string | undefined;
  do {
    const page = await bucket.list({ prefix: "projects/", ...(cursor === undefined ? {} : { cursor }) });
    for (const object of page.objects) {
      if (!object.key.endsWith(".json")) continue;
      const index = await readJson<ProjectIndex>(bucket, object.key);
      if (index !== null) indexes.push(index);
    }
    cursor = page.truncated ? page.cursor : undefined;
  } while (cursor !== undefined);
  return indexes.sort((left, right) => left.project_id.localeCompare(right.project_id));
}

/**
 * media_id -> sha256 as referenced by the published snapshot itself
 * (`Source.sha256` + `SourceCrop.sha256`). A media id can only ever mean one
 * content digest, so a contradictory reference is refused.
 */
export function referencedMedia(paper: Paper, reactions: Reaction[]): Map<string, string> {
  const referenced = new Map<string, string>();
  const add = (mediaId: string | null, sha256: string | null, where: string): void => {
    if (mediaId === null) return;
    if (sha256 === null) {
      throw new ApiError("invalid_payload", `${where} has a media_id but no sha256, so it cannot be published`);
    }
    const known = referenced.get(mediaId);
    if (known !== undefined && known !== sha256) {
      throw new ApiError("invalid_payload", `media_id ${JSON.stringify(mediaId)} maps to two different digests`);
    }
    referenced.set(mediaId, sha256);
  };
  for (const source of paper.sources) add(source.media_id, source.sha256, `source ${source.source_id}`);
  for (const reaction of reactions) {
    for (const crop of reaction.source_crops) add(crop.media_id, crop.sha256, `source_crop ${crop.crop_id}`);
  }
  return referenced;
}

function expectedContextPages(paper: Paper, reactions: Reaction[]): ContextPageRef[] {
  const wanted = new Map<string, ContextPageRef>();
  const add = (sourceId: string | null, page: number | null): void => {
    if (sourceId === null || page === null || !Number.isInteger(page) || page < 1) return;
    const mediaId = `page__${sourceId}__${page}`;
    wanted.set(`${sourceId}\u0000${page}`, { media_id: mediaId, source_id: sourceId, page });
  };
  for (const reaction of reactions) {
    for (const crop of reaction.source_crops) add(crop.source_id, crop.page);
    for (const evidence of reaction.evidence) {
      if (evidence.anchor?.kind === "page") add(evidence.source_id, evidence.anchor.page);
    }
  }
  const sourceIds = new Set(paper.sources.map((source) => source.source_id));
  return [...wanted.values()].filter((page) => sourceIds.has(page.source_id)).sort(
    (left, right) => left.media_id.localeCompare(right.media_id),
  );
}

export interface CommitOptions {
  now?: () => Date;
  /** Publication ACL recorded for this publication (publisher membership). */
  aclFor?: (identity: { actor_id: string; email: string | null }) => PublicationAcl;
}

/** Validate + seed + publish. Returns the same result for a byte-identical replay. */
export async function commitPublication(
  env: Env,
  body: unknown,
  identity: { actor_id: string; email: string | null },
  options: CommitOptions = {},
): Promise<PublishCommitResult> {
  let request: PublishCommitRequest;
  try {
    request = runtime.validatePublishCommit(body);
  } catch (error) {
    if (isContractError(error)) throw new ApiError("invalid_payload", error.message);
    throw error;
  }
  const known = await readManifest(env.MEDIA, request.publication_id);
  if (known !== null) {
    const samePapers = JSON.stringify(known.papers.map((paper) => [paper.paper_id, paper.paper_snapshot_sha256])) ===
      JSON.stringify(request.papers.map((paper) => [paper.paper.paper_id, paper.paper_snapshot_sha256]));
    if (!samePapers) {
      throw new ApiError("version_conflict", "this publication id is already committed with a different snapshot");
    }
    await ensureProjectIndex(env.MEDIA, known);
    return { publication_id: known.publication_id, committed_at: known.committed_at };
  }

  const entries: PublicationPaperEntry[] = [];
  for (const committedPaper of request.papers) {
    const expected = digestJson(committedPaper.paper);
    if (committedPaper.paper_snapshot_sha256 !== expected) {
      throw new ApiError(
        "invalid_payload",
        `papers[${committedPaper.paper.paper_id}].paper_snapshot_sha256 does not match sha256(canonicalJson(paper)): ${expected}`,
      );
    }
    const referenced = referencedMedia(committedPaper.paper, committedPaper.reactions);
    const declared = new Set<string>();
    for (const mediaId of committedPaper.media_ids) {
      if (declared.has(mediaId)) {
        throw new ApiError("invalid_payload", `media_id ${JSON.stringify(mediaId)} is declared twice`);
      }
      declared.add(mediaId);
      const sha256 = referenced.get(mediaId);
      if (sha256 === undefined) {
        throw new ApiError("invalid_payload", `media_id ${JSON.stringify(mediaId)} is not referenced by the paper snapshot`);
      }
      if (!(await hasMedia(env.MEDIA, sha256))) {
        throw new ApiError(
          "invalid_payload",
          `asset media/${sha256} for media_id ${JSON.stringify(mediaId)} has not been uploaded; commit refused`,
        );
      }
    }
    for (const mediaId of referenced.keys()) {
      if (!declared.has(mediaId)) {
        throw new ApiError("invalid_payload", `referenced media_id ${JSON.stringify(mediaId)} is missing from media_ids`);
      }
    }
    const pages: PublicationPageEntry[] = [];
    for (const expectedPage of expectedContextPages(committedPaper.paper, committedPaper.reactions)) {
      const staged = await readStagedContextPage(env.MEDIA, request.publication_id, expectedPage);
      // Old publishers did not send media_id on upload. Their commit remains valid,
      // but only explicitly mapped pages become public; no page bytes are guessed.
      if (staged === null) continue;
      if (staged.media_id !== expectedPage.media_id || !(await hasMedia(env.MEDIA, staged.sha256))) {
        throw new ApiError("invalid_payload", `context page ${expectedPage.media_id} has no verified uploaded bytes`);
      }
      pages.push(staged);
    }
    entries.push({
      paper_id: committedPaper.paper.paper_id,
      paper_snapshot_sha256: committedPaper.paper_snapshot_sha256,
      snapshot_seq: committedPaper.seq,
      media: [...referenced.entries()].map(([media_id, sha256]) => ({ media_id, sha256 })),
      pages,
    });
  }

  for (const committedPaper of request.papers) {
    await seedPaper(
      env,
      {
        publication_id: request.publication_id,
        project_id: committedPaper.paper.project_id,
        paper_id: committedPaper.paper.paper_id,
      },
      {
        snapshot_sha256: committedPaper.paper_snapshot_sha256,
        snapshot_seq: committedPaper.seq,
        paper: committedPaper.paper,
        reactions: committedPaper.reactions,
        proposals: [],
      },
    );
  }

  const now = options.now ?? (() => new Date());
  const manifest: PublicationManifest = {
    schema: MANIFEST_SCHEMA,
    publication_id: request.publication_id,
    project: request.project,
    papers: entries,
    committed_at: now().toISOString().replace(/\.\d{3}Z$/, "Z"),
  };
  const acl: PublicationAcl = options.aclFor?.(identity) ?? {
    publishers: [identity.actor_id],
    reviewers: [],
  };
  await writeJson(env.MEDIA, manifestKey(request.publication_id), manifest);
  await writeJson(env.MEDIA, aclKey(request.publication_id), acl);
  await ensureProjectIndex(env.MEDIA, manifest);
  return { publication_id: manifest.publication_id, committed_at: manifest.committed_at };
}

async function ensureProjectIndex(bucket: R2BucketLike, manifest: PublicationManifest): Promise<void> {
  const index: ProjectIndex = {
    project_id: manifest.project.project_id,
    publication_id: manifest.publication_id,
    committed_at: manifest.committed_at,
    title: manifest.project.title,
    description: manifest.project.description,
    papers: manifest.papers.map((paper) => ({
      paper_id: paper.paper_id,
      paper_snapshot_sha256: paper.paper_snapshot_sha256,
    })),
  };
  await writeJson(bucket, projectIndexKey(index.project_id), index);
}

/** Resolve a public project id to its committed publication. */
export async function resolveProject(
  bucket: R2BucketLike,
  projectId: string,
): Promise<{ index: ProjectIndex; manifest: PublicationManifest }> {
  const index = await readProjectIndex(bucket, projectId);
  if (index === null) throw new ApiError("not_found", `project ${JSON.stringify(projectId)} is not published`);
  const manifest = await readManifest(bucket, index.publication_id);
  if (manifest === null) throw new ApiError("not_found", `publication ${JSON.stringify(index.publication_id)} is not committed`);
  return { index, manifest };
}
