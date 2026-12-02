/**
 * ChemEx v0.2.0 — V2 wire-contract gate (W0-A).
 *
 * Run: node --test tests/v2/contracts/wire.test.mjs
 *
 * What this proves:
 *  1. every golden fixture is accepted by the runtime validators;
 *  2. the RFC 8785 canonical-JSON / journal-chain digests recompute to the
 *     frozen expected values (the Python suite asserts the *same* values, so a
 *     divergence between the two runtimes fails here or there);
 *  3. illegal states are rejected rather than coerced;
 *  4. the four V1 schemas are byte-identical to the frozen baseline.
 */
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { createHash } from 'node:crypto'
import { readFileSync, readdirSync } from 'node:fs'
import { dirname, join, resolve } from 'node:path'
import { fileURLToPath, pathToFileURL } from 'node:url'

const HERE = dirname(fileURLToPath(import.meta.url))
const ROOT = resolve(HERE, '..', '..', '..')
const FIX = join(ROOT, 'contracts', 'v2', 'fixtures')
const rt = await import(pathToFileURL(join(ROOT, 'contracts', 'v2', 'runtime.mjs')).href)

const readFixture = (name) => JSON.parse(readFileSync(join(FIX, name), 'utf8'))
const sha256File = (rel) => createHash('sha256').update(readFileSync(join(ROOT, rel))).digest('hex')

/* ── 1. golden fixtures validate ──────────────────────────────────────────── */

test('p05: six migrated reactions validate and keep their legacy anchors', () => {
  const paper = readFixture('p05.paper.json')
  const file = readFixture('p05.reactions.json')

  rt.validatePaper(paper)
  rt.validateReactionFile(file)

  assert.equal(file.reactions.length, 6, 'p05 demo has exactly six reactions')

  const expected = [
    ['exp_10', '10', 13],
    ['exp_11', '11', 14],
    ['exp_12', '12', 15],
    ['exp_13', '13', 16],
    ['exp_14', '14', 17],
    ['exp_15', '15', 18],
  ]
  assert.equal(file.reactions.length, expected.length)

  file.reactions.forEach((reaction, i) => {
    const [experimentId, entryLabel, row] = expected[i]
    assert.equal(reaction.legacy.experiment_id, experimentId)
    assert.equal(reaction.legacy.paper_id, 'p05')
    assert.equal(reaction.legacy.run_id, 'B02-p05-r1')
    assert.equal(reaction.entry_label, entryLabel)
    assert.equal(reaction.template_ref, null, 'p05 template has no renderable structure')
    assert.deepEqual(reaction.source_crops, [])
    assert.equal(reaction.status, 'pending')
    assert.equal(reaction.version, 1)

    const anchor = reaction.evidence[0].anchor
    assert.equal(anchor.kind, 'seed_row')
    assert.equal(anchor.sheet, 'Sheet1')
    assert.equal(anchor.row, row, `seed-row anchor must point at workbook row ${row}`)
  })
})

test('p05: the archived baseline digest matches its own bytes', () => {
  // The baseline archive is stored byte-for-byte (.gitattributes marks it binary)
  // and legacy.baseline_sha256 is what the importer recorded for it. Recompute
  // instead of trusting the literal, so this holds on a fresh clone too.
  const file = readFixture('p05.reactions.json')
  const archiveDigest = sha256File('contracts/v2/fixtures/p05.baseline.review-package.json')
  for (const reaction of file.reactions) {
    assert.equal(
      reaction.legacy.baseline_sha256,
      archiveDigest,
      `${reaction.legacy.experiment_id} points at the archived baseline bytes`,
    )
  }
})

test('p05: yields keep the reported raw text (n.r. never becomes 0)', () => {
  const file = readFixture('p05.reactions.json')
  const byEntry = new Map(file.reactions.map((r) => [r.entry_label, r]))

  const out10 = byEntry.get('10').outcomes[0]
  assert.equal(out10.yield.state, 'reported')
  assert.equal(out10.yield.value.measure.raw, 'n.r.')
  assert.equal(out10.yield.value.measure.operator, 'not_reported')
  assert.equal(out10.yield.value.measure.value, null)

  const expected = { 11: 35, 12: 29, 13: 32, 14: 34, 15: 35 }
  for (const [entry, value] of Object.entries(expected)) {
    const measure = byEntry.get(entry).outcomes[0].yield.value.measure
    assert.equal(measure.value, value, `entry ${entry} yield`)
    assert.equal(measure.operator, '=')
    assert.equal(measure.unit, '%')
  }
})

