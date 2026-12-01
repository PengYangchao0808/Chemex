"""Contract validation helpers.

contracts/ is the single source of truth; this module only *reads* those JSON Schemas.
"""

from __future__ import annotations

import functools

import jsonschema

from .common import CONTRACT_ROOT, load_json

_CACHE: dict[str, dict] = {}


def schema(name: str) -> dict:
    if name not in _CACHE:
        _CACHE[name] = load_json(CONTRACT_ROOT / name)
    return _CACHE[name]


@functools.lru_cache(maxsize=None)
def _validator(name: str) -> jsonschema.Draft202012Validator:
    return jsonschema.Draft202012Validator(schema(name))


def validate(name: str, obj) -> list[str]:
    """Return a sorted list of human-readable errors (empty list == valid)."""
    errors = sorted(_validator(name).iter_errors(obj), key=lambda e: str(list(e.path)))
    return [f"{'/'.join(str(p) for p in list(e.path)) or '<root>'}: {e.message}" for e in errors]


def validate_task_spec(obj) -> list[str]:
    return validate("task-spec.schema.json", obj)


def validate_review_package(obj) -> list[str]:
    return validate("review-package.schema.json", obj)


def validate_review_event(obj) -> list[str]:
    return validate("review-event.schema.json", obj)


def is_valid(name: str, obj) -> bool:
    return not validate(name, obj)
