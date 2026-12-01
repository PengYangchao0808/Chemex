# DSH API brief — dsh-plugin-chemdata V0.1.0

Authoritative facts for the installed DeepSeek Harness (DSH) this GUI runs. No network used.

**Source tags**: `DOC:<file>:<line>` = dsh-doc skill reference, base dir
`<dsh-install>\resources\app.asar\dsh\node_modules\@deepseek-ai\dsh-agent-preset\skills\dsh-doc\`;
`PKG:<pkg>/<path>:<line>` = installed package under `...\app.asar\dsh\node_modules\@deepseek-ai\`;
`INSPECT` = live `cordis_inspect_query` result; `LIVE` = command run against this install;
`UNVERIFIED:` = unproven by doc, source, or inspection.

## 1. Version and compatibility range

- Installed: **`0.2.2-rc.5`** (`PKG:dsh/package.json:4` `@deepseek-ai/dsh-desktop-runtime`; `PKG:@deepseek-ai/dsh/package.json:4` CLI). Saved in `docs/DSH_VERSION.txt`.
- CLI engines: `node >=24.9.0` (`PKG:@deepseek-ai/dsh/package.json:183-185`); runtime reports `v24.21.0` (`LIVE`).
- Admission: a declared `engines.dsh` range **alone** decides; otherwise every `peerDependencies` range on `@deepseek-ai/dsh` / `@deepseek-ai/dsh-*` must match. Prereleases participate; empty/invalid ranges and `workspace:` values are incompatible (`PKG:@deepseek-ai/dsh-app-boot/README.md:54`).
- Precedent installed in this profile: `oh-my-dsh-slim@0.8.8` declares `"engines": {"node": ">=20", "dsh": ">=0.2.0-rc.2 <0.3.0-0"}` plus optional peers (`<dsh-home>\profiles\desktop\node_modules\oh-my-dsh-slim\package.json:53-66`). **Use** `"engines": { "dsh": ">=0.2.2-rc.5 <0.3.0-0" }`.

## 2. Installable local bundle anatomy

A bundle is a package whose `package.json` declares `dsh.bundle.patch`; the YAML patch inserts Loader rows. A Host-only bundle needs no dependencies, install scripts, or build tool (`DOC:host-plugin.md:3-27`).

```jsonc
// package.json
{
  "name": "dsh-plugin-chemdata", "version": "0.1.0", "private": true, "type": "module",
  "exports": { ".": "./index.js", "./client": "./client/client.js",
    "./locale/*.json": "./locale/*.json", "./icon": "./icon.svg" },
  "files": ["index.js", "client", "skills", "locale", "docs", "cordis.patch.yml", "icon.svg"],
  "engines": { "dsh": ">=0.2.2-rc.5 <0.3.0-0" },
  "dependencies": { "zod": "4.6.6" },
  "dsh": { "bundle": { "patch": "./cordis.patch.yml" },
           "client": { "platform": "web", "immediately": true,
                       "inject": ["@deepseek-ai/dsh-client-ui-conversation"] } }
}
```

- Host half = `exports["."]`, plain **ESM**; client half = `exports["./client"]`, a **classic script** calling `window.__ModuleLoader__.load(...)`, not an ESM module (templates copied to `docs/templates/`; `DOC:ui-plugin.md:3-9`).
- Patch dialect (`DOC:composition-reference.md:5-18`): `- insert: [{ id: chemdata, name: 'dsh-plugin-chemdata', config: {} }]`. A later patch replaces the whole `config` (no deep merge). Inserted relative `name:` paths anchor beside the patch file; absolute paths and `file:` URLs are accepted (`DOC:app-boot.md:69`).
- Plain un-built `.js` **is** loaded directly: the Host imports `index.js` as an ordinary Node ESM module, and the browser bundle is served verbatim from the `./client` export (`DOC:client-modules` README:34,43,59 — its "build first" rule is for this repo's compiled packages; the decoration template is proof for hand-written files).
- Display metadata is read without activating the plugin (`DOC:host-plugin.md:31-52`): `locale/en.json` with `meta.title`/`meta.description` (optional `meta.detail`), an icon export, complete checklist before install.
- Optional `export const Config` (schemastery) validates the row config at activation; inspect a live schema with `Config.listConfigs` (`INSPECT`; `DOC:host-plugin.md:58-66`).

## 3. Registering a Host Tool

`tools.register(definition: ToolDefinition, options?: { when? }): () => void` (`INSPECT host/Service` service `tools`).

- `ToolDefinition` = `{ name, description, parameters: <raw JSON Schema object>, output: { schema, render(args, value): ContentBlock[], presentationMeta? }, execute(args, exec): Promise<unknown> }`; `exec` (a `ToolRunContext`) carries `signal`, `agent`, `callId`. `run_code` is reserved.
- Registration is global by default (scoped when the registering context is scoped). Registering is enough: the registry feeds schemas into the model's tool list automatically (`PKG:@deepseek-ai/dsh-tools/README.md:30,116`). Text blocks are `{ type: 'text', text }` (`PKG:@deepseek-ai/dsh-tool-working-directory/src/index.ts:32`).
- Do **not** bare-import `@deepseek-ai/dsh-tools` to get `defineTool` (§9); raw `ToolDefinition` objects need no import.

```js
// index.js — complete minimal tool registration
import { fileURLToPath } from 'node:url'
export const inject = ['tools', 'subprocess']
export function apply(ctx) {
  ctx.effect(() => ctx.tools.register({
    name: 'chemdata_render',
    description: 'Render a molecule image with the bundled RDKit script.',
    parameters: {
      type: 'object', additionalProperties: false,
      properties: { smiles: { type: 'string' }, width: { type: 'integer', default: 600 } },
      required: ['smiles'],
    },
    output: {
      schema: { type: 'object', additionalProperties: false, properties: { path: { type: 'string' } }, required: ['path'] },
      render: (_args, value) => [{ type: 'text', text: value.path }],
    },
    async execute(args, exec) {
      const handle = ctx.subprocess.spawn({
        argv: ['<python>', fileURLToPath(new URL('skills/chemdata/scripts/render.py', import.meta.url)),
               '--smiles', args.smiles, '--width', String(args.width)],
        cwd: process.cwd(), stdio: { stdin: 'ignore', stdout: { maxBytes: 65536 }, stderr: { maxBytes: 65536 } },
        graceMs: 5000, signal: exec.signal,
      })
      const outcome = await handle.done
      const text = handle.collected.stdout.readFrom(0).text.trim()
      if (outcome.exitCode !== 0) throw new Error(handle.collected.stderr.readFrom(0).text)
      return { path: text }
    },
  }), 'chemdata: tools')
}
```

## 4. Registering a Skill from the bundle

`skills.register(skill: SkillRegistration): () => void` (`INSPECT host/Service` service `skills`).
`SkillRegistration` = `SkillDefinition` minus `invocation`/`provider`: required `name` (kebab-case), `description`, `content` (markdown body), `source` (string label); optional `whenToUse`, `path`, `resourceBase`, `metadata`, `invocation` (default both true), `provider` (default `runtime`). Host rows register into the global layer; same-name registrations are first-wins (`PKG:@deepseek-ai/dsh-skill/src/index.ts:84,94-100,439-460`).

Progressive references: `resourceBase: { kind: 'directory', path }` is rendered to the model as "Base directory for this skill: <path> … Resolve relative paths … Load referenced resources only as needed" (`PKG:@deepseek-ai/dsh-skill/src/index.ts:185-198`). A `skills/chemdata/SKILL.md` plus `references/` inside the installed package therefore works by absolute path.

```js
// index.js (add to the same apply)
import { readFile } from 'node:fs/promises'
import { fileURLToPath } from 'node:url'