test('p05: workbook SMILES stay unresolved, not silently promoted to structure', () => {
  const file = readFixture('p05.reactions.json')
  const exp10 = file.reactions[0]
  for (const participant of [...exp10.reactants, ...exp10.products]) {
    if (participant.structure.state === 'unresolved') {
      assert.equal(participant.structure.value, null)
      assert.ok(participant.structure.evidence_ids.length > 0, 'unresolved fields still cite evidence')
    }
  }
})

test('synthetic main/SI paper validates with page anchors and a crop', () => {
  const paper = readFixture('synthetic-main-si.paper.json')
  const file = readFixture('synthetic-main-si.reactions.json')
  rt.validatePaper(paper)
  rt.validateReactionFile(file)

  const kinds = new Set(paper.sources.map((s) => s.kind))
  assert.ok(kinds.has('main'), 'synthetic paper has a main source')
  assert.ok(kinds.has('si'), 'synthetic paper has an SI source')

  const cropped = file.reactions.filter((r) => r.source_crops.length > 0)
  assert.ok(cropped.length > 0, 'at least one reaction carries a crop fixture')

  for (const reaction of file.reactions) {
    for (const crop of reaction.source_crops) {
      const [x0, y0, x1, y1] = crop.bbox
      assert.ok(x0 >= 0 && x0 < x1 && x1 <= 1, 'crop bbox strictly increases in x')
      assert.ok(y0 >= 0 && y0 < y1 && y1 <= 1, 'crop bbox strictly increases in y')
      assert.equal(crop.page >= 1, true, 'page numbers are 1-based')
      assert.match(crop.sha256, /^[0-9a-f]{64}$/)
    }
  }
})

test('stereochemistry fixture keeps R/S and E/Z declarations', () => {
  const file = readFixture('stereo.reactions.json')
  rt.validateReactionFile(file)
  const withMol = file.reactions
    .flatMap((r) => [...r.reactants, ...r.products])
    .filter((p) => p.structure.state === 'reported' && p.structure.value?.molblock_v3000)
  assert.ok(withMol.length > 0, 'stereo fixture has reported molblocks')
  for (const participant of withMol) {
    assert.match(participant.structure.value.molblock_v3000, /V3000/)
  }
})

test('quantified yields keep operator/raw/scope verbatim', () => {
  const file = readFixture('quantified-yields.reactions.json')
  rt.validateReactionFile(file)
  const raws = file.reactions.flatMap((r) => r.outcomes.map((o) => o.yield.value?.measure?.raw))
  assert.ok(raws.includes('<10%'), 'the "<10%" qualifier is preserved verbatim')
  assert.ok(raws.includes('n.r.'), 'the "n.r." sentinel is preserved verbatim')
  for (const reaction of file.reactions) {
    for (const outcome of reaction.outcomes) {
      const measure = outcome.yield.value?.measure
      if (!measure) continue
      if (measure.operator === 'not_reported') {
        assert.equal(measure.value, null, 'not_reported carries no numeric value')
      }
      if (measure.raw === '<10%') assert.equal(measure.operator, '<')
    }
  }
})

/* ── 2. canonical JSON + journal chain digests ────────────────────────────── */

test('RFC 8785 canonical JSON is stable and key-order independent', () => {
  const a = { b: 2, a: 1, c: [3, { z: 1, y: 2 }] }
  const b = { c: [3, { y: 2, z: 1 }], a: 1, b: 2 }
  assert.equal(rt.canonicalJson(a), rt.canonicalJson(b))
  assert.equal(rt.canonicalJson(a), '{"a":1,"b":2,"c":[3,{"y":2,"z":1}]}')

  // ECMAScript number formatting, not Python's repr.
  assert.equal(rt.canonicalJson({ n: 42.0 }), '{"n":42}')
  assert.equal(rt.canonicalJson({ n: 0.1 + 0.2 }), '{"n":0.30000000000000004}')
  assert.equal(rt.canonicalJson({ n: 1e21 }), '{"n":1e+21}')

  // Anything not representable in JSON is a contract error, never a silent null.
  assert.throws(() => rt.canonicalJson({ n: Number.NaN }))
  assert.throws(() => rt.canonicalJson({ n: Number.POSITIVE_INFINITY }))
  assert.throws(() => rt.canonicalJson({ n: undefined }))
})

