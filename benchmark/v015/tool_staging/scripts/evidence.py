"""evidence -- verbatim-quote verification and evidence bookkeeping (pypdf).

Every value the ChemData agent reports should be traceable to text printed in
the source PDF.  `verify` normalises whitespace and checks whether a quote is a
verbatim substring of the extracted page text; when it is not, a word-sequence
difflib ratio over candidate windows decides whether the quote is *partial*
(>= 0.85) and returns the closest page fragment, so a near-verbatim quote is
distinguishable from an invented one.

CLI:
    python evidence.py verify --pdf paper.pdf --page 1 \
        --quote "a broad substrate scope" --json
    python evidence.py record --path evidence.json --pdf paper.pdf --page 1 \
        --quote "..." --kind reaction --id R1 --json
"""

from __future__ import annotations

import difflib
import io
import json
import logging
import os
import re
from typing import Any

from _common import (
    ChemDataError,
    dumps,
    main,
    parse_argv,
    read_bytes,
    read_text,
    require_option,
    sha256_bytes,
    write_bytes,
)

try:  # pypdf is installed in the benchmark environment
    from pypdf import PdfReader
except ImportError:  # pragma: no cover - reported as provider_not_configured
    PdfReader = None  # type: ignore[assignment]

TOOL = "evidence"
SCHEMA = "chemdata.evidence/1"
SUBCOMMANDS = ("verify", "record", "list", "audit")
_KINDS = frozenset({"reaction", "condition", "structure", "yield"})
_PARTIAL_THRESHOLD = 0.85
_SNIPPET_LIMIT = 300
_WHITESPACE = re.compile(r"\s+")

# pypdf logs recoverable warnings to stderr; the CLI contract requires stderr to
# carry only the JSON error envelope, so keep its logger quiet.
logging.getLogger("pypdf").setLevel(logging.ERROR)

_PAGE_CACHE: dict[tuple[str, int], str] = {}
_PDF_BYTES_CACHE: dict[str, bytes] = {}


# ---------------------------------------------------------------------------
# PDF text access
# ---------------------------------------------------------------------------
def _normalise_text(text: str) -> str:
    return _WHITESPACE.sub(" ", text or "").strip()


def _pdf_bytes(path: str) -> bytes:
    key = os.path.abspath(path)
    if key not in _PDF_BYTES_CACHE:
        _PDF_BYTES_CACHE[key] = read_bytes(path, what="PDF")
    return _PDF_BYTES_CACHE[key]


def _page_text(pdf_path: str, page: int) -> str:
    if PdfReader is None:
        raise ChemDataError(
            "provider_not_configured",
            "pypdf is not installed, so PDF text extraction is unavailable",
            hint="install pypdf (pip install pypdf) and rerun",
        )
    key = (os.path.abspath(pdf_path), page)
    if key in _PAGE_CACHE:
        return _PAGE_CACHE[key]
    data = _pdf_bytes(pdf_path)
    try:
        reader = PdfReader(io.BytesIO(data))
    except Exception as exc:  # noqa: BLE001 - malformed/encrypted PDFs land here
        raise ChemDataError(
            "missing_input",
            f"cannot read PDF {pdf_path}: {exc}",
            hint="check the file is a valid, unencrypted PDF",
        ) from exc
    page_count = len(reader.pages)
    if page < 1 or page > page_count:
        raise ChemDataError(
            "missing_input",
            f"page {page} is outside the PDF (pages 1..{page_count})",
            hint=f"pass a 1-based page number between 1 and {page_count}",
        )
    try:
        extracted = reader.pages[page - 1].extract_text() or ""
    except Exception as exc:  # noqa: BLE001
        raise ChemDataError(
            "missing_input",
            f"cannot extract text from page {page} of {pdf_path}: {exc}",
            hint="the page may be an image scan without a text layer",
        ) from exc
    normalised = _normalise_text(extracted)
    _PAGE_CACHE[key] = normalised
    return normalised


