"""Generate and update the ChemEx Obsidian workbench host note.

The right-hand ChemEx workbench is an iframe embedded in
``03_obsidian_vault/审核工作台.md``.  Obsidian's readable-line-width mode caps
that note at ``--file-line-width: 700px`` and its reading renderer adds an
inline ``min-height`` / ``padding-bottom`` to the sizer, so the iframe ends up
narrow and the outer note scrolls.

This module owns the targeted fix:

* the note opts into a dedicated ``cssclasses: [chemex-workbench-host]``;
* the embed itself is ``iframe.chemex-workbench-embed``;
* a copy of ``chemex/static/chemex-workbench-host.css`` is installed as the
  Obsidian CSS snippet ``chemex-workbench-host`` and enabled in
  ``.obsidian/appearance.json``.  The snippet only touches that note's reading
  view and that iframe - readable line width and other iframes stay untouched.

``ensure_workbench_note(vault_dir, port=8765, ...)`` returns a change report
and is idempotent.  Existing custom frontmatter, other cssclasses and the
custom body outside the managed block are preserved.  Pass
``replace_body=True`` (CLI: ``--replace-body``) only when migrating the old
generated long-form note to the compact template.

Also runnable without touching ``chemex/cli.py``::

    python -m chemex.workbench_note --vault 03_obsidian_vault --port 8765
"""

from __future__ import annotations

import argparse
import html
import json
import os
import re
import sys
import tempfile
from pathlib import Path
from typing import Any, Iterable
from urllib.parse import urlsplit

NOTE_NAME = "审核工作台.md"
SNIPPET_NAME = "chemex-workbench-host"
HOST_CLASS = "chemex-workbench-host"
EMBED_CLASS = "chemex-workbench-embed"
HELP_CLASS = "chemex-workbench-help"
MANAGED_START = "<!-- chemex-workbench:managed:start -->"
MANAGED_END = "<!-- chemex-workbench:managed:end -->"
DEFAULT_PORT = 8765
LEGACY_PORTS = frozenset({8765})

_MANAGED_RE = re.compile(re.escape(MANAGED_START) + r".*?" + re.escape(MANAGED_END), re.DOTALL)
_IFRAME_TAG_RE = re.compile(r"<iframe\b[^>]*>(?:\s*</iframe>)?", re.IGNORECASE)
_TAG_ATTR_RE = re.compile(
    r"""([A-Za-z_:][-A-Za-z0-9_:.]*)\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s"'=<>`]+))"""
)
_EOL_RE = re.compile(r"\r\n|\n|\r")


class WorkbenchNoteError(RuntimeError):
    """Raised when the vault/note cannot be updated safely."""


def _validate_port(port: int) -> int:
    if isinstance(port, bool) or not isinstance(port, int) or not (1 <= port <= 65535):
        raise ValueError("port must be an integer between 1 and 65535")
    return port


def _validate_note_name(note_name: str) -> Path:
    rel = Path(note_name)
    if not note_name or rel.is_absolute() or rel.drive or ".." in rel.parts or rel.suffix.lower() != ".md":
        raise ValueError("note_name must be a relative .md path inside the vault")
    return rel


def _validate_snippet_name(snippet_name: str) -> str:
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]*", snippet_name or ""):
        raise ValueError("snippet_name may only contain letters, digits, '_' and '-'")
    return snippet_name


def _workbench_url(port: int) -> str:
    return f"http://127.0.0.1:{_validate_port(port)}/"


def _detect_eol(text: str) -> str:
    match = _EOL_RE.search(text)
    return match.group(0) if match else "\n"


def _split_frontmatter(text: str) -> tuple[str | None, str]:
    """Return (frontmatter_inner_or_None, body).

    ``body`` is exactly the text after the closing delimiter line, so existing
    formatting and blank lines are preserved by round-tripping it unchanged.
    """
    if text.startswith("\ufeff"):
        text = text[1:]
    lines = text.splitlines(keepends=True)
    if not lines or lines[0].strip() != "---":
        return None, text
    for index in range(1, len(lines)):
        if lines[index].strip() in {"---", "..."}:
            return "".join(lines[1:index]), "".join(lines[index + 1 :])
    return None, text


def _unique(values: Iterable[str]) -> list[str]:
    result: list[str] = []
    for value in values:
        if value and value not in result:
            result.append(value)
    return result


