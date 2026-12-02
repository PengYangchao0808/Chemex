/**
 * Public catalog reads: committed publication index (R2) + Durable Object
 * aggregation for review counts. Nothing here can see an uncommitted publication,
 * because only a committed manifest produces a project pointer.
 */

import type { Counts, Snapshot } from "./state/engine";
import type { Paper, Reaction } from "./contracts";
import { exportPatch, paperCollaboration, paperSnapshot, paperSummary } from "./do-client";
import type { Env } from "./env";
import { ApiError } from "./errors";
import { paginate, readPageQuery, type PageQuery } from "./http";
import { listProjectIndexes, resolveProject, type ProjectIndex } from "./publications";

export interface ProjectView {
  schema_version: "2.0.0";
  project_id: string;
  title: string;
  description: string;
  created_at: string;
  counts: Counts;
}

function emptyCounts(): Counts {
  return { papers: 0, reactions: 0, pending: 0, verified: 0, flagged: 0, rejected: 0 };
}

function addCounts(total: Counts, counts: Counts): void {
  total.papers += counts.papers;
  total.reactions += counts.reactions;
  total.pending += counts.pending;
  total.verified += counts.verified;
  total.flagged += counts.flagged;
  total.rejected += counts.rejected;
}

function refOf(index: ProjectIndex, paperId: string) {
  return { publication_id: index.publication_id, project_id: index.project_id, paper_id: paperId };
}

async function projectCounts(env: Env, index: ProjectIndex): Promise<Counts> {
  const total = emptyCounts();
  for (const paper of index.papers) {
    addCounts(total, await paperSummary(env, refOf(index, paper.paper_id)));
  }
  return total;
}

export async function listProjects(env: Env, url: URL): Promise<{ items: ProjectView[]; next_cursor: string | null }> {
  const query = readPageQuery(url);
  const indexes = await listProjectIndexes(env.MEDIA);
  const items: ProjectView[] = [];
  for (const index of indexes) {
    const { manifest } = await resolveProject(env.MEDIA, index.project_id);
    items.push({
      schema_version: "2.0.0",
      project_id: index.project_id,
      title: manifest.project.title,
      description: manifest.project.description,
      created_at: manifest.project.created_at,
      counts: await projectCounts(env, index),
    });
  }
  return paginate(items, query);
}

export async function getProject(env: Env, projectId: string): Promise<ProjectView> {
  const { index, manifest } = await resolveProject(env.MEDIA, projectId);
  return {
    schema_version: "2.0.0",
    project_id: index.project_id,
    title: manifest.project.title,
    description: manifest.project.description,
    created_at: manifest.project.created_at,
    counts: await projectCounts(env, index),
  };
}

export interface PaperView extends Paper {
  counts: Counts;
}

export interface CollaborationView {
  project: Counts & { project_id: string; title: string; reviewers: number };
  papers: Array<{
    paper_id: string;
    title: string;
    state: "free" | "held_by_me" | "held_by_other";
    holder: { actor_id: string; display_name: string } | null;
    expires_at: string | null;
    pending: number;
    verified: number;
    total: number;
  }>;
  seq: number;
  generated_at: string;
}

/** Aggregate real DO claims, counts, sequences and event actors for one project. */
export async function getCollaboration(
  env: Env,
  projectId: string,
  actorId: string,
  now: () => Date = () => new Date(),
): Promise<CollaborationView> {
  const { index, manifest } = await resolveProject(env.MEDIA, projectId);
  const total = emptyCounts();
  const reviewers = new Set<string>();
  const papers: CollaborationView["papers"] = [];
  let seq = 0;
  for (const published of index.papers) {
    const paper = await paperCollaboration(env, refOf(index, published.paper_id));
    addCounts(total, paper.counts);
    for (const reviewer of paper.reviewers) reviewers.add(reviewer);
    seq = Math.max(seq, paper.seq);
    const claim = paper.claim;
    papers.push({
      paper_id: paper.paper_id,
      title: paper.title,
      state: claim === null ? "free" : claim.actor_id === actorId ? "held_by_me" : "held_by_other",
      holder: claim === null ? null : { actor_id: claim.actor_id, display_name: claim.actor_id },
      expires_at: claim?.expires_at ?? null,
      pending: paper.counts.pending,
      verified: paper.counts.verified,
      total: paper.counts.reactions,
    });
  }
  return {
    project: { ...total, project_id: projectId, title: manifest.project.title, reviewers: reviewers.size },
    papers,
    seq,
    generated_at: now().toISOString().replace(/\.\d{3}Z$/, "Z"),
  };
}

