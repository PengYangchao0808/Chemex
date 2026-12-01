/**
 * Directory entry so `node --test tests/review` resolves on newer Node
 * versions (which treat positional paths as modules, not scan roots).
 * Each imported file registers its own node:test cases.
 */
import './review.test.js'
import './feedback.test.js'
import './export.test.js'
import './rpc.test.js'