def _value_from_raw(raw: str) -> str:
    value = raw.strip()
    if not value:
        return ""
    if value[0] in "\"'":
        quote = value[0]
        out: list[str] = []
        index = 1
        while index < len(value):
            char = value[index]
            if char == "\\" and index + 1 < len(value):
                out.append(value[index + 1])
                index += 2
                continue
            if char == quote:
                break
            out.append(char)
            index += 1
        return "".join(out)
    return re.split(r"\s+#", value, maxsplit=1)[0].strip()


def _format_scalar(value: str) -> str:
    if re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]*", value) and value.lower() not in {
        "true",
        "false",
        "null",
        "yes",
        "no",
        "on",
        "off",
        "~",
    }:
        return value
    return json.dumps(value, ensure_ascii=False)


def _parse_flow_values(inner: str) -> list[str]:
    values: list[str] = []
    buffer: list[str] = []
    quote: str | None = None
    for char in inner:
        if quote is not None:
            buffer.append(char)
            if char == quote:
                quote = None
        elif char in "\"'":
            quote = char
            buffer.append(char)
        elif char == ",":
            value = _value_from_raw("".join(buffer))
            if value:
                values.append(value)
            buffer = []
        else:
            buffer.append(char)
    value = _value_from_raw("".join(buffer))
    if value:
        values.append(value)
    return values


def _ensure_cssclass(frontmatter_inner: str, eol: str, css_class: str) -> tuple[str, list[str], bool]:
    """Add ``css_class`` to the top-level ``cssclasses`` YAML key.

    Returns (new_frontmatter_inner, classes, changed).  Only the cssclasses
    entry is edited textually; every other frontmatter line is kept verbatim.
    """
    lines = frontmatter_inner.splitlines(keepends=True)
    plain = [line.rstrip("\r\n") for line in lines]
    for index, line in enumerate(plain):
        if not line or line[0] in " \t#":
            continue
        match = re.match(r"^([A-Za-z0-9_-]+)[ \t]*:[ \t]*(.*)$", line)
        if not match or match.group(1).lower() != "cssclasses":
            continue
        key = match.group(1)
        rest = match.group(2).strip()

        # Flow sequence: cssclasses: [one, two]
        if rest.startswith("[") and "]" in rest:
            end = rest.rfind("]")
            inside = rest[1:end]
            values = _parse_flow_values(inside)
            if css_class in values:
                return frontmatter_inner, _unique(values), False
            raw_inside = inside.rstrip()
            separator = ""
            if raw_inside:
                separator = " " if raw_inside.endswith(",") else ", "
            new_rest = "[" + raw_inside + separator + css_class + "]" + rest[end + 1 :]
            line_eol = lines[index][len(plain[index]) :] or eol
            lines[index] = line[: match.start(2)] + new_rest + line_eol
            return "".join(lines), _unique([*values, css_class]), True

        # Block sequence (or an empty value): cssclasses:\n  - one
        if rest == "" or rest.startswith("#"):
            scan = index + 1
            item_indent: str | None = None
            items: list[tuple[str, str]] = []
            last_item = -1
            while scan < len(plain):
                candidate = plain[scan]
                if candidate.strip() == "":
                    scan += 1
                    continue
                item_match = re.match(r"^([ \t]*)-(?:[ \t]+(.*?))?[ \t]*$", candidate)
                if item_match and (item_indent is None or item_match.group(1) == item_indent):
                    if item_indent is None:
                        item_indent = item_match.group(1)
                    raw = (item_match.group(2) or "").strip()
                    items.append((raw, _value_from_raw(raw)))
                    last_item = scan
                    scan += 1
                    continue
                if candidate.lstrip().startswith("#"):
                    scan += 1
                    continue
                break
            values = [value for _, value in items]
            if css_class in values:
                return frontmatter_inner, _unique(values), False
            indent = item_indent if item_indent is not None else "  "
            block_lines = [f"{key}:{eol}"]
            block_lines.extend(f"{indent}- {raw}{eol}" for raw, _ in items)
            block_lines.append(f"{indent}- {css_class}{eol}")
            replace_end = last_item + 1 if items else index + 1
            lines[index:replace_end] = block_lines
            return "".join(lines), _unique([*values, css_class]), True

        # Scalar value: cssclasses: custom -> convert to a block sequence.
        value = _value_from_raw(rest)
        if value == css_class:
            return frontmatter_inner, [value], False
        indent = "  "
        block_lines = [f"{key}:{eol}"]
        if value:
            block_lines.append(f"{indent}- {_format_scalar(value)}{eol}")
        block_lines.append(f"{indent}- {css_class}{eol}")
        lines[index : index + 1] = block_lines
        return "".join(lines), _unique([value, css_class]), True

    # No cssclasses key yet: append it after the existing frontmatter verbatim.
    new_frontmatter = frontmatter_inner
    if new_frontmatter and not new_frontmatter.endswith(("\n", "\r")):
        new_frontmatter += eol
    new_frontmatter += f"cssclasses:{eol}  - {css_class}{eol}"
    return new_frontmatter, [css_class], True