function matchesPaperQuery(paper: Paper, counts: Counts, url: URL): boolean {
  const needle = url.searchParams.get("query");
  if (needle !== null && needle !== "") {
    const lowered = needle.toLowerCase();
    if (
      !(paper.title ?? "").toLowerCase().includes(lowered) &&
      !(paper.doi ?? "").toLowerCase().includes(lowered) &&
      !paper.paper_id.toLowerCase().includes(lowered)
    ) {
      return false;
    }
  }
  const year = url.searchParams.get("year");
  if (year !== null && year !== "") {
    if (paper.year !== Number(year)) return false;
  }
  const journal = url.searchParams.get("journal");
  if (journal !== null && journal !== "" && (paper.journal ?? "") !== journal) return false;
  const author = url.searchParams.get("corresponding_author");
  if (author !== null && author !== "" && !paper.corresponding_authors.includes(author)) return false;
  const status = url.searchParams.get("status");
  if (status !== null && status !== "" && ((counts as unknown as Record<string, number>)[status] ?? 0) === 0) {
    return false;
  }
  return true;
}

export async function listPapers(env: Env, projectId: string, url: URL): Promise<{ items: PaperView[]; next_cursor: string | null }> {
  const query = readPageQuery(url);
  const { index } = await resolveProject(env.MEDIA, projectId);
  const items: PaperView[] = [];
  for (const published of index.papers) {
    const ref = refOf(index, published.paper_id);
    const snapshot = await paperSnapshot(env, ref);
    const counts = await paperSummary(env, ref);
    if (!matchesPaperQuery(snapshot.paper, counts, url)) continue;
    items.push({ ...snapshot.paper, counts });
  }
  return paginate(items, query);
}

export async function getPublishedPaper(env: Env, projectId: string, paperId: string): Promise<{ paper: Paper; counts: Counts; snapshot: Snapshot }> {
  const { index } = await resolveProject(env.MEDIA, projectId);
  if (!index.papers.some((paper) => paper.paper_id === paperId)) {
    throw new ApiError("not_found", `paper ${JSON.stringify(paperId)} is not part of this publication`);
  }
  const ref = refOf(index, paperId);
  const snapshot = await paperSnapshot(env, ref);
  return { paper: snapshot.paper, counts: await paperSummary(env, ref), snapshot };
}

function isAbnormal(reaction: Reaction): boolean {
  if (reaction.status === "flagged" || reaction.status === "rejected") return true;
  return reaction.auto_flags.some((flag) => flag.severity === "warning" || flag.severity === "error");
}

export async function listReactions(
  env: Env,
  projectId: string,
  paperId: string,
  url: URL,
): Promise<{ items: Reaction[]; next_cursor: string | null }> {
  const query: PageQuery = readPageQuery(url);
  const { snapshot } = await getPublishedPaper(env, projectId, paperId);
  let reactions = snapshot.reactions;
  const status = url.searchParams.get("status");
  if (status !== null && status !== "") reactions = reactions.filter((reaction) => reaction.status === status);
  if (url.searchParams.get("abnormal_only") === "true") reactions = reactions.filter(isAbnormal);
  const scopeLabel = url.searchParams.get("scope_label");
  if (scopeLabel !== null && scopeLabel !== "") {
    const labels = new Map(snapshot.paper.templates.map((template) => [template.template_id, template.scope_label]));
    reactions = reactions.filter(
      (reaction) => labels.get(reaction.template_ref ?? "") === scopeLabel,
    );
  }
  return paginate(reactions, query);
}

export async function getPublishedReaction(
  env: Env,
  projectId: string,
  paperId: string,
  reactionId: string,
) {
  const { index } = await resolveProject(env.MEDIA, projectId);
  const ref = refOf(index, paperId);
  const snapshot = await paperSnapshot(env, ref);
  const reaction = snapshot.reactions.find((candidate) => candidate.reaction_id === reactionId);
  if (reaction === undefined) {
    throw new ApiError("not_found", `reaction ${JSON.stringify(reactionId)} does not exist on this paper`);
  }
  const proposals = snapshot.proposals.filter((proposal) => proposal.candidate.reaction_id === reactionId);
  return { reaction, proposals, seq: snapshot.seq };
}

export async function exportPaperPatch(env: Env, projectId: string, paperId: string) {
  const { index } = await resolveProject(env.MEDIA, projectId);
  if (!index.papers.some((paper) => paper.paper_id === paperId)) {
    throw new ApiError("not_found", `paper ${JSON.stringify(paperId)} is not part of this publication`);
  }
  return exportPatch(env, refOf(index, paperId));
}
