"""Enforce direct imports, including local imports and compatibility names."""
import ast
from graphlib import TopologicalSorter
from importlib.util import resolve_name
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LAYERS = ("tools", "state", "engine", "workbench")
RETIRED = {"agent", "extract", "auto_extract", "candidates", "v2_phase1",
           "p5_cohort", "p5_review", "p5_promote", "vlm_loop"}


def imports(tree, package):
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            yield from (item.name for item in node.names)
        if isinstance(node, ast.ImportFrom):
            base = resolve_name("." * node.level + (node.module or ""), package)
            yield base
            yield from (base + "." + item.name for item in node.names)


def test_architecture():
    graph = TopologicalSorter()
    modules = {"chemex." + ".".join(p.relative_to(ROOT).with_suffix("").parts): p
               for layer in LAYERS for p in (ROOT / layer).rglob("*.py")}
    for name, file in modules.items():
        layer = name.split(".")[1]
        source = file.read_text("utf8")
        assert len(source.splitlines()) <= 1000, name
        assert "_scratch" not in source, name
        for target in imports(ast.parse(source), name.rpartition(".")[0]):
            if not target.startswith("chemex."):
                continue
            other = target.split(".")[1]
            assert other not in RETIRED, (name, target)
            if other == "paths" or (layer == "workbench" and other == "scripts"):
                continue
            assert other in LAYERS, (name, target)
            assert LAYERS.index(other) <= LAYERS.index(layer), (name, target)
            if target in modules:
                graph.add(name, target)
    tuple(graph.static_order())


def test_retired_modules_stay_retired():
    for name in RETIRED:
        assert not (ROOT / name).is_dir()
        assert not (ROOT / (name + ".py")).exists()
    for path in [*ROOT.glob("*.py"), *(ROOT / "scripts").glob("*.py")]:
        source = path.read_text("utf-8-sig")
        assert "_scratch" not in source, path
        for target in imports(ast.parse(source), "chemex"):
            assert not (target.startswith("chemex.") and target.split(".")[1] in RETIRED), path