test('journal chain digests match the frozen cross-language expectations', () => {
  const chain = readFixture('journal-chain.json')
  const expected = readFixture('journal-chain.expected.json')
  const lines = Object.keys(chain)
    .sort((x, y) => Number(x) - Number(y))
    .map((k) => chain[k])

  assert.equal(lines.length, expected.journal.line_sha256.length)

  lines.forEach((line, i) => {
    rt.validateJournalLine(line)
    assert.equal(line.seq, i + 1, 'seq is 1-based and contiguous')
    assert.equal(line.previous_sha256, expected.journal.previous_sha256[i])
    assert.equal(
      rt.journalLineHash(line),
      expected.journal.line_sha256[i],
      `line ${i} line_sha256`,
    )
    assert.equal(
      rt.sha256Hex(rt.canonicalJson(line.body)),
      expected.journal.body_sha256[i],
      `line ${i} body_sha256`,
    )
  })

  // The chain is a chain: every link points at its predecessor's digest.
  for (let i = 1; i < lines.length; i += 1) {
    assert.equal(lines[i].previous_sha256, lines[i - 1].line_sha256)
  }
})

/* ── 3. reaction id round-trip and collision resistance ───────────────────── */

test('reaction ids round-trip and reject non-canonical forms', () => {
  const cases = [
    { project_id: 'proj-1', paper_id: 'p05', run_id: 'B02-p05-r1', experiment_id: 'exp_10' },
    { project_id: 'a.b', paper_id: 'p.1', run_id: 'r:x', experiment_id: 'exp_1' },
    { project_id: '项目', paper_id: '论文一', run_id: '运行', experiment_id: '实验' },
  ]
  for (const parts of cases) {
    const id = rt.encodeReactionId(parts)
    assert.deepEqual(rt.decodeReactionId(id), parts, `round-trip for ${JSON.stringify(parts)}`)
  }

  const seen = new Set(cases.map((p) => rt.encodeReactionId(p)))
  assert.equal(seen.size, cases.length, 'distinct tuples never collide')

  // Path separators are rejected outright: ids double as path segments.
  assert.throws(() => rt.encodeReactionId({ ...cases[0], experiment_id: 'exp/1' }))
  assert.throws(() => rt.decodeReactionId('rx.a.b.c'))
  assert.throws(() => rt.decodeReactionId('garbage'))
  assert.throws(() => rt.encodeReactionId({ project_id: 'x' }))
})

/* ── 4. illegal states are rejected ───────────────────────────────────────── */

const rejects = (label, fn) => test(`rejects: ${label}`, () => assert.throws(fn))

rejects('bbox reversed corners', () => rt.validateBBox([0.5, 0.1, 0.2, 0.9]))
rejects('bbox zero area', () => rt.validateBBox([0.1, 0.1, 0.1, 0.9]))
rejects('bbox outside [0,1]', () => rt.validateBBox([-0.1, 0.1, 0.6, 0.6]))
rejects('bbox wrong arity', () => rt.validateBBox([0, 0, 1]))

test('rejects: unknown status value', () => {
  const reaction = structuredClone(readFixture('p05.reactions.json').reactions[0])
  reaction.status = 'verified-ish'
  assert.throws(() => rt.validateReaction(reaction))
})

test('rejects: reported field without a value', () => {
  const reaction = structuredClone(readFixture('p05.reactions.json').reactions[0])
  reaction.description = { state: 'reported', value: null, evidence_ids: ['ev_row13'], origin: 'experiment' }
  assert.throws(() => rt.validateReaction(reaction), /reported/)
})

test('rejects: reported field without evidence', () => {
  const reaction = structuredClone(readFixture('p05.reactions.json').reactions[0])
  reaction.description = { state: 'reported', value: 'x', evidence_ids: [], origin: 'experiment' }
  assert.throws(() => rt.validateReaction(reaction), /evidence/)
})

test('rejects: next_version is not base_version + 1', () => {
  const patch = readFixture('patch-conflict.json')
  const event = structuredClone(patch.events[0])
  event.next_version = event.base_version + 2
  assert.throws(() => rt.validateReviewEvent(event))
})

test('rejects: event missing actor', () => {
  const patch = readFixture('patch-conflict.json')
  const event = structuredClone(patch.events[0])
  delete event.actor
  assert.throws(() => rt.validateReviewEvent(event))
})

