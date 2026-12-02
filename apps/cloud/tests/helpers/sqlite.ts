/**
 * `node:sqlite` adapter for the Durable Object storage interface.
 *
 * This is the test-only implementation of the exact two calls the state machine
 * uses in production (`ctx.storage.sql.exec` and `ctx.storage.transactionSync`).
 * It is a real SQL engine — same statements, same constraints, same rollback on
 * throw — so the state tests exercise the SQL the Durable Object will run, not a
 * hand-written emulation of it.
 */

import { DatabaseSync } from "node:sqlite";
import type { SqlCursor, SqlStorage, SqlValue, StorageLike } from "../../src/state/sql";

class Cursor<T> implements SqlCursor<T> {
  constructor(private readonly rows: T[]) {}
  toArray(): T[] {
    return this.rows;
  }
  one(): T {
    if (this.rows.length !== 1) throw new Error(`expected exactly one row, got ${this.rows.length}`);
    return this.rows[0] as T;
  }
}

export class MemoryStorage implements StorageLike {
  private readonly database: DatabaseSync;
  /** Number of `BEGIN`s issued — used to assert an operation is one transaction. */
  transactions = 0;
  readonly sql: SqlStorage;

  constructor() {
    this.database = new DatabaseSync(":memory:");
    this.database.exec("PRAGMA foreign_keys = ON");
    this.sql = {
      exec: <T>(query: string, ...bindings: SqlValue[]): SqlCursor<T> => {
        const statement = this.database.prepare(query);
        const rows = statement.all(...(bindings as never[])) as T[];
        return new Cursor(rows);
      },
    };
  }

  transactionSync<T>(fn: () => T): T {
    this.database.exec("BEGIN IMMEDIATE");
    this.transactions += 1;
    try {
      const value = fn();
      this.database.exec("COMMIT");
      return value;
    } catch (error) {
      this.database.exec("ROLLBACK");
      throw error;
    }
  }

  /** Direct row count helper for assertions that must see the raw SQL state. */
  count(table: "events" | "ops" | "live" | "papers" | "projection" | "claims"): number {
    const row = this.database.prepare(`SELECT COUNT(*) AS n FROM ${table}`).get() as { n: number };
    return row.n;
  }

  close(): void {
    this.database.close();
  }
}
