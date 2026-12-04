"""One-off patch: make the audit recomputation generic over the dev/test splits."""
from __future__ import annotations

from pathlib import Path


def main() -> int:
    path = Path("benchmark/v015/audit_v015.py")
    text = path.read_text(encoding="utf-8")
    replacements = [
        (
            'def audit_figure_numbers(checks: list[dict]) -> dict:\n    report = read_json(REPORTS / "FIGURE_DEV.json")',
            'def audit_figure_numbers(checks: list[dict], report_name: str = "FIGURE_DEV.json",\n'
            '                         task_name: str = "tasks_fig_dev.json", tag: str = "C1") -> dict:\n'
            '    report = read_json(REPORTS / report_name)',
        ),
        (
            '    tasks = read_json(DATASETS / "tasks_fig_dev.json")["tasks"]\n'
            '    task_figure = {task["taskId"]: task["meta"]["figureName"] for task in tasks}\n'
            '    recomputed = {}',
            '    tasks = read_json(DATASETS / task_name)["tasks"]\n'
            '    task_figure = {task["taskId"]: task["meta"]["figureName"] for task in tasks}\n'
            '    recomputed = {}',
        ),
        (
            '            f"C1 figure dev {label} soft F1 reproduces",',
            '            f"{tag} figure {label} soft F1 reproduces",',
        ),
        (
            'def audit_recon_numbers(checks: list[dict]) -> dict:\n    report = read_json(REPORTS / "RECON_DEV.json")',
            'def audit_recon_numbers(checks: list[dict], report_name: str = "RECON_DEV.json",\n'
            '                        task_name: str = "tasks_recon_dev.json", tag: str = "C2") -> dict:\n'
            '    report = read_json(REPORTS / report_name)',
        ),
        (
            '    tasks = read_json(DATASETS / "tasks_recon_dev.json")["tasks"]\n'
            '    task_figure = {task["taskId"]: task["meta"]["figureName"] for task in tasks}\n'
            '    out = {}',
            '    tasks = read_json(DATASETS / task_name)["tasks"]\n'
            '    task_figure = {task["taskId"]: task["meta"]["figureName"] for task in tasks}\n'
            '    out = {}',
        ),
        (
            '            f"C2 reconstruction dev {label} product F1 reproduces",',
            '            f"{tag} reconstruction {label} product F1 reproduces",',
        ),
        (
            'def audit_document_numbers(checks: list[dict]) -> dict:\n    report = read_json(REPORTS / "DOCUMENT_DEV.json")',
            'def audit_document_numbers(checks: list[dict], report_name: str = "DOCUMENT_DEV.json",\n'
            '                           task_name: str = "tasks_doc_dev.json", tag: str = "C3") -> dict:\n'
            '    report = read_json(REPORTS / report_name)',
        ),
        (
            '    tasks = read_json(DATASETS / "tasks_doc_dev.json")["tasks"]\n'
            '    task_paper = {task["taskId"]: task["meta"]["paper"] for task in tasks}\n'
            '    out = {}',
            '    tasks = read_json(DATASETS / task_name)["tasks"]\n'
            '    task_paper = {task["taskId"]: task["meta"]["paper"] for task in tasks}\n'
            '    out = {}',
        ),
        (
            '            f"C3 document dev {label} Reaxys recall reproduces",',
            '            f"{tag} document {label} Reaxys recall reproduces",',
        ),
        (
            "    figure = audit_figure_numbers(checks)\n"
            "    recon = audit_recon_numbers(checks)\n"
            "    document = audit_document_numbers(checks)\n",
            "    figure = audit_figure_numbers(checks)\n"
            "    recon = audit_recon_numbers(checks)\n"
            "    document = audit_document_numbers(checks)\n"
            "    figure_test = (\n"
            "        audit_figure_numbers(checks, \"FIGURE_TEST.json\", \"tasks_fig_test.json\", \"C1t\")\n"
            "        if (REPORTS / \"FIGURE_TEST.json\").is_file()\n"
            "        else {}\n"
            "    )\n"
            "    recon_test = (\n"
            "        audit_recon_numbers(checks, \"RECON_TEST.json\", \"tasks_recon_test.json\", \"C2t\")\n"
            "        if (REPORTS / \"RECON_TEST.json\").is_file()\n"
            "        else {}\n"
            "    )\n"
            "    document_test = (\n"
            "        audit_document_numbers(checks, \"DOCUMENT_TEST.json\", \"tasks_doc_test.json\", \"C3t\")\n"
            "        if (REPORTS / \"DOCUMENT_TEST.json\").is_file()\n"
            "        else {}\n"
            "    )\n"
            "    check(\n"
            "        checks,\n"
            "        \"C7 blind-test reports exist\",\n"
            "        bool(figure_test) and bool(recon_test) and bool(document_test),\n"
            "        {\"figure\": bool(figure_test), \"reconstruction\": bool(recon_test), \"document\": bool(document_test)},\n"
            "    )\n",
        ),
        (
            '        "recomputed": {"figure": figure, "reconstruction": recon, "document": document},',
            '        "recomputed": {\n'
            '            "figure": figure,\n'
            '            "reconstruction": recon,\n'
            '            "document": document,\n'
            '            "figureTest": figure_test,\n'
            '            "reconstructionTest": recon_test,\n'
            '            "documentTest": document_test,\n'
            '        },',
        ),
    ]
    for old, new in replacements:
        if text.count(old) != 1:
            raise SystemExit(f"patch target not found exactly once: {old[:80]!r} count={text.count(old)}")
        text = text.replace(old, new)
    path.write_text(text, encoding="utf-8")
    print("audit patched for dev+test recomputation")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
