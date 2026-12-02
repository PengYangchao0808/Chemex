/**
 * The two methods of the Durable Object SQLite API the state machine needs.
 *
 * Production: `ctx.storage.sql` and `ctx.storage.transactionSync`.
 * Tests: a `node:sqlite` adapter in `tests/helpers/memory-sql.ts` implements the
 * same interface, including transactional rollback on throw. The state machine is
 * therefore exercised against the same SQL it runs against workerd's SQLite.
 */

import * as initial from "../../migrations/0001_initial";

export type SqlValue = string | number | null | Uint8Array | ArrayBuffer;

export interface SqlCursor<T> {
  toArray(): T[];
  one(): T;
}

export interface SqlStorage {
  exec<T = Record<string, SqlValue>>(sql: string, ...bindings: SqlValue[]): SqlCursor<T>;
}

export interface StorageLike {
  readonly sql: SqlStorage;
  transactionSync<T>(fn: () => T): T;
}

export interface Migration {
  readonly version: number;
  readonly statements: readonly string[];
}

/** Frozen, ordered migration list. Versions are unique and ascending. */
export const MIGRATIONS: readonly Migration[] = [initial];

/**
 * Apply pending migrations inside one transaction and return the versions that
 * were applied (`[]` when the object is already current). Idempotent.
 */
export function migrate(storage: StorageLike, now: () => string): number[] {
  return storage.transactionSync(() => {
    storage.sql.exec(
      "CREATE TABLE IF NOT EXISTS schema_migrations (version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL)",
    );
    const applied = new Set(
      storage.sql
        .exec<{ version: number }>("SELECT version FROM schema_migrations")
        .toArray()
        .map((row) => row.version),
    );
    const newlyApplied: number[] = [];
    for (const migration of MIGRATIONS) {
      if (applied.has(migration.version)) continue;
      for (const statement of migration.statements) storage.sql.exec(statement);
      storage.sql.exec("INSERT INTO schema_migrations (version, applied_at) VALUES (?, ?)", migration.version, now());
      newlyApplied.push(migration.version);
    }
    return newlyApplied;
  });
}