// merge into the same module: one `inject` and one async `apply` (shown incrementally here)
export const inject = ['skills', 'tools']
export async function apply(ctx) {
  const dir = new URL('skills/chemdata/', import.meta.url)
  ctx.effect(() => ctx.skills.register({
    name: 'chemdata',
    description: 'RDKit-backed chemistry data work: render, normalize, R-group analysis.',
    whenToUse: 'When a task needs molecule rendering or chemistry normalization.',
    source: 'bundled',
    path: fileURLToPath(new URL('SKILL.md', dir)),
    resourceBase: { kind: 'directory', path: fileURLToPath(dir) },
    content: await readFile(new URL('SKILL.md', dir), 'utf8'),
  }), 'chemdata: skill')
}
```

Fallback if in-bundle registration is rejected: the filesystem provider discovers `<root>/<name>/SKILL.md` from `<projectRoot>/.dsh/skills`, `<projectRoot>/.agents/skills`, configured `customSkillDirs`, and `<dshHome>/skills` (`PKG:@deepseek-ai/dsh-skill-filesystem/README.md:36-56`) — a profile config change, not bundle content. The `skill` registry and `tool-skill` rows are mounted in the base bundle (`PKG:@deepseek-ai/dsh-base/cordis.patch.yml:312-319`).

## 5. Client UI surface (Review Workbench)

**Client inspection unavailable in this session**: `client/Slots.listSubTree`, `client/Service`, `client/Builtin`, `client/Theme` all timed out ("Open or reconnect the Harness page"). Slot facts below come from the installed generated catalog `PKG:@deepseek-ai/dsh-cordis-client-runner/src/client/slot-catalog.ts` and `DOC:slots.md`; re-run inspection from a page-connected session before final styling.

- Format: `window.__ModuleLoader__.load({ id: '<package name>', factory(require) { … } })`; only `require('react')` plus any `dsh.client.external` row is available; no imports of Harness Client packages (`UNVERIFIED` beyond the module table). Inside the factory return `{ inject: ['slots', 'connection'], apply(ctx) { … } }`; wrap every registration in `ctx.slots.inject(slotKey, () => ctx.slots.register(options, Component))` (`DOC:slots.md:26-27`).
- **Full page:** slot `main` — kind `keyed`, scope `root`, options `{ name: 'main', key: '<panel id>' }` (`key` required; `conversation` reserved). Declared by `client-ui-layout`; shipped occupants are Conversation, Plugin Manager, Schedule (`slot-catalog.ts` entry `key: 'main'`).
- **Nav entry:** slot `sidebar.panellist` — kind `list`, scope `root`, options `{ name, id, order?, label? }`, where **`id` must equal the `main` panel key**: "Each list id addresses the matching main panel; the sidebar owns the button" (`slot-catalog.ts` entry `key: 'sidebar.panellist'`). Programmatic selection: `ctx.layout.selectPanel(id)` (`DOC:ui-layout` README:36; `PKG:@deepseek-ai/dsh-client-ui-layout/src/client/index.ts:71-75`).
- **Host data:** new Remote namespaces need build-time `@Remote` codegen (`PKG:@deepseek-ai/dsh-api-remotes/README.md:56-79`). Use Connection RPC: Host `ctx.connection.rpc.handle('/chemdata', handler)`; Client `ctx.connection.rpc.call('/chemdata', 'reviews/list', payload, signal)` → `{ ok: true, value } | { ok: false, error }` (`INSPECT host connection`; `PKG:@deepseek-ai/dsh-client-connection/src/rpc.ts:294-310`). The client posts `POST chemdata/<endpoint>`; channel `/^\/[A-Za-z0-9._~-]+$/`, endpoint `/^[A-Za-z0-9_$.-]+$/` (`PKG:.../src/client/rpc.ts:11-12,48`). The installed `oh-my-dsh-slim` uses a lower-level `register(child, '/omds', handler)` because rc.2's `rpc.handle` cannot reach a sibling `webServer` (`...\oh-my-dsh-slim\lib\profile-transport.js:1-21`); our RPC-only use needs no `webServer`.
- Styling: only theme tokens `var(--dsw-alias-*)` (catalog examples `--dsw-alias-bg-layer-1`, `--dsw-alias-label-primary`); literal colors for artwork only; component-local `<style>` element unmounts with the component (`DOC:practices.md:34-35`; `DOC:ui-plugin.md:13`). `ctx.styles.insert(css)` appears in catalog notes but the service is `UNVERIFIED`. No iframe/HTML page; never replace the app root or write DOM outside the component (`DOC:practices.md:33`; `DOC:ui-plugin.md:12`).

```js
// client/client.js — full page + sidebar entry + one Host RPC read
window.__ModuleLoader__.load({
  id: 'dsh-plugin-chemdata',
  factory(require) {
    const React = require('react'); const h = React.createElement
    const ctxRef = { current: undefined }
    function Workbench() {
      const [rows, setRows] = React.useState([])
      React.useEffect(() => {
        const ac = new AbortController()
        ctxRef.current.connection.rpc.call('/chemdata', 'reviews/list', {}, ac.signal)
          .then(r => { if (r.ok) setRows(r.value.rows) }).catch(() => {})
        return () => ac.abort()
      }, [])
      return h('div', { style: { padding: 24, color: 'var(--dsw-alias-label-primary)' } },
        h('style', null, '.cdw-table{width:100%;border-collapse:collapse}'),
        h('h1', null, 'ChemData review workbench'),
        h('table', { className: 'cdw-table' }, rows.map(r =>
          h('tr', { key: r.id }, h('td', null, r.id), h('td', null, r.status)))))
    }
    return {
      inject: ['slots', 'connection'],
      apply(ctx) {
        ctxRef.current = ctx
        ctx.slots.inject('main', () => ctx.slots.register({ name: 'main', key: 'chemdata-review' }, Workbench))
        ctx.slots.inject('sidebar.panellist', () => ctx.slots.register(
          { name: 'sidebar.panellist', id: 'chemdata-review', order: 100, label: 'ChemData review' },
          () => h('span', { 'aria-hidden': true }, '⚗')))
      },
    }
  },
})
```

## 6. Plugin state persistence (review packages, review events)

- Use **`ctx.storageDomain`**: `open(spec): Promise<Domain>`; `domain.table(name)` → `KvTable` with sync `get/entries/keys/size` and async `put/delete/deleteMany/update`. Each write is durable before it resolves; one write chain per domain serializes writes; `domain/changed` fires after commit (`INSPECT`; `PKG:@deepseek-ai/dsh-storage-domain/README.md:12,49-58,88-90`).
- Mounted backend: `@deepseek-ai/dsh-storage-json` with `root: !!js dshHomePath('storages')` = `<dsh-home>\storages`, routed by `@deepseek-ai/dsh-storage-domain` `backend: json` (`PKG:@deepseek-ai/dsh-base/cordis.patch.yml:179-190`; `INSPECT host/Config.listConfigs` `storage-json`, `storage-domain`).
- On disk: `single` → `<root>/<domain>.json`; `per-record` → `<root>/<domain>/<table>/<key>.json`, key `[a-zA-Z0-9_-]+` (`PKG:@deepseek-ai/dsh-storage-json/README.md:56,80-90`). Publication = temp file + fsync + atomic rename (+ parent dir fsync on POSIX); an uncertain write (`unknown-state`) requires close+reopen (`PKG:@deepseek-ai/dsh-storage-json/README.md:56-60,75-77`).
- Domain/table names match `/^[a-z][a-z0-9_]*$/`; `version` non-negative integer; each table's `valueSchema` is a **zod** schema (zod `4.6.6` installed with DSH — declare it as a normal dependency); `per-record` suits review events, `single` a whole review package (`PKG:@deepseek-ai/dsh-storage/src/backend.ts`; `PKG:@deepseek-ai/dsh-storage-domain/src/spec.ts:107-163`).
- Do not append new Session event types for this data (`DOC:practices.md:21`).

```js
import { z } from 'zod'
const reviewEvent = z.object({ id: z.string(), packageId: z.string(), kind: z.string(),
  at: z.string(), actor: z.string(), payload: z.record(z.string(), z.unknown()) })
