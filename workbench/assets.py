"""Serve existing single-resource URLs from ordered, local source files."""
from pathlib import Path

STATIC = Path(__file__).resolve().parent / "static"
BUNDLES = {'js/app.js': ['js/app.js', 'js/field_events.js', 'js/navigation.js', 'js/group_views.js', 'js/bootstrap.js'], 'js/pdf_viewer.js': ['js/pdf_viewer.js', 'js/pdf_events.js'], 'workbench.css': ['workbench.css', 'conditions.css']}


def asset_text(name):
    parts = BUNDLES.get(name, [name])
    text = "".join((STATIC / part).read_text("utf8") for part in parts)
    if name == "p6c_blind_review.html":
        text = text.replace("__BLIND_CSS__", (STATIC / "blind.css").read_text("utf8"))
    return text
