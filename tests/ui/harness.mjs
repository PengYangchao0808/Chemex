/**
 * tests/ui/harness.mjs — load the hand-written classic-script client half in
 * Node's `vm` with a stubbed `window.__ModuleLoader__` and a minimal React
 * shim. The client exposes its pure internals through
 * `globalThis.__CHEMDATA_TEST_HOOK__`; only those internals are tested here
 * (the React view itself is exercised by tests/ui/preview.html).
 */
import { readFile } from 'node:fs/promises';
import { fileURLToPath } from 'node:url';
import path from 'node:path';
import vm from 'node:vm';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../..');
export const CLIENT_PATH = path.join(ROOT, 'client', 'client.js');
export const PREVIEW_PATH = path.join(ROOT, 'tests', 'ui', 'preview.html');

/** Minimal React stand-in: element objects only; hooks must never run in tests. */
export function createReactShim() {
  function createElement(type, props) {
    const children = Array.prototype.slice.call(arguments, 2);
    return { $$typeof: 'react.element', type, props: props || {}, children };
  }
  function unsupportedHook(name) {
    return function () {
      throw new Error('React.' + name + ' must not run in the unit-test harness');
    };
  }
  return {
    createElement,
    Fragment: 'Fragment',
    useState: unsupportedHook('useState'),
    useEffect: unsupportedHook('useEffect'),
    useRef: unsupportedHook('useRef'),
    useMemo: unsupportedHook('useMemo'),
    useCallback: unsupportedHook('useCallback'),
  };
}

export async function loadClient(options = {}) {
  const code = await readFile(CLIENT_PATH, 'utf8');
  const React = createReactShim();
  let captured = null;
  let plugin = null;
  const sandbox = {
    console,
    setTimeout,
    clearTimeout,
    setInterval,
    clearInterval,
    URL,
    Blob: undefined,
    __CHEMDATA_TEST_HOOK__: function (api) { captured = api; },
    window: {},
  };
  if (options.hOverride) sandbox.window.__CHEMDATA_H__ = React.createElement;
  // Opt-in V0.2.0 workbench switch (see client.js `apply`); off by default.
  if (options.workbench) sandbox.window.__CHEMEX_WORKBENCH__ = options.workbench;
  if (options.workbenchUrl) sandbox.window.__CHEMEX_V2_URL__ = options.workbenchUrl;
  let reloads = 0;
  sandbox.window.location = { reload() { reloads += 1; } };
  sandbox.window.__ModuleLoader__ = {
    load: function (options) {
      if (!options || options.id !== 'dsh-plugin-chemdata') {
        throw new Error('unexpected module id: ' + (options && options.id));
      }
      plugin = options.factory(function (id) {
        if (id === 'react') return React;
        throw new Error('unexpected require: ' + id);
      });
    },
  };
  vm.createContext(sandbox);
  vm.runInContext(code, sandbox, { filename: CLIENT_PATH });
  if (!captured) throw new Error('client half did not call __CHEMDATA_TEST_HOOK__');
  if (!plugin || typeof plugin.apply !== 'function' || !Array.isArray(plugin.inject)) {
    throw new Error('client half did not return a DSH plugin object');
  }
  return { api: captured, plugin, reloads: () => reloads };
}

/** A minimal ReviewPackage skeleton for evidence/state tests. */
export function makePackage(overrides = {}) {
  const base = {
    schemaVersion: '0.1.0',
    paperId: 'p99',
    runId: 'B02-p99-r1',
    revision: 1,
    templates: [{ templateId: 'tpl_a', label: 'Test template', revision: 1 }],
    experiments: [],
    outcomes: [],
    evidence: [],
    coverage: [],
    flags: [],
    provenance: {
      modelId: 'test-model',
      skillVersion: '0.1.0',
      toolVersions: [],
      generatedToolRefs: [],
      createdAt: '2026-11-30T00:00:00Z',
    },
  };
  return Object.assign(base, overrides);
}

export function makeExperiment(overrides = {}) {
  const base = {
    experimentId: 'exp_1',
    paperId: 'p99',
    templateRef: 'tpl_a',
    entryLabel: '1',
    conditions: {
      temperature: { raw: '150', value: 150, operator: '=', unit: '°C' },
      time: { raw: '10 h', value: 10, operator: '=', unit: 'h' },
      solvent: [{ name: 'PhMe' }],
      concentration: { raw: '0.1M', value: 0.1, operator: '=', unit: 'mol/L' },
    },
    status: 'imported',
    evidenceRefs: [],
    flags: [],
    revision: 1,
  };
  return Object.assign(base, overrides);
}

export function makeOutcome(overrides = {}) {
  const base = {
    outcomeId: 'out_1',
    experimentId: 'exp_1',
    role: 'desired',
    yield: { raw: '35%', measure: { raw: '35%', value: 35, operator: '=', unit: '%' }, basis: 'not_reported', scope: 'not_reported' },
    status: 'machine',
    evidenceRefs: [],
  };
  return Object.assign(base, overrides);
}

/** Count every cell/text node in a renderer element tree (for preview tests). */
export function countNodes(node) {
  if (node === null || node === undefined || node === false) return 0;
  if (Array.isArray(node)) return node.reduce((total, child) => total + countNodes(child), 0);
  if (typeof node !== 'object') return 1;
  let total = 1;
  if (typeof node.type === 'function') {
    return 1 + countNodes(node.props && node.props.children);
  }
  const children = Array.isArray(node.children) ? node.children : [];
  for (const child of children) total += countNodes(child);
  return total;
}

/** Flatten the tree's visible text, matching the preview DOM renderer. */
export function textOf(node) {
  if (node === null || node === undefined || node === false) return '';
  if (Array.isArray(node)) return node.map(textOf).join('');
  if (typeof node !== 'object') return String(node);
  if (typeof node.type === 'function') return textOf(node.props && node.props.children);
  const children = Array.isArray(node.children) ? node.children : [];
  return children.map(textOf).join('');
}