const spec = { name: 'chemdata_review', version: 1, layout: 'per-record',
               tables: { events: { valueSchema: reviewEvent } } }

export const inject = ['storageDomain']
export async function apply(ctx) {
  const domain = await ctx.storageDomain.open(spec)
  ctx.effect(() => () => domain.close(), 'chemdata: review domain')
  // expose via the Connection RPC handler in §5: append → table('events').put(key, event)
}
```

`UNVERIFIED:` a spec not built by `defineDomain` is accepted — `open` consumes the plain `DomainSpec`; `defineDomain` is a validation/identity helper (`PKG:@deepseek-ai/dsh-storage-domain/src/spec.ts:95-147`) and importing it would need a Host import (§9).

## 7. Install, activation, verification, rollback

- `plugin_manager` → `{ "action": "install_bundle", "target": "<checkout>" }`. A local absolute directory works (read from its own `package.json`); no registry/catalog entry required; git URL, tarball and registry specs use the same action (`DOC:plugin-development.md:3`; `PKG:@deepseek-ai/dsh-plugin-manager/README.md:50,60,77`). A directory install **links** the checkout, so `pnpm pack`/tarball is only for sharing (`DOC:host-plugin.md:36`). Every `plugin_manager` action needs danger-full-access or approval for that call (`PKG:@deepseek-ai/dsh-plugin-manager/README.md:31`), so this read-only research session cannot install.
- CLI alternative (no approval needed): `dsh.cmd plugin --profile desktop add <absolute-dir>` (`LIVE dsh --help`; shim in §8).
- Activation: a newly installed bundle can apply through HMR; **replacing** an installed package needs a restart to load fresh JS (`DOC:host-plugin.md:75`). Module roots are opt-in and the base sets `hmr.root: []` (`PKG:@deepseek-ai/dsh-base/cordis.patch.yml:31-32`), so expect a restart after code edits. `application`/`warnings` in the result decide whether the change is live (`DOC:plugin-development.md:20`).
- Verify: `plugin_manager list_bundles`; `Config.listConfigs` filtered by `name: "dsh-plugin-chemdata"` (returns `packageDir`); `Tool.listTools` for `chemdata_render`; `Service.listService` for `skills`/`tools`/`connection`; `dsh.cmd --profile desktop --dump-config`.
- Rollback: `plugin_manager {"action":"remove_bundle","target":"dsh-plugin-chemdata"}` or `dsh.cmd plugin --profile desktop remove dsh-plugin-chemdata`.
- Client half: a hand-written `./client` file needs **no Web artifact rebuild** — the Host serves the package export and derives revisions from file metadata (`DOC:client-modules` README:34,43,85). The "rebuild while `pnpm run dev:web`" note concerns the apps/web shell and compiled repo packages in a source checkout; with no watched HMR module root here, a changed `client.js` reaches the browser after the Host re-reads it (restart + page refresh).

## 8. Headless execution

**Available.** CLI shim (not on `PATH`): `<dsh-install>\resources\runtime\cli\bin\dsh.cmd`, which runs `DeepSeek Harness.exe` with `ELECTRON_RUN_AS_NODE=1` and `app.asar\dsh\node_modules\@deepseek-ai\dsh-desktop-host\lib\cli.js` (`LIVE`). `LIVE dsh.cmd --help` prints `Usage: dsh [--profile] <name>` with examples `dsh headless "run the tests"` and `dsh plugin --profile tui add <package>`. The `headless` profile exists at `<dsh-home>\profiles\headless` (`LIVE`).

```powershell
$dsh = '<dsh-install>\resources\runtime\cli\bin\dsh.cmd'
& $dsh headless "Render these SMILES and summarize"            # final answer on stdout
& $dsh headless --json - < task.txt > run.jsonl                # NDJSON events
& $dsh headless --session-id <id> --permission-mode workspace-write "…"   # resume
```

Options, exit codes and the NDJSON contract: `PKG:@deepseek-ai/dsh-headless/README.md:12,32-51,84-114`. Programmatic in-plugin alternative: `ctx.agents.create()` / `ctx.agentLoop.createAgent()` or the `subagents` service (`INSPECT`).

## 9. Constraints that would break plain `.js` + Python with no build

1. **Do not bare-import `@deepseek-ai/dsh-*` from a profile-installed package.** On packaged Desktop those packages live inside `app.asar` and are reached through the Host loader, so a bare import either fails or binds a different module instance (Service identity mismatch). The installed `oh-my-dsh-slim` documents this and resolves host modules with `ctx.loader.internal.import(specifier, base, {})` under `inject: ['loader']` (`...\oh-my-dsh-slim\preset\bridge.js:1-96`); this profile's `node_modules` has no `@deepseek-ai` directory (`LIVE`). Our design avoids the issue: raw `ToolDefinition`, `ctx.skills.register`, `ctx.connection.rpc.handle`, raw storage spec + normal `zod`.
2. **Client half is not ESM and has no bundler:** `client.js` must be the `window.__ModuleLoader__.load` classic script; no `import`/`export`, no JSX, no TypeScript. Only the shared module table and `dsh.client.external` rows are requireable; a self-contained chunk cannot synchronously require another relative `client*.js` (`DOC:client-modules` README:34,43,77-79).
3. **No build-time Remote codegen:** `ctx.remote.<namespace>` is assembly-generated; use Connection RPC or an exact Fetch route (`PKG:@deepseek-ai/dsh-api-remotes/README.md:56-79`).
4. **No iframe/HTML page** (theme tokens, dark mode, locale lost) and no DOM writes outside the component or into `document.body` (`DOC:practices.md:33-36`).
5. **No new Session event types**; keep review data in the storage domain (`DOC:practices.md:21`).
6. **Python:** Host plugin code runs in-process outside the workspace sandbox (`PKG:@deepseek-ai/dsh-plugin-manager/README.md:31`), so route Python through `ctx.subprocess.spawn({ argv, cwd, stdio, graceMs, signal, env })` (`INSPECT`) or `node:child_process`; use the absolute interpreter `<python>` because bare names resolve against a scrubbed `PATH`. Resolve script paths from the installed package (`import.meta.url`), never the repo checkout.
7. **Compatibility guard:** invalid/empty `engines.dsh` or unmet peer ranges block install and startup; `compatibility.json` exemptions are not a substitute for a correct range (`PKG:@deepseek-ai/dsh-app-boot/README.md:54-58`; `PKG:@deepseek-ai/dsh-plugin-manager/README.md:74-83`).
8. `UNVERIFIED:` exact `ctx.locale` API, `ctx.styles` service, live client slot registration, and theme-token list (client inspection timed out in this session).