def build_workbench_block(port: int = DEFAULT_PORT, *, eol: str = "\n") -> str:
    """Return the managed help + iframe block (without a trailing newline)."""
    url = _workbench_url(port)
    lines = [
        MANAGED_START,
        f'<div class="{HELP_CLASS}" align="center">',
        f'  <a class="external-link chemex-workbench-open" href="{url}" target="_blank" rel="noopener">独立打开工作台</a>',
        '  <span class="chemex-workbench-sep">·</span>',
        '  <details class="chemex-workbench-details"><summary>连接帮助</summary>',
        '    <div class="chemex-workbench-help-body">无法连接时，请在本机项目根目录运行 <code>start_review.bat</code>（或 <code>python -m chemex editor</code>），再刷新本页；工作台只监听 <code>127.0.0.1</code>，人工确认仅能在本机审核工作台会话内完成。</div>',
        '    <div class="chemex-workbench-help-body"><strong>一体化双栏工作台：</strong>原文 PDF、无损高亮证据与审核字段在同一窗口联动；请点击上方入口链接，无需再与 <code>RXN-xxxxxx.md</code> 只读属性页分屏拼装。</div>',
        "  </details>",
        "</div>",
        "",
        f'<iframe class="{EMBED_CLASS}" src="{url}" title="ChemEx 人工审核工作台"></iframe>',
        MANAGED_END,
    ]
    return eol.join(lines)


def build_note_text(port: int = DEFAULT_PORT, *, eol: str = "\n") -> str:
    """Return a fresh compact host note (frontmatter + managed block)."""
    frontmatter = f"cssclasses:{eol}  - {HOST_CLASS}{eol}"
    return "---" + eol + frontmatter + "---" + eol + eol + build_workbench_block(port, eol=eol) + eol


def _tag_attr(tag: str, name: str) -> str:
    for match in _TAG_ATTR_RE.finditer(tag):
        if match.group(1).lower() == name:
            value = match.group(2) or match.group(3) or match.group(4) or ""
            return html.unescape(value)
    return ""


def _is_workbench_iframe(tag: str, port: int) -> bool:
    if EMBED_CLASS in _tag_attr(tag, "class").split():
        return True
    src = _tag_attr(tag, "src")
    if not src:
        return False
    try:
        parts = urlsplit(src)
        host = (parts.hostname or "").lower()
        if host not in {"127.0.0.1", "localhost", "::1"}:
            return False
        src_port = parts.port or (443 if parts.scheme == "https" else 80)
    except ValueError:
        return False
    if src_port in {port, *LEGACY_PORTS}:
        return True
    tag_lower = tag.lower()
    return "chemex" in tag_lower or "审核工作台" in tag or "工作台" in tag or "chemex" in src.lower()


def _update_body(body: str, port: int, eol: str, *, replace_body: bool) -> str:
    block = build_workbench_block(port, eol=eol)
    if replace_body:
        return block

    # Preferred path: replace the marker-delimited managed block in place.
    managed = list(_MANAGED_RE.finditer(body))
    if managed:
        pieces: list[str] = []
        cursor = 0
        for index, match in enumerate(managed):
            pieces.append(body[cursor : match.start()])
            if index == 0:
                pieces.append(block)
            cursor = match.end()
        pieces.append(body[cursor:])
        return "".join(pieces)

    # Migration path: swap the legacy workbench iframe for the managed block,
    # leaving custom prose and unrelated iframes exactly where they were.
    workbench_iframes = [match for match in _IFRAME_TAG_RE.finditer(body) if _is_workbench_iframe(match.group(0), port)]
    if workbench_iframes:
        pieces = []
        cursor = 0
        for index, match in enumerate(workbench_iframes):
            pieces.append(body[cursor : match.start()])
            if index == 0:
                pieces.append(block)
            cursor = match.end()
        pieces.append(body[cursor:])
        return "".join(pieces)

    # No managed block and no workbench iframe: append one, preserving all prose.
    stripped = body.rstrip("\r\n")
    if stripped.strip():
        return stripped + eol + eol + block
    return block


