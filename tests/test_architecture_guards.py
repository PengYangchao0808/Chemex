"""Static architecture and governance guards preventing LLM-CLI regressions."""

from __future__ import annotations

import ast
import json
from pathlib import Path
import re

from chemex import paths
from chemex.engine import compound_core, host_cli, recursive

CHEMEX = Path(__file__).resolve().parents[1]
ACTIVE_DIRS = ("tools", "state", "engine", "workbench", "scripts")

FORBIDDEN_IMPORTS = {
    "openai",
    "anthropic",
    "litellm",
    "httpx",
    "requests",
    "dashscope",
    "zhipuai",
    "google.genai",
}
URLLIB_LOOPBACK_ALLOWLIST = {
    "tools/render.py",
    "workbench/editor.py",
}
FORBIDDEN_LITERALS = (
    "api.deepseek.com",
    "api.openai.com",
    "api.anthropic.com",
    "chat/completions",
    "CHEMEX_TEXT_API_KEY",
    "OPENAI_API_KEY",
    "DEEPSEEK_API_KEY",
    "ANTHROPIC_API_KEY",
    "deepseek-flash",
)
# Historical pilot-only scripts frozen read-only; no new hardcoded paper-ID scripts permitted.
LEGACY_PAPER_ID_ALLOWLIST = {
    "scripts/apply_stereo_gold_v24.py",
    "scripts/build_stereo_gold_v24.py",
    "scripts/seed_compound_ssot.py",
    "scripts/stage2b_batch.py",
    "scripts/stereo_benchmark.py",
    "scripts/v23_finalize_dataset.py",
}
RETIRED_FILES = (
    "tools/corpus_llm.py",
    "engine/cyclo_batch.py",
)
PAPER_ID_RE = re.compile(r"\b(?:W\d{7,}|PMC\d+)\b")


def _active_py_files():
    for sub in ACTIVE_DIRS:
        for path in sorted((CHEMEX / sub).rglob("*.py")):
            if "__pycache__" in path.parts or "archive" in path.parts:
                continue
            yield path.relative_to(CHEMEX).as_posix(), path


def _string_constants(tree: ast.AST):
    doc_ids = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            if node.body and isinstance(node.body[0], ast.Expr) and isinstance(node.body[0].value, ast.Constant):
                doc_ids.add(id(node.body[0].value))
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in doc_ids:
            yield node.lineno, node.value


def test_no_embedded_llm_clients_or_credentials():
    for rel, path in _active_py_files():
        source = path.read_text("utf-8-sig")
        tree = ast.parse(source, filename=rel)
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    top = alias.name.split(".")[0]
                    assert alias.name not in FORBIDDEN_IMPORTS and top not in FORBIDDEN_IMPORTS, (
                        rel,
                        node.lineno,
                        alias.name,
                    )
                    if alias.name == "urllib.request" or alias.name == "urllib":
                        assert rel in URLLIB_LOOPBACK_ALLOWLIST, (rel, node.lineno, alias.name)
            elif isinstance(node, ast.ImportFrom):
                mod = node.module or ""
                top = mod.split(".")[0]
                assert mod not in FORBIDDEN_IMPORTS and top not in FORBIDDEN_IMPORTS, (
                    rel,
                    node.lineno,
                    mod,
                )
                if mod == "urllib.request" or (
                    mod == "urllib" and any(a.name == "request" for a in node.names)
                ):
                    assert rel in URLLIB_LOOPBACK_ALLOWLIST, (rel, node.lineno, mod)
        for lineno, value in _string_constants(tree):
            for needle in FORBIDDEN_LITERALS:
                assert needle not in value, (rel, lineno, needle)
            if rel != "engine/host_cli.py":
                assert value.strip() != "--online", (rel, lineno, "--online")


def test_retired_llm_cli_files_stay_absent_and_unimported():
    for rel in RETIRED_FILES:
        assert not (CHEMEX / rel).exists(), f"Retired module reappeared: {rel}"
    for rel, path in _active_py_files():
        tree = ast.parse(path.read_text("utf-8-sig"), filename=rel)
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert alias.name not in ("chemex.tools.corpus_llm", "chemex.engine.cyclo_batch"), rel
            elif isinstance(node, ast.ImportFrom):
                mod = node.module or ""
                assert mod not in ("chemex.tools.corpus_llm", "chemex.engine.cyclo_batch"), rel
                if mod in ("chemex.tools", "chemex.engine"):
                    for alias in node.names:
                        assert alias.name not in ("corpus_llm", "cyclo_batch"), rel


def test_no_new_hardcoded_paper_id_scripts():
    for rel, path in _active_py_files():
        if not rel.startswith(("tools/", "engine/", "scripts/")) or rel in LEGACY_PAPER_ID_ALLOWLIST:
            continue
        tree = ast.parse(path.read_text("utf-8-sig"), filename=rel)
        ids = {m for _, val in _string_constants(tree) for m in PAPER_ID_RE.findall(val)}
        assert len(ids) < 3, f"Hardcoded batch paper IDs in {rel}: {sorted(ids)[:6]}"


def test_agents_docs_and_skill_contract_parity():
    assert (paths.ROOT / "AGENTS.md").is_file()
    assert (CHEMEX / "AGENTS.md").is_file()
    src_skill = CHEMEX / "skills/chemex-extract-paper/SKILL.md"
    dst_skill = paths.ROOT / ".agents/skills/chemex-extract-paper/SKILL.md"
    assert src_skill.is_file() and dst_skill.is_file()
    assert src_skill.read_bytes() == dst_skill.read_bytes(), "Skill copy drifted; run sync_skills.py"
    text = src_skill.read_text("utf-8")
    blocks = re.findall(r"```json\s*(\{.*?\})\s*```", text, re.S)
    assert blocks, "Missing machine-readable contract block in SKILL.md"
    contract = json.loads(blocks[0])
    assert tuple(contract["stereo_scope"]) == compound_core.STEREO_SCOPES
    assert tuple(contract["required"]) == compound_core.REQUIRED_FIELDS
    assert tuple(contract["compound_required"]) == compound_core.COMPOUND_REQUIRED
    for field in (*compound_core.REQUIRED_FIELDS, "compounds", "stereo_scope"):
        assert field in recursive.FIELDS, f"Field missing in recursive.FIELDS: {field}"
    reg_src = (CHEMEX / "engine/recursive.py").read_text("utf-8")
    assert "COMPOUND_REQUIRED" in reg_src and "allowed = set(COMPOUND_REQUIRED)" in reg_src


def test_host_cli_rejects_online_flag(capsys):
    code = host_cli.main(["prep-batch", "--online"])
    assert code == 2
    out = json.loads(capsys.readouterr().out)
    assert out["error_code"] == "OFFLINE_ONLY"
