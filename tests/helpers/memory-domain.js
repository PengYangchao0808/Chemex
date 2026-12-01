/**
 * In-memory stand-in for one DSH storage domain.
 *
 * It mirrors the `KvTable` contract exactly (sync reads, async durable writes,
 * snapshot iterators) so src/store.js can be tested without a running Host.
 * Like the real per-record backend, values are stored as detached copies.
 */

function makeTable() {
  const records = new Map()
  return {
    get(key) {
      return records.get(key)
    },
    entries() {
      return [...records.entries()][Symbol.iterator]()
    },
    keys() {
      return [...records.keys()][Symbol.iterator]()
    },
    get size() {
      return records.size
    },
    async put(key, value) {
      records.set(key, structuredClone(value))
    },
    async delete(key) {
      return records.delete(key)
    },
    async deleteMany(keys) {
      let removed = 0
      for (const key of new Set(keys)) {
        if (records.delete(key)) removed += 1
      }
      return removed
    },
    async update(key, fn) {
      if (!records.has(key)) throw new Error(`missing record '${key}'`)
      const next = fn(records.get(key))
      records.set(key, next)
      return next
    },
  }
}

export function createMemoryDomain(name = 'chemdata_review') {
  const tables = new Map()
  return {
    name,
    table(tableName) {
      if (!tables.has(tableName)) tables.set(tableName, makeTable())
      return tables.get(tableName)
    },
    global: {
      get() {
        throw new Error('no global declared')
      },
      async set() {
        throw new Error('no global declared')
      },
    },
    async close() {},
  }
}
