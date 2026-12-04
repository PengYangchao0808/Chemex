"""Align the host tool parameter descriptions with the implemented defaults."""
from __future__ import annotations

from pathlib import Path

PATH = Path("src/tools.js")
text = PATH.read_text(encoding="utf-8")

pairs = [
    (
        "snippetChars: { type: 'integer', minimum: 40, description: 'index-lookup snippet length cap (default 300).' },",
        "snippetChars: { type: 'integer', minimum: 40, description: 'index-lookup snippet length cap (default 240, hard cap 300).' },",
    ),
    (
        "kind: { type: 'string', description: 'Restrict index-lookup to figure|scheme|table|compound|procedure|page.' },",
        "kind: { type: 'string', description: 'Restrict index-lookup to scheme|figure|chart|table|procedure|compound|section|reference|text.' },",
    ),
]
for old, new in pairs:
    if old not in text:
        raise SystemExit(f"missing: {old[:60]}")
    text = text.replace(old, new, 1)
PATH.write_text(text, encoding="utf-8")
print("descriptions aligned")
