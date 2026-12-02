/**
 * Migration 1 — the published paper baseline plus the review state machine.
 *
 * Every statement is idempotent (`IF NOT EXISTS`) and every migration is applied
 * inside one `transactionSync()` and recorded in `schema_migrations`, so calling
 * `migrate()` on an existing Durable Object is a no-op. The Durable Object is
 * keyed by `publication_id + project_id + paper_id`, so those three columns lead
 * every primary key.
 *
 * Tables required by the task book: `events`, `projection`, `claims`, `ops`,
 * `papers`.
 */

export const version = 1;

export const statements: readonly string[] = [
  // Applied-migration bookkeeping.
  "CREATE TABLE IF NOT EXISTS schema_migrations (version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL)",

  // One row per published paper: the immutable baseline snapshot.
  // `seq` is the cloud event cursor (0 after publication), `snapshot_seq` keeps
  // the local journal seq the snapshot was taken at.
  `CREATE TABLE IF NOT EXISTS papers (
    publication_id TEXT NOT NULL,
    project_id TEXT NOT NULL,
    paper_id TEXT NOT NULL,
    snapshot_sha256 TEXT NOT NULL,
    paper_json TEXT NOT NULL,
    seq INTEGER NOT NULL DEFAULT 0,
    snapshot_seq INTEGER NOT NULL,
    seeded_at TEXT NOT NULL,
    PRIMARY KEY (publication_id, project_id, paper_id)
  )`,

  // Current reaction rows (the projection the client reads). `ordinal` keeps the
  // publication's reaction order because a primary key does not.
  `CREATE TABLE IF NOT EXISTS projection (
    publication_id TEXT NOT NULL,
    project_id TEXT NOT NULL,
    paper_id TEXT NOT NULL,
    reaction_id TEXT NOT NULL,
    reaction_json TEXT NOT NULL,
    version INTEGER NOT NULL,
    status TEXT NOT NULL,
    ordinal INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (publication_id, project_id, paper_id, reaction_id)
  )`,

  // Extraction proposals attached to the published baseline (read-only).
  `CREATE TABLE IF NOT EXISTS proposals (
    publication_id TEXT NOT NULL,
    project_id TEXT NOT NULL,
    paper_id TEXT NOT NULL,
    proposal_id TEXT NOT NULL,
    proposal_json TEXT NOT NULL,
    PRIMARY KEY (publication_id, project_id, paper_id, proposal_id)
  )`,

  // Append-only committed review events. `seq` is paper-level and contiguous.
  `CREATE TABLE IF NOT EXISTS events (
    publication_id TEXT NOT NULL,
    project_id TEXT NOT NULL,
    paper_id TEXT NOT NULL,
    seq INTEGER NOT NULL,
    event_id TEXT NOT NULL,
    reaction_id TEXT NOT NULL,
    actor_id TEXT NOT NULL,
    client_op_id TEXT NOT NULL,
    base_version INTEGER NOT NULL,
    next_version INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    event_json TEXT NOT NULL,
    PRIMARY KEY (publication_id, project_id, paper_id, seq),
    UNIQUE (publication_id, project_id, paper_id, event_id)
  )`,

  // Idempotency index: (actor, client_op_id) -> committed event.
  `CREATE TABLE IF NOT EXISTS ops (
    publication_id TEXT NOT NULL,
    project_id TEXT NOT NULL,
    paper_id TEXT NOT NULL,
    actor_id TEXT NOT NULL,
    client_op_id TEXT NOT NULL,
    event_id TEXT NOT NULL,
    seq INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (publication_id, project_id, paper_id, actor_id, client_op_id)
  )`,

  // One lease per paper. `expires_at` is RFC 3339 UTC; the column name is
  // intentionally `expires_at` to match the wire `Claim`.
  `CREATE TABLE IF NOT EXISTS claims (
    publication_id TEXT NOT NULL,
    project_id TEXT NOT NULL,
    paper_id TEXT NOT NULL,
    claim_id TEXT NOT NULL,
    actor_id TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    PRIMARY KEY (publication_id, project_id, paper_id)
  )`,

  // Committed live events, replayed to a reconnecting WebSocket by `after_seq`.
  `CREATE TABLE IF NOT EXISTS live (
    publication_id TEXT NOT NULL,
    project_id TEXT NOT NULL,
    paper_id TEXT NOT NULL,
    seq INTEGER NOT NULL,
    kind TEXT NOT NULL,
    reaction_ids_json TEXT NOT NULL,
    event_ids_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (publication_id, project_id, paper_id, seq)
  )`,

  "CREATE INDEX IF NOT EXISTS events_reaction ON events (publication_id, project_id, paper_id, reaction_id, seq)",
];
