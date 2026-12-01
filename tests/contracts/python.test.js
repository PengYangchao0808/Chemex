import test from 'node:test'
import assert from 'node:assert/strict'
import { mkdtempSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { createPython } from '../../src/python.js'

const FAKE_SCRIPTS = {
  'fake_ok.js': `
    const args = process.argv.slice(2)
    process.stdout.write(JSON.stringify({ ok: true, tool: 'fake', command: args[0] ?? '', data: { argv: args, value: 42 } }) + '\\n')
  `,
  'fake_error.js': `
    process.stderr.write(JSON.stringify({ ok: false, tool: 'fake', command: 'probe', error: { code: 'invalid_smiles', message: 'bad smiles', hint: 'check the SMILES' } }) + '\\n')
    process.exitCode = 1
  `,
  'fake_sleep.js': `
    setTimeout(() => process.stdout.write('{"ok":true,"data":{}}\\n'), 60000)
  `,
  'fake_garbage.js': `
    process.stdout.write('this is not JSON\\n')
  `,
}

function setup(timeoutMs = 5000) {
  const dir = mkdtempSync(join(tmpdir(), 'chemdata-py-'))
  for (const [name, content] of Object.entries(FAKE_SCRIPTS)) writeFileSync(join(dir, name), content, 'utf8')
  const python = createPython({ config: { pythonPath: process.execPath, timeoutMs }, scriptsDir: dir })
  return { dir, python }
}

test('a successful envelope is parsed into structured data', async () => {
  const { python } = setup()
  const result = await python.run('fake_ok.js', ['probe', '--answer', '42'])
  assert.equal(result.ok, true)
  assert.equal(result.data.value, 42)
  assert.deepEqual(result.data.argv, ['probe', '--answer', '42'])
  assert.equal(result.envelope.ok, true)
})

test('a missing interpreter becomes python_unavailable with the configured path', async () => {
  const dir = mkdtempSync(join(tmpdir(), 'chemdata-py-'))
  const missing = join(dir, 'no-such-python.exe')
  const python = createPython({ config: { pythonPath: missing, timeoutMs: 1000 }, scriptsDir: dir })
  assert.equal(python.status().available, false)
  const result = await python.run('fake_ok.js', [])
  assert.equal(result.ok, false)
  assert.equal(result.error.code, 'python_unavailable')
  assert.match(result.error.message, /no-such-python/)
})

test('a missing bundled script names the resolved path', async () => {
  const { dir, python } = setup()
  const result = await python.run('does_not_exist.py', [])
  assert.equal(result.ok, false)
  assert.equal(result.error.code, 'script_missing')
  assert.match(result.error.details.path, /does_not_exist\.py$/)
  assert.equal(result.error.details.scriptsDir, dir)
})

test('a typed Python error envelope is passed through with its code and hint', async () => {
  const { python } = setup()
  const result = await python.run('fake_error.js', [])
  assert.equal(result.ok, false)
  assert.equal(result.error.code, 'invalid_smiles')
  assert.equal(result.error.message, 'bad smiles')
  assert.equal(result.error.details.hint, 'check the SMILES')
  assert.equal(result.error.details.exitCode, 1)
})

test('unparseable stdout becomes output_invalid, never a fake success', async () => {
  const { python } = setup()
  const result = await python.run('fake_garbage.js', [])
  assert.equal(result.ok, false)
  assert.equal(result.error.code, 'output_invalid')
  assert.match(result.error.details.stdoutTail, /not JSON/)
})

test('a hung script is terminated and reported as timeout', async () => {
  const { python } = setup(400)
  const started = Date.now()
  const result = await python.run('fake_sleep.js', [])
  const elapsed = Date.now() - started
  assert.equal(result.ok, false)
  assert.equal(result.error.code, 'timeout')
  assert.ok(elapsed < 15_000, `timeout took ${elapsed} ms`)
})

test('an aborted signal becomes a structured aborted error', async () => {
  const { python } = setup()
  const controller = new AbortController()
  setTimeout(() => controller.abort(), 150)
  const result = await python.run('fake_sleep.js', [], { signal: controller.signal })
  assert.equal(result.ok, false)
  assert.ok(['aborted', 'timeout', 'spawn_failed'].includes(result.error.code), result.error.code)
})

test('requireFile reports a precise missing-path error', () => {
  const { dir, python } = setup()
  const missing = python.requireFile(join(dir, 'nope.pdf'), 'PDF')
  assert.equal(missing.code, 'file_missing')
  assert.match(missing.message, /nope\.pdf/)
  assert.equal(python.requireFile(join(dir, 'fake_ok.js'), 'file'), null)
})
