"""Patch src/tools.js: register the V0.1.6 subcommands (document index, registry build, evidence
semantic audit, and the reconstruction operators)."""
from __future__ import annotations

from pathlib import Path

PATH = Path("src/tools.js")
text = PATH.read_text(encoding="utf-8")

ENUMS = [
    (
        "const RECONSTRUCT_COMMANDS = ['assemble', 'assemble-batch', 'check', 'derive', 'stats']",
        "const RECONSTRUCT_COMMANDS = ['assemble', 'assemble-batch', 'check', 'derive', 'stats', 'bind', 'transfer', 'roundtrip', 'decompose']",
    ),
    (
        "const REGISTRY_COMMANDS = ['add-compound', 'lookup', 'add-reaction', 'conflicts', 'stats', 'export']",
        "const REGISTRY_COMMANDS = ['add-compound', 'lookup', 'add-reaction', 'conflicts', 'stats', 'export', 'build']",
    ),
    (
        "const EVIDENCE_COMMANDS = ['verify', 'record', 'list', 'audit']",
        "const EVIDENCE_COMMANDS = ['verify', 'record', 'list', 'audit', 'semantic-audit']",
    ),
    (
        "const DOCUMENT_COMMANDS = ['pages', 'text', 'search', 'render-page', 'crop', 'sha256', 'inspect']",
        "const DOCUMENT_COMMANDS = ['pages', 'text', 'search', 'render-page', 'crop', 'sha256', 'inspect', 'index-build', 'index-lookup', 'index-section', 'index-coverage']",
    ),
]
for old, new in ENUMS:
    assert old in text, old
    text = text.replace(old, new, 1)

# ---- chemdata_document: index-* flags -------------------------------------------------------
OLD = """        bbox: { type: 'string', description: 'Bounding box "x0,y0,x1,y1".' },
        password: { type: 'string', description: 'PDF password when the file is encrypted.' },
      },
      required: ['command'],
    },
    output: { schema: OUTPUT_SCHEMA, render: textRender },
    execute: guard(async (args, exec) => {
      const referenced = args.pdf || args.file || args.image
      if (referenced && !existsSync(referenced)) {
        return bad(fail('file_missing', `source file not found: ${referenced}`, { path: referenced, command: args.command }))
      }
      const argv = [args.command]
      pushFlag(argv, '--pdf', args.pdf)
      pushFlag(argv, '--file', args.file)
      pushFlag(argv, '--image', args.image)
      pushFlag(argv, '--page', args.page)
      pushFlag(argv, '--query', args.query)
      pushFlag(argv, '--max-matches', args.maxMatches)
      pushFlag(argv, '--out', args.out)
      pushFlag(argv, '--dpi', args.dpi)
      pushFlag(argv, '--bbox', args.bbox)
      pushFlag(argv, '--password', args.password)
      return fromPython(await python.run('document.py', argv, { signal: exec?.signal }))
    }),
  })"""
NEW = """        bbox: { type: 'string', description: 'Bounding box "x0,y0,x1,y1".' },
        password: { type: 'string', description: 'PDF password when the file is encrypted.' },
        index: { type: 'string', description: 'Path to a document_index.json (index-lookup / index-section / index-coverage).' },
        label: { type: 'string', description: 'Printed compound label to look up, e.g. 3a (index-lookup).' },
        kind: { type: 'string', description: 'Restrict index-lookup to figure|scheme|table|compound|procedure|page.' },
        scheme: { type: 'string', description: 'Source label to look up, e.g. "Scheme 1" (index-lookup).' },
        text: { type: 'string', description: 'Free-text query for index-lookup (bounded hits, not full text).' },
        maxHits: { type: 'integer', minimum: 1, description: 'index-lookup hit cap (default 10).' },
        snippetChars: { type: 'integer', minimum: 40, description: 'index-lookup snippet length cap (default 300).' },
        maxChars: { type: 'integer', minimum: 200, description: 'index-section text budget in characters.' },
        package: { type: 'string', description: 'ReviewPackage/reaction-package JSON for index-coverage.' },
        cacheDir: { type: 'string', description: 'Override the document index cache root.' },
        noCache: { type: 'boolean', description: 'Force a fresh index build and bypass the cache.' },
      },
      required: ['command'],
    },
    output: { schema: OUTPUT_SCHEMA, render: textRender },
    execute: guard(async (args, exec) => {
      const referenced = args.pdf || args.file || args.image || args.index
      if (referenced && !existsSync(referenced)) {
        return bad(fail('file_missing', `source file not found: ${referenced}`, { path: referenced, command: args.command }))
      }
      const argv = [args.command]
      pushFlag(argv, '--pdf', args.pdf)
      pushFlag(argv, '--file', args.file)
      pushFlag(argv, '--image', args.image)
      pushFlag(argv, '--page', args.page)
      pushFlag(argv, '--query', args.query)
      pushFlag(argv, '--max-matches', args.maxMatches)
      pushFlag(argv, '--out', args.out)
      pushFlag(argv, '--dpi', args.dpi)
      pushFlag(argv, '--bbox', args.bbox)
      pushFlag(argv, '--password', args.password)
      pushFlag(argv, '--index', args.index)
      pushFlag(argv, '--label', args.label)
      pushFlag(argv, '--kind', args.kind)
      pushFlag(argv, '--scheme', args.scheme)
      pushFlag(argv, '--text', args.text)
      pushFlag(argv, '--max-hits', args.maxHits)
      pushFlag(argv, '--snippet-chars', args.snippetChars)
      pushFlag(argv, '--max-chars', args.maxChars)
      pushFlag(argv, '--package', args.package)
      pushFlag(argv, '--cache-dir', args.cacheDir)
      pushBool(argv, '--no-cache', args.noCache)
      return fromPython(await python.run('document.py', argv, { signal: exec?.signal }))
    }),
  })"""
