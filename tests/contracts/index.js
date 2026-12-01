/**
 * Directory entry so `node --test tests/contracts` resolves on newer Node
 * versions (which treat positional paths as modules, not scan roots).
 * Each imported file registers its own node:test cases.
 */
import './schema.test.js'
import './store.test.js'
import './python.test.js'
import './storage-open.test.js'
import './plugin.test.js'