# ---------------------------------------------------------------------------
# Quote matching
# ---------------------------------------------------------------------------
def _best_window(quote: str, page: str) -> tuple[float, str]:
    """Best word-sequence difflib ratio over windows aligned on matching blocks."""
    quote_words = quote.split()
    page_words = page.split()
    fallback = " ".join(page_words[:60])[:_SNIPPET_LIMIT]
    if not quote_words or not page_words:
        return 0.0, fallback
    if len(quote_words) >= len(page_words):
        candidate = " ".join(page_words)
        ratio = difflib.SequenceMatcher(None, quote, candidate).ratio()
        return round(float(ratio), 4), candidate[:_SNIPPET_LIMIT]
    matcher = difflib.SequenceMatcher(
        None, quote_words, page_words, autojunk=False
    )
    blocks = [block for block in matcher.get_matching_blocks() if block.size]
    if not blocks:
        return 0.0, fallback
    blocks.sort(key=lambda block: -block.size)
    count = len(quote_words)
    lengths = sorted({max(1, count - 2), count, count + 2})
    starts: set[int] = set()
    for block in blocks[:8]:
        base = block.b - block.a
        for shift in (-2, -1, 0, 1, 2):
            start = base + shift
            if start < 0:
                start = 0
            if start + count > len(page_words):
                start = max(0, len(page_words) - count)
            starts.add(start)
    best_ratio = 0.0
    best_window = fallback
    for start in sorted(starts):
        for length in lengths:
            if start + length > len(page_words):
                continue
            candidate = " ".join(page_words[start : start + length])
            ratio = difflib.SequenceMatcher(None, quote, candidate).ratio()
            if ratio > best_ratio:
                best_ratio = float(ratio)
                best_window = candidate
    return round(best_ratio, 4), best_window[:_SNIPPET_LIMIT]


def verify_quote(pdf_path: str, page: int, quote: str) -> dict[str, Any]:
    normalised_quote = _normalise_text(quote)
    if not normalised_quote:
        raise ChemDataError(
            "missing_input",
            "empty quote",
            hint="pass the verbatim text to verify, e.g. --quote \"a broad substrate scope\"",
        )
    page_text = _page_text(pdf_path, page)
    payload: dict[str, Any] = {
        "supported": False,
        "partial": False,
        "pageNumber": page,
        "quoteLength": len(normalised_quote),
        "ratio": 0.0,
        "bestSnippet": page_text[:_SNIPPET_LIMIT],
        "reason": "no_match",
    }
    index = page_text.find(normalised_quote)
    if index >= 0:
        payload.update(
            {
                "supported": True,
                "ratio": 1.0,
                "bestSnippet": page_text[index : index + len(normalised_quote)][
                    :_SNIPPET_LIMIT
                ],
                "reason": "verbatim_match",
            }
        )
        return payload
    ratio, snippet = _best_window(normalised_quote, page_text)
    partial = ratio >= _PARTIAL_THRESHOLD
    payload.update(
        {
            "partial": partial,
            "ratio": ratio,
            "bestSnippet": snippet,
            "reason": "partial_match" if partial else "no_match",
        }
    )
    return payload


# ---------------------------------------------------------------------------
# Evidence document storage
# ---------------------------------------------------------------------------
def _empty_document() -> dict[str, Any]:
    return {"schema": SCHEMA, "records": []}


def _load(path: str) -> dict[str, Any]:
    if not os.path.isfile(path):
        return _empty_document()
    try:
        document = json.loads(read_text(path, what="evidence file"))
    except json.JSONDecodeError as exc:
        raise ChemDataError(
            "missing_input",
            f"evidence file {path} is not valid JSON: {exc}",
            hint="fix the JSON or delete the file to start over",
        ) from exc
    if not isinstance(document, dict) or not isinstance(
        document.get("records"), list
    ):
        raise ChemDataError(
            "missing_input",
            f"evidence file {path} must contain {{'schema', 'records'}}",
            hint="delete the file to start over",
        )
    if document.get("schema") not in (None, SCHEMA):
        raise ChemDataError(
            "missing_input",
            f"evidence file {path} has schema {document.get('schema')!r}",
            hint=f"expected schema {SCHEMA!r}",
        )
    document["schema"] = SCHEMA
    return document


def _save(path: str, document: dict[str, Any]) -> None:
    write_bytes(path, (dumps(document) + "\n").encode("utf-8"))


def _totals(document: dict[str, Any]) -> dict[str, int]:
    records = document.get("records") or []
    supported = sum(1 for record in records if record.get("supported"))
    partial = sum(
        1
        for record in records
        if record.get("partial") and not record.get("supported")
    )
    return {
        "records": len(records),
        "supported": supported,
        "partial": partial,
        "unsupported": len(records) - supported - partial,
    }


