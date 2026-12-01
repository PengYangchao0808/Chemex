import test from 'node:test'
import assert from 'node:assert/strict'
import { describeOpenError, openStore } from '../../src/store.js'

/**
 * Minimal stand-in for the installed storage-domain facility, including its two
 * double-open error surfaces:
 *  - DomainError('already-open') while the domain name is still reserved,
 *  - a plain Error from the json backend while the Kv unit handle is live.
 */
function makeFacility({ get = true, errorFor = null, closeRejects = false } = {}) {
  const state = { live: null, maxLive: 0, opens: 0, closes: 0, closeErrors: [] }
  const facility = {
    async open() {
      state.opens += 1
      if (errorFor) {
        const error = errorFor(state, state.opens)
        if (error) throw error
      }
      if (state.live) throw new Error(`unit 'chemdata_review' is already open; a unit has exactly one live handle`)
      state.live = {
        closed: false,
        async close() {
          state.closes += 1
          if (closeRejects) {
            const error = new Error("domain 'chemdata_review' is closed")
            error.code = 'closed'
            state.closeErrors.push(error)
            throw error
          }
          state.live = null
          this.closed = true
        },
      }
      state.maxLive = Math.max(state.maxLive, state.live ? 1 : 0)
      return state.live
    },
    get() {
      return get ? state.live ?? undefined : undefined
    },
  }
  return { facility, state }
}

const codedAlreadyOpen = () => new Error("domain 'chemdata_review' is already open")
const withCode = (message, code = 'already-open') => Object.assign(new Error(message), { name: 'DomainError', code })

test('coded already-open is recovered by closing the live handle and retrying', async () => {
  const { facility, state } = makeFacility()
  // Simulate a stale previous-fiber domain: live handle exists and the coded
  // domain-level already-open error is thrown on the first attempt.
  state.live = {
    closed: false,
    async close() {
      state.closes += 1
      state.live = null
    },
  }
  let first = true
  const originalOpen = facility.open
  facility.open = async () => {
    if (first) {
      first = false
      throw withCode(codedAlreadyOpen().message, 'already-open')
    }
    state.live = {
      closed: false,
      async close() {
        state.closes += 1
        state.live = null
      },
    }
    return state.live
  }

  const opened = await openStore(facility)
  assert.ok(opened.store)
  assert.equal(opened.attempts.length, 1)
  assert.equal(opened.attempts[0].openError.code, 'already-open')
  assert.equal(state.closes, 1, 'the stale domain must be closed exactly once')
  assert.ok(originalOpen)
})

test('backend-style plain "already open" error without a code is recovered by retry', async () => {
  const { facility } = makeFacility({ get: false })
  let attempts = 0
  const original = facility.open
  facility.open = async () => {
    attempts += 1
    if (attempts === 1) throw new Error("unit 'chemdata_review' is already open; a unit has exactly one live handle")
    return original()
  }
  const opened = await openStore(facility)
  assert.ok(opened.store)
  assert.equal(opened.attempts.length, 1)
  assert.equal(opened.attempts[0].openError.code, null)
  assert.equal(attempts, 2)
})

test('a get() that returns nothing still retries once', async () => {
  const { facility } = makeFacility({ get: true })
  let attempts = 0
  const original = facility.open
  facility.open = async () => {
    attempts += 1
    if (attempts === 1) throw withCode("domain 'chemdata_review' is already open", 'already-open')
    return original()
  }
  const opened = await openStore(facility)
  assert.ok(opened.store)
  assert.equal(attempts, 2)
})

test('a permanently failing open degrades with the captured code instead of crashing', async () => {
  const invalidRecord = withCode("domain 'chemdata_review': record 'pkg_x' in table 'review_packages' failed schema validation", 'invalid-record')
  const { facility } = makeFacility({ errorFor: () => invalidRecord })
  await assert.rejects(
    () => openStore(facility),
    error =>
      error.code === 'storage_open_failed' &&
      error.details.openError.code === 'invalid-record' &&
      error.details.openError.name === 'DomainError' &&
      error.details.attempts.length === 2 &&
      /failed schema validation/.test(error.details.openError.message),
  )
})

test('an always-already-open facility ends with storage_open_failed and both captured errors', async () => {
  const { facility } = makeFacility({ get: true, closeRejects: true })
  facility.open = async () => {
    throw withCode("domain 'chemdata_review' is already open", 'already-open')
  }
  // A live handle whose close rejects: recovery records the close error.
  const live = {
    async close() {
      const error = new Error("domain 'chemdata_review' is closed")
      error.code = 'closed'
      throw error
    },
  }
  facility.get = () => live
  await assert.rejects(
    () => openStore(facility),
    error =>
      error.code === 'storage_open_failed' &&
      error.details.openError.code === 'already-open' &&
      error.details.closeError.code === 'closed',
  )
})

test('two concurrent opens in one process never leave two live handles', async () => {
  const { facility, state } = makeFacility({ get: true })
  const results = await Promise.all([openStore(facility), openStore(facility)])
  assert.equal(results.length, 2)
  assert.ok(results.every(result => result.store))
  assert.equal(state.maxLive, 1, 'the second apply must not open a second live domain')
})

test('describeOpenError is serializable and keeps code/name/message', () => {
  const described = describeOpenError(withCode('boom', 'already-open'))
  assert.deepEqual({ ...described }, { name: 'DomainError', code: 'already-open', message: 'boom' })
  assert.equal(describeOpenError(undefined).message, 'unknown storage-open failure')
})
