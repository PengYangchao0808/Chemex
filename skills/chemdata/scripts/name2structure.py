"""name2structure -- deterministic OPSIN chemical-name to structure resolution.

OPSIN (https://github.com/dan2097/opsin) is a Java CLI that parses systematic
chemical names into SMILES.  This tool wraps it for the ChemData agent: one
JVM start per `batch` call (startup is ~1 s, so names are never resolved one
process at a time), a per-process cache, optional CAS-number stripping, and
RDKit canonicalisation / InChIKey computation for every parsed structure.

The jar is looked up through the CHEMEX_OPSIN_JAR environment variable first,
then `<repo>/_data/v015/opsin/opsin-cli.jar`, where `<repo>` is found by
walking up from this file until a directory containing `skills/chemdata/scripts`
is seen.  Missing java or jar raises the typed `provider_not_configured` error.

CLI:
    python name2structure.py resolve --name "4-methoxybenzaldehyde" --json
    python name2structure.py batch --names '["benzoic acid","not a name"]' --json
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from rdkit import Chem, RDLogger
from rdkit.Chem import rdMolDescriptors

from _common import TOOL_VERSION, ChemDataError, main, parse_argv, read_text, require_option
from cache import get as cache_get
from cache import put as cache_put
from rgroup import _canonical, _mol

RDLogger.DisableLog("rdApp.*")

TOOL = "name2structure"
SUBCOMMANDS = ("resolve", "batch", "compare")
CACHE_NAMESPACE = "name2structure"

_OPSIN_TIMEOUT_SECONDS = 180
_ERROR_EXCERPT = 300
_CAS_SUFFIX = re.compile(r"\s*\(\s*\d{2,7}-\d{2}-\d\s*\)\s*$")
_WHITESPACE = re.compile(r"\s+")

# Parsed-name cache for this process: normalised name -> result payload.
_CACHE: dict[str, dict[str, Any]] = {}


# ---------------------------------------------------------------------------
# Name normalisation
# ---------------------------------------------------------------------------
def _normalise_name(name: str, keep_cas: bool = False) -> str:
    """Trim quotes/whitespace and, unless asked to keep it, a trailing CAS number."""
    text = str(name or "").strip().strip("\"'").strip()
    text = _WHITESPACE.sub(" ", text)
    if not keep_cas:
        text = _CAS_SUFFIX.sub("", text).strip()
    return text


# ---------------------------------------------------------------------------
# OPSIN discovery
# ---------------------------------------------------------------------------
def _repo_root() -> Path:
    """Find the plugin repo root by walking up to `skills/chemdata/scripts`."""
    here = Path(__file__).resolve().parent
    for parent in (here, *here.parents):
        if (parent / "skills" / "chemdata" / "scripts").is_dir():
            return parent
    parents = here.parents
    return parents[3] if len(parents) > 3 else here


def _jar_path() -> Path:
    env = os.environ.get("CHEMEX_OPSIN_JAR")
    if env:
        candidate = Path(env).expanduser()
        if candidate.is_file():
            return candidate
        raise ChemDataError(
            "provider_not_configured",
            f"CHEMEX_OPSIN_JAR does not point to a file: {env}",
            hint="unset CHEMEX_OPSIN_JAR or point it at opsin-cli.jar",
        )
    candidate = _repo_root() / "_data" / "v015" / "opsin" / "opsin-cli.jar"
    if candidate.is_file():
        return candidate
    raise ChemDataError(
        "provider_not_configured",
        f"OPSIN jar not found at {candidate}",
        hint="set CHEMEX_OPSIN_JAR to the opsin-cli.jar path",
    )


def _java_executable() -> str:
    executable = shutil.which("java")
    if not executable:
        raise ChemDataError(
            "provider_not_configured",
            "java is not on PATH, so OPSIN cannot run",
            hint="install a Java runtime (8+) and make sure `java -version` works",
        )
    return executable


def _run_opsin(names: list[str]) -> dict[str, Any]:
    """Resolve normalised names in ONE java call; returns {name: smiles-or-empty}."""
    jar = _jar_path()
    java = _java_executable()
    handle, temp_path = tempfile.mkstemp(prefix="chemdata_opsin_", suffix=".txt")
    os.close(handle)
    try:
        with open(temp_path, "w", encoding="utf-8", newline="\n") as stream:
            for name in names:
                stream.write(name + "\n")
        try:
            completed = subprocess.run(
                [java, "-jar", str(jar), "-o", "smi", temp_path],
                capture_output=True,
                timeout=_OPSIN_TIMEOUT_SECONDS,
            )
        except subprocess.TimeoutExpired as exc:
            raise ChemDataError(
                "provider_not_configured",
                f"OPSIN timed out after {_OPSIN_TIMEOUT_SECONDS} s",
                hint="reduce the batch size and retry",
            ) from exc
        except OSError as exc:
            raise ChemDataError(
                "provider_not_configured",
                f"cannot run java: {exc}",
                hint="verify that java is installed and executable",
            ) from exc
    finally:
        try:
            os.unlink(temp_path)
        except OSError:
            pass
    stdout = completed.stdout.decode("utf-8", errors="replace")
    stderr = completed.stderr.decode("utf-8", errors="replace")
    if completed.returncode != 0:
        raise ChemDataError(
            "provider_not_configured",
            f"OPSIN exited with code {completed.returncode}: "
            f"{stderr.strip()[:_ERROR_EXCERPT]}",
            hint="verify java and the opsin-cli.jar file, then retry",
        )
    lines = stdout.splitlines()
    while len(lines) < len(names):
        lines.append("")
    return {
        "smiles": {name: lines[index].strip() for index, name in enumerate(names)},
        "stderr": stderr,
    }


def _opsin_error(name: str, stderr: str) -> str:
    for line in stderr.splitlines():
        if name and name in line:
            return line.strip()[:_ERROR_EXCERPT]
    return "OPSIN could not parse this name"


def _inchi_key(mol: Chem.Mol) -> str | None:
    try:
        value = Chem.MolToInchiKey(mol)
    except Exception:  # noqa: BLE001 - InChI is best effort, never fabricated
        return None
    return value or None


def _interpret(name: str, smiles: str, stderr: str) -> dict[str, Any]:
    """Turn one OPSIN stdout line into the shared result payload."""
    payload: dict[str, Any] = {
        "smiles": None,
        "canonicalSmiles": None,
        "formula": None,
        "inchiKey": None,
        "status": "unparsed",
        "error": None,
    }
    if not smiles:
        payload["error"] = _opsin_error(name, stderr)
        return payload
    try:
        mol = Chem.MolFromSmiles(smiles)
    except Exception:  # noqa: BLE001
        mol = None
    if mol is None:
        payload["error"] = f"OPSIN returned SMILES that RDKit cannot parse: {smiles}"
        return payload
    payload.update(
        {
            "smiles": smiles,
            "canonicalSmiles": _canonical(mol),
            "formula": rdMolDescriptors.CalcMolFormula(mol),
            "inchiKey": _inchi_key(mol),
            "status": "ok",
        }
    )
    return payload


def _ensure(names: list[str]) -> dict[str, dict[str, Any]]:
    """Resolve every normalised name not yet cached, then return cache hits.

    Two cache layers are used: the per-process ``_CACHE`` (free) and the shared
    deterministic disk cache in ``cache.py`` keyed on the normalised name and the
    OPSIN jar digest.  The jar digest in the version string means a different OPSIN
    build cannot silently reuse an older parse.
    """
    pending = sorted({name for name in names if name not in _CACHE})
    if not pending:
        return {name: _CACHE[name] for name in names}
    version = _algorithm_version()
    misses: list[str] = []
    for name in pending:
        try:
            value = cache_get(CACHE_NAMESPACE, version, name)
        except Exception:  # noqa: BLE001 - cache must never break name resolution
            value = None
        if isinstance(value, dict):
            _CACHE[name] = value
        else:
            misses.append(name)
    if misses:
        raw = _run_opsin(misses)
        stderr = raw["stderr"]
        for name in misses:
            payload = _interpret(name, raw["smiles"].get(name, ""), stderr)
            _CACHE[name] = payload
            try:
                cache_put(CACHE_NAMESPACE, version, name, payload)
            except Exception:  # noqa: BLE001 - a cache failure must not lose the result
                pass
    return {name: _CACHE[name] for name in names}


_JAR_DIGEST: str | None = None


def _algorithm_version() -> str:
    """Cache version: tool version + the OPSIN jar digest (the parser implementation)."""
    global _JAR_DIGEST
    jar = _jar_path()
    if _JAR_DIGEST is None:
        try:
            _JAR_DIGEST = hashlib.sha256(jar.read_bytes()).hexdigest()[:16]
        except OSError as exc:
            raise ChemDataError(
                "provider_not_configured",
                f"cannot read OPSIN jar {jar}: {exc}",
                hint="set CHEMEX_OPSIN_JAR to a readable opsin-cli.jar",
            ) from exc
    return f"{TOOL_VERSION}+opsin:{_JAR_DIGEST}"


# ---------------------------------------------------------------------------
# Input preparation
# ---------------------------------------------------------------------------
def _batch_items(options: dict[str, Any]) -> list[dict[str, Any]]:
    raw = options.get("--names")
    if raw is None:
        names_file = options.get("--names-file")
        if not names_file:
            raise ChemDataError(
                "missing_input",
                "missing names input",
                hint='pass --names \'["benzoic acid"]\' or --names-file names.json',
            )
        raw = read_text(str(names_file), what="names file")
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ChemDataError(
            "missing_input",
            f"names input is not valid JSON: {exc}",
            hint='expected ["name1","name2"] or [{"id":"1","name":"..."}]',
        ) from exc
    if not isinstance(data, list):
        raise ChemDataError(
            "missing_input",
            "names input must be a JSON list",
            hint='expected ["name1","name2"] or [{"id":"1","name":"..."}]',
        )
    items: list[dict[str, Any]] = []
    for index, entry in enumerate(data):
        if isinstance(entry, str):
            items.append({"id": None, "name": entry})
        elif isinstance(entry, dict):
            name = entry.get("name")
            if not isinstance(name, str) or not name.strip():
                raise ChemDataError(
                    "missing_input",
                    f"names item {index} needs a non-empty 'name' string",
                    hint='expected {"id":"1","name":"benzoic acid"}',
                )
            items.append({"id": entry.get("id"), "name": name})
        else:
            raise ChemDataError(
                "missing_input",
                f"names item {index} must be a string or an object with 'name'",
                hint='expected ["name1"] or [{"id":"1","name":"..."}]',
            )
    return items


def _resolve_items(
    items: list[dict[str, Any]], keep_cas: bool
) -> list[dict[str, Any]]:
    prepared = [(item, _normalise_name(item["name"], keep_cas)) for item in items]
    resolved = _ensure([name for _, name in prepared if name])
    empty_core: dict[str, Any] = {
        "smiles": None,
        "canonicalSmiles": None,
        "formula": None,
        "inchiKey": None,
        "status": "unparsed",
        "error": "empty name after normalisation",
    }
    results: list[dict[str, Any]] = []
    for item, name in prepared:
        core = resolved.get(name, empty_core) if name else empty_core
        result: dict[str, Any] = {"name": item["name"], **core}
        if item["id"] is not None:
            result["id"] = item["id"]
        results.append(result)
    return results


# ---------------------------------------------------------------------------
# Commands
# ---------------------------------------------------------------------------
def _handle_resolve(options: dict[str, Any]) -> dict[str, Any]:
    name = str(
        require_option(
            options,
            "--name",
            what="chemical name",
            example='--name "4-methoxybenzaldehyde"',
        )
    )
    keep_cas = bool(options.get("--keep-cas"))
    return _resolve_items([{"id": None, "name": name}], keep_cas)[0]


def _handle_batch(options: dict[str, Any]) -> dict[str, Any]:
    items = _batch_items(options)
    keep_cas = bool(options.get("--keep-cas"))
    results = _resolve_items(items, keep_cas)
    ok_count = sum(1 for result in results if result["status"] == "ok")
    return {
        "results": results,
        "okCount": ok_count,
        "unparsedCount": len(results) - ok_count,
    }


def _handle_compare(options: dict[str, Any]) -> dict[str, Any]:
    name = str(
        require_option(
            options, "--name", what="chemical name", example='--name "benzoic acid"'
        )
    )
    given = str(
        require_option(
            options,
            "--smiles",
            what="given SMILES",
            example='--smiles "O=C(O)c1ccccc1"',
        )
    )
    keep_cas = bool(options.get("--keep-cas"))
    given_mol = _mol(given, what="given SMILES")
    given_canonical = _canonical(given_mol)
    given_flat_mol = Chem.Mol(given_mol)
    Chem.RemoveStereochemistry(given_flat_mol)
    given_flat = Chem.MolToSmiles(given_flat_mol)
    payload: dict[str, Any] = {
        "name": name,
        "nameSmiles": None,
        "givenSmiles": given,
        "givenCanonical": given_canonical,
        "sameStructure": None,
        "sameConnectivity": None,
        "stereoDifference": None,
        "inchiKeyName": None,
        "inchiKeyGiven": _inchi_key(given_mol),
        "status": "unparsed",
    }
    resolved = _resolve_items([{"id": None, "name": name}], keep_cas)[0]
    if resolved["status"] != "ok":
        return payload
    name_mol = _mol(resolved["smiles"], what="OPSIN SMILES")
    name_flat_mol = Chem.Mol(name_mol)
    Chem.RemoveStereochemistry(name_flat_mol)
    name_flat = Chem.MolToSmiles(name_flat_mol)
    same_structure = resolved["canonicalSmiles"] == given_canonical
    same_connectivity = name_flat == given_flat
    payload.update(
        {
            "nameSmiles": resolved["smiles"],
            "sameStructure": same_structure,
            "sameConnectivity": same_connectivity,
            "stereoDifference": bool(same_connectivity and not same_structure),
            "inchiKeyName": resolved["inchiKey"],
            "status": "ok",
        }
    )
    return payload


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
_VALUE_FLAGS = ("--name", "--names", "--names-file", "--smiles")
_BOOL_FLAGS = ("--keep-cas",)

_HANDLERS = {
    "resolve": _handle_resolve,
    "batch": _handle_batch,
    "compare": _handle_compare,
}


def dispatch(argv: list[str]) -> tuple[str, dict[str, Any]]:
    positionals, options = parse_argv(
        argv, value_flags=_VALUE_FLAGS, bool_flags=_BOOL_FLAGS
    )
    if not positionals:
        raise ChemDataError(
            "missing_input",
            "missing name2structure subcommand",
            hint="subcommands: " + ", ".join(SUBCOMMANDS),
        )
    command = positionals[0].lower()
    if command not in _HANDLERS:
        raise ChemDataError(
            "missing_input",
            f"unknown name2structure subcommand {command!r}",
            hint="subcommands: " + ", ".join(SUBCOMMANDS),
        )
    return command, _HANDLERS[command](options)


def main_cli(argv: list[str] | None = None) -> int:
    return main(TOOL, dispatch, argv)


if __name__ == "__main__":
    raise SystemExit(main_cli())