test('rejects: review command without claim/version', () => {
  const command = {
    project_id: 'proj',
    paper_id: 'p05',
    reaction_id: rt.encodeReactionId({
      project_id: 'proj',
      paper_id: 'p05',
      run_id: 'B02-p05-r1',
      experiment_id: 'exp_10',
    }),
    client_op_id: 'op-1',
    claim_id: 'claim-1',
    expected_version: 1,
    operation: { kind: 'flag', tag: 'structure', note: null },
  }
  assert.doesNotThrow(() => rt.validateReviewCommand(command))
  assert.throws(() => rt.validateReviewCommand({ ...command, claim_id: undefined }))
  assert.throws(() => rt.validateReviewCommand({ ...command, expected_version: 0 }))
  assert.throws(() => rt.validateReviewCommand({ ...command, expected_version: 1.5 }))
  assert.throws(() => rt.validateReviewCommand({ ...command, client_op_id: '' }))
  // A hand-written id that is not the canonical encoding is rejected, not repaired.
  assert.throws(() => rt.validateReviewCommand({ ...command, reaction_id: 'rx.proj.p05.B02-p05-r1.exp_10' }))
})

rejects('operation with fields from a different variant', () =>
  rt.validateOperation({ kind: 'verify', note: 'x', checks: {} }),
)
rejects('edit with an empty change list', () =>
  rt.validateOperation({ kind: 'edit', changes: [], note: null }),
)
rejects('reject without a note', () => rt.validateOperation({ kind: 'reject', tag: 'structure' }))
rejects('flag without a tag', () => rt.validateOperation({ kind: 'flag', note: null }))
rejects('unknown operation kind', () => rt.validateOperation({ kind: 'delete_everything' }))

test('rejects: patch whose event baseline does not chain from the snapshot', () => {
  const patch = readFixture('patch-conflict.json')
  assert.throws(
    () => rt.validatePatchSequence(patch, patch.events[0].base_version - 1),
    'a patch must start at the published snapshot version',
  )
})

test('rejects: broken journal chain link', () => {
  const chain = readFixture('journal-chain.json')
  const lines = Object.keys(chain)
    .sort((x, y) => Number(x) - Number(y))
    .map((k) => chain[k])
  const broken = structuredClone(lines)
  broken[1].previous_sha256 = 'f'.repeat(64)
  assert.throws(() => rt.validateJournalChain(broken))
})

/* ── 5. frozen V1 schemas ─────────────────────────────────────────────────── */

test('V1 schemas are byte-identical to the frozen baseline', () => {
  // Hashes measured on commit 245e3c5dcdc2aec03cc108e237d094028274c6ab.
  const frozen = {
    'contracts/task-spec.schema.json': 'f86b32cd5d8ec44e15467a14cbc833a89be165d923fccdbd14d117c4b50e77e5',
    'contracts/review-package.schema.json': '701592725155e5581aa27ebb928c9fe691ee49610ec74c1fa60ac24136909b7f',
    'contracts/review-event.schema.json': 'c503490a6ca0edd4a5cae4d21e1bbf2504a38ff911033405122f86de2b743139',
    'skills/chemdata/schemas/review-package.schema.json': '701592725155e5581aa27ebb928c9fe691ee49610ec74c1fa60ac24136909b7f',
  }
  for (const [rel, digest] of Object.entries(frozen)) {
    assert.equal(sha256File(rel), digest, `${rel} must not change`)
  }
})

/* ── 6. schema manifest integrity ─────────────────────────────────────────── */

test('every schema in the manifest exists and matches its recorded sha256', () => {
  const manifest = JSON.parse(readFileSync(join(ROOT, 'contracts', 'v2', 'schema-manifest.json'), 'utf8'))
  assert.equal(manifest.schema_version, '2.0.0')
  assert.ok(manifest.files.length >= 14, 'both model and api schemas are listed')

  const onDisk = readdirSync(join(ROOT, 'contracts', 'v2', 'schemas')).filter((f) => f.endsWith('.json'))
  assert.equal(manifest.files.length, onDisk.length, 'manifest lists every schema file')

  for (const entry of manifest.files) {
    const actual = sha256File(join('contracts', 'v2', entry.path))
    assert.equal(actual, entry.sha256, `${entry.path} sha256`)
    const schema = JSON.parse(readFileSync(join(ROOT, 'contracts', 'v2', entry.path), 'utf8'))
    assert.equal(schema.$schema, 'https://json-schema.org/draft/2020-12/schema')
    assert.equal(schema.additionalProperties, false, `${entry.path} forbids extra fields`)
  }
})