def _update_note_text(text: str, port: int, *, replace_body: bool = False) -> str:
    eol = _detect_eol(text)
    frontmatter, body = _split_frontmatter(text)
    had_frontmatter = frontmatter is not None
    if had_frontmatter:
        new_frontmatter, _, _ = _ensure_cssclass(frontmatter, eol, HOST_CLASS)
    else:
        new_frontmatter = f"cssclasses:{eol}  - {HOST_CLASS}{eol}"
    new_body = _update_body(body, port, eol, replace_body=replace_body)

    if had_frontmatter and not replace_body:
        new_text = "---" + eol + new_frontmatter + "---" + eol + new_body
    else:
        # New frontmatter (or a full body reset) gets a blank line after ---.
        new_text = "---" + eol + new_frontmatter + "---" + eol + eol + new_body
    if not new_text.endswith(("\n", "\r")):
        new_text += eol
    return new_text


def _read_text(path: Path) -> str:
    return path.read_bytes().decode("utf-8")


def _write_text_if_changed(path: Path, text: str) -> bool:
    data = text.encode("utf-8")
    try:
        if path.read_bytes() == data:
            return False
    except FileNotFoundError:
        pass
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_name, path)
    except BaseException:
        try:
            os.unlink(temp_name)
        except OSError:
            pass
        raise
    return True