assert OLD in text
text = text.replace(OLD, NEW, 1)

# ---- chemdata_registry: build -----------------------------------------------------------------
OLD = """        reactionId: { type: 'string', description: 'Optional explicit reaction id.' },
      },
      required: ['command', 'path'],
    },
    output: { schema: OUTPUT_SCHEMA, render: textRender },
    execute: guard(async (args, exec) => {
      const argv = [args.command]
      pushFlag(argv, '--path', args.path)"""
NEW = """        reactionId: { type: 'string', description: 'Optional explicit reaction id.' },
        index: { type: 'string', description: 'Path to a document_index.json (build).' },
        out: { type: 'string', description: 'Output path for the compound registry (build).' },
        maxNames: { type: 'integer', minimum: 1, description: 'Cap on name candidates per compound (build).' },
        noOpsin: { type: 'boolean', description: 'Skip OPSIN name resolution (build).' },
      },
      required: ['command'],
    },
    output: { schema: OUTPUT_SCHEMA, render: textRender },
    execute: guard(async (args, exec) => {
      const argv = [args.command]
      pushFlag(argv, '--path', args.path)"""
assert OLD in text
text = text.replace(OLD, NEW, 1)

OLD = """      pushFlag(argv, '--reaction-id', args.reactionId)
      return fromPython(await python.run('registry.py', argv, { signal: exec?.signal }))"""
NEW = """      pushFlag(argv, '--reaction-id', args.reactionId)
      pushFlag(argv, '--index', args.index)
      pushFlag(argv, '--out', args.out)
      pushFlag(argv, '--max-names', args.maxNames)
      pushFlag(argv, '--no-opsin', args.noOpsin)
      return fromPython(await python.run('registry.py', argv, { signal: exec?.signal }))"""
assert OLD in text
text = text.replace(OLD, NEW, 1)

# ---- chemdata_evidence: semantic-audit --------------------------------------------------------
OLD = """        id: { type: 'string', description: 'Optional record id the evidence supports.' },
      },
      required: ['command'],
    },"""
NEW = """        id: { type: 'string', description: 'Optional record id the evidence supports.' },
        index: { type: 'string', description: 'Path to a document_index.json (semantic-audit).' },
        reactionId: { type: 'string', description: 'Optional reaction id the claim belongs to (semantic-audit).' },
      },
      required: ['command'],
    },"""
assert OLD in text
text = text.replace(OLD, NEW, 1)

OLD = """      pushFlag(argv, '--kind', args.kind)
      pushFlag(argv, '--id', args.id)
      return fromPython(await python.run('evidence.py', argv, { signal: exec?.signal }))"""
NEW = """      pushFlag(argv, '--kind', args.kind)
      pushFlag(argv, '--id', args.id)
      pushFlag(argv, '--index', args.index)
      pushFlag(argv, '--reaction-id', args.reactionId)
      return fromPython(await python.run('evidence.py', argv, { signal: exec?.signal }))"""
assert OLD in text
text = text.replace(OLD, NEW, 1)

PATH.write_text(text, encoding="utf-8")
print("tools.js patched")