# ---------------------------------------------------------------------------
# CLI helpers
# ---------------------------------------------------------------------------
def _int_option(options: dict[str, Any], flag: str, what: str) -> int:
    value = options.get(flag)
    if value is None or value == "":
        raise ChemDataError(
            "missing_input",
            f"missing {what}",
            hint=f"pass {flag} <integer>, e.g. {flag} 1",
        )
    try:
        return int(str(value).strip())
    except ValueError as exc:
        raise ChemDataError(
            "missing_input",
            f"{flag} must be an integer, got {value!r}",
            hint=f"pass a 1-based page number, e.g. {flag} 1",
        ) from exc


def _path_option(options: dict[str, Any]) -> str:
    return str(
        require_option(
            options, "--path", what="evidence path", example="--path evidence.json"
        )
    )


# ---------------------------------------------------------------------------
# Commands
# ---------------------------------------------------------------------------
def _handle_verify(options: dict[str, Any]) -> dict[str, Any]:
    pdf = str(
        require_option(
            options, "--pdf", what="PDF path", example="--pdf paper.pdf"
        )
    )
    page = _int_option(options, "--page", "page number")
    quote = str(
        require_option(
            options, "--quote", what="verbatim quote", example='--quote "a broad substrate scope"'
        )
    )
    return verify_quote(pdf, page, quote)


def _handle_record(options: dict[str, Any]) -> dict[str, Any]:
    path = _path_option(options)
    pdf = str(
        require_option(
            options, "--pdf", what="PDF path", example="--pdf paper.pdf"
        )
    )
    page = _int_option(options, "--page", "page number")
    quote = str(
        require_option(
            options, "--quote", what="verbatim quote", example='--quote "a broad substrate scope"'
        )
    )
    kind = str(options.get("--kind") or "reaction")
    if kind not in _KINDS:
        raise ChemDataError(
            "missing_input",
            f"unknown evidence kind {kind!r}",
            hint="kind must be one of: " + ", ".join(sorted(_KINDS)),
        )
    record_id = options.get("--id")
    document = _load(path)
    normalised_quote = _normalise_text(quote)
    for existing in document["records"]:
        if (
            existing.get("id") == record_id
            and existing.get("page") == page
            and _normalise_text(str(existing.get("quote") or "")) == normalised_quote
        ):
            return {"record": existing, "totals": _totals(document)}
    verification = verify_quote(pdf, page, quote)
    record = {
        "id": record_id,
        "kind": kind,
        "page": page,
        "quote": quote,
        "supported": verification["supported"],
        "partial": verification["partial"],
        "ratio": verification["ratio"],
        "pdfSha256": sha256_bytes(_pdf_bytes(pdf)),
    }
    document["records"].append(record)
    _save(path, document)
    return {"record": record, "totals": _totals(document)}


def _handle_list(options: dict[str, Any]) -> dict[str, Any]:
    document = _load(_path_option(options))
    return {"records": document["records"], "totals": _totals(document)}


def _handle_audit(options: dict[str, Any]) -> dict[str, Any]:
    document = _load(_path_option(options))
    records = document["records"]
    supported = sum(1 for record in records if record.get("supported"))
    partial = sum(
        1 for record in records if record.get("partial") and not record.get("supported")
    )
    unsupported_records = [
        record
        for record in records
        if not record.get("supported") and not record.get("partial")
    ]
    return {
        "records": len(records),
        "supported": supported,
        "partial": partial,
        "unsupported": len(unsupported_records),
        "supportRate": round(supported / len(records), 4) if records else 0.0,
        "unsupportedRecords": unsupported_records,
    }


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
_VALUE_FLAGS = ("--pdf", "--page", "--quote", "--kind", "--id", "--path")

_HANDLERS = {
    "verify": _handle_verify,
    "record": _handle_record,
    "list": _handle_list,
    "audit": _handle_audit,
}


def dispatch(argv: list[str]) -> tuple[str, dict[str, Any]]:
    positionals, options = parse_argv(argv, value_flags=_VALUE_FLAGS)
    if not positionals:
        raise ChemDataError(
            "missing_input",
            "missing evidence subcommand",
            hint="subcommands: " + ", ".join(SUBCOMMANDS),
        )
    command = positionals[0].lower()
    if command not in _HANDLERS:
        raise ChemDataError(
            "missing_input",
            f"unknown evidence subcommand {command!r}",
            hint="subcommands: " + ", ".join(SUBCOMMANDS),
        )
    return command, _HANDLERS[command](options)


def main_cli(argv: list[str] | None = None) -> int:
    return main(TOOL, dispatch, argv)


if __name__ == "__main__":
    raise SystemExit(main_cli())