def _load_appearance(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    if not path.is_file():
        raise WorkbenchNoteError(f"appearance path is not a file: {path}")
    raw = path.read_bytes().decode("utf-8-sig")
    if not raw.strip():
        return {}
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise WorkbenchNoteError(f"appearance.json is not valid JSON; refusing to overwrite it: {path}") from exc
    if not isinstance(data, dict):
        raise WorkbenchNoteError(f"appearance.json must contain a JSON object: {path}")
    return data


def _enabled_snippets(appearance: dict[str, Any], snippet_name: str) -> tuple[list[str], bool]:
    """Return (enabled list with snippet added, changed)."""
    raw = appearance.get("enabledCssSnippets")
    if raw is None:
        enabled: list[str] = []
    elif isinstance(raw, list):
        enabled = list(raw)
    elif isinstance(raw, str):
        enabled = [raw]
    else:
        raise WorkbenchNoteError("appearance.json enabledCssSnippets must be a list of snippet names")
    if snippet_name in enabled:
        return enabled, False
    enabled.append(snippet_name)
    return enabled, True


def _default_snippet_source() -> Path:
    return Path(__file__).resolve().parent / "static" / f"{SNIPPET_NAME}.css"


def ensure_workbench_note(
    vault_dir: str | os.PathLike[str],
    port: int = DEFAULT_PORT,
    *,
    note_name: str = NOTE_NAME,
    snippet_name: str = SNIPPET_NAME,
    install_snippet: bool = True,
    enable_snippet: bool = True,
    replace_body: bool = False,
    snippet_source: str | os.PathLike[str] | None = None,
) -> dict[str, Any]:
    """Create/update the ChemEx workbench host note and its opt-in CSS snippet.

    ``vault_dir`` is the Obsidian vault root; it is created if it does not
    exist yet (only the note, snippet and appearance paths are written).
    ``replace_body=True`` resets the note body to the compact managed template
    (used once to migrate the old generated long-form note); the default keeps
    custom body prose, custom frontmatter, and other cssclasses.

    The return value is a JSON-serialisable dict with paths, ``*_changed`` and
    ``*_created`` flags, ``changed``, ``snippet_enabled``,
    ``enabled_css_snippets``, ``url``, ``port`` and ``cssclasses``.
    """
    port = _validate_port(port)
    vault = Path(vault_dir).expanduser()
    if vault.exists() and not vault.is_dir():
        raise WorkbenchNoteError(f"vault path is not a directory: {vault}")
    vault.mkdir(parents=True, exist_ok=True)
    vault = vault.resolve()
    note_rel = _validate_note_name(note_name)
    _validate_snippet_name(snippet_name)

    note_path = vault / note_rel
    snippet_path = vault / ".obsidian" / "snippets" / f"{snippet_name}.css"
    appearance_path = vault / ".obsidian" / "appearance.json"

    # --- plan the note update before touching anything ---
    note_exists = note_path.exists()
    if note_exists and not note_path.is_file():
        raise WorkbenchNoteError(f"note path is not a file: {note_path}")
    old_note = _read_text(note_path) if note_exists else None
    new_note = _update_note_text(old_note, port, replace_body=replace_body) if note_exists else build_note_text(port)
    note_changed = (not note_exists) or new_note != old_note
    note_created = not note_exists

    # --- plan snippet install ---
    snippet_changed = False
    snippet_created = False
    snippet_text: str | None = None
    source_path: Path | None = None
    if install_snippet:
        source_path = Path(snippet_source).expanduser() if snippet_source is not None else _default_snippet_source()
        if not source_path.is_file():
            raise WorkbenchNoteError(f"snippet source does not exist: {source_path}")
        snippet_text = _read_text(source_path)
        snippet_exists = snippet_path.exists()
        snippet_created = not snippet_exists
        snippet_changed = snippet_created or snippet_path.read_bytes() != snippet_text.encode("utf-8")

    # --- plan appearance.json (validate before any write) ---
    appearance_exists = appearance_path.exists()
    appearance = _load_appearance(appearance_path)
    enabled_list, just_enabled = _enabled_snippets(appearance, snippet_name)
    appearance_changed = False
    new_appearance_text: str | None = None
    if enable_snippet and (just_enabled or "enabledCssSnippets" not in appearance):
        appearance = dict(appearance)
        appearance["enabledCssSnippets"] = enabled_list
        new_appearance_text = json.dumps(appearance, ensure_ascii=False, indent=2) + "\n"
        appearance_changed = True

    # --- apply ---
    if note_changed:
        _write_text_if_changed(note_path, new_note)
    if install_snippet and snippet_changed and snippet_text is not None:
        _write_text_if_changed(snippet_path, snippet_text)
    if appearance_changed and new_appearance_text is not None:
        _write_text_if_changed(appearance_path, new_appearance_text)

    return {
        "vault_dir": str(vault),
        "note_path": str(note_path),
        "note_changed": note_changed,
        "note_created": note_created,
        "snippet_path": str(snippet_path),
        "snippet_source": str(source_path) if source_path is not None else None,
        "snippet_changed": snippet_changed,
        "snippet_created": snippet_created,
        "appearance_path": str(appearance_path),
        "appearance_changed": appearance_changed,
        "appearance_created": appearance_changed and not appearance_exists,
        "snippet_enabled": snippet_name in enabled_list,
        "enabled_css_snippets": enabled_list,
        "changed": note_changed or snippet_changed or appearance_changed,
        "port": port,
        "url": _workbench_url(port),
        "cssclasses": [HOST_CLASS],
    }


def main(argv: list[str] | None = None) -> int:
    default_vault = Path(__file__).resolve().parents[2] / "03_obsidian_vault"
    parser = argparse.ArgumentParser(description="Create/update the ChemEx Obsidian workbench host note and CSS snippet.")
    parser.add_argument("--vault", default=str(default_vault), help="Obsidian vault root (default: repository 03_obsidian_vault)")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help="ChemEx workbench loopback port (default: 8765)")
    parser.add_argument("--note-name", default=NOTE_NAME, help="Relative note path inside the vault")
    parser.add_argument("--snippet-name", default=SNIPPET_NAME, help="CSS snippet base name (without .css)")
    parser.add_argument(
        "--replace-body",
        "--migrate-legacy",
        dest="replace_body",
        action="store_true",
        help="Reset the note body to the compact template (use once for the old long-form note)",
    )
    parser.add_argument("--no-snippet", dest="install_snippet", action="store_false", help="Do not install the CSS snippet file")
    parser.add_argument("--no-enable", dest="enable_snippet", action="store_false", help="Do not edit appearance.json")
    parser.add_argument("--json", action="store_true", help="Print the full change report as JSON")
    args = parser.parse_args(argv)

    try:
        result = ensure_workbench_note(
            args.vault,
            args.port,
            note_name=args.note_name,
            snippet_name=args.snippet_name,
            install_snippet=args.install_snippet,
            enable_snippet=args.enable_snippet,
            replace_body=args.replace_body,
        )
    except (WorkbenchNoteError, OSError, ValueError) as exc:
        print(f"chemex.workbench_note: {exc}", file=sys.stderr)
        return 2

    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        state = "changed" if result["changed"] else "unchanged"
        print(f"workbench note {state}: {result['note_path']}")
        print(f"snippet: {result['snippet_path']} (enabled={result['snippet_enabled']})")
        print(f"appearance: {result['appearance_path']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
