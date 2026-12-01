"""ocsr -- optical chemical structure recognition adapter (no fabrication).

Recognition is delegated to a configured UniParser-like HTTP endpoint.  This
tool:

* validates and hashes the image,
* marshals the request payload (base64 image + options) behind an
  `OcsrProvider` protocol so a real endpoint can be plugged in later,
* supports `--dry-run`, which prints the payload it *would* send without any
  network access and without requiring credentials,
* returns `provider_not_configured` - never a made-up structure - when the
  endpoint/key environment variables are missing,
* provides `crop-region` to cut a PNG region for the provider,
* works on batches of images with `detect-batch`.

Environment:
    CHEMDATA_OCSR_ENDPOINT   full URL of the recognition endpoint
    CHEMDATA_OCSR_KEY        API key (name can be changed with --api-key-env)

CLI:
    python ocsr.py detect --image scheme.png --dry-run --json
    python ocsr.py detect-batch --dir figures --dry-run --json
    python ocsr.py crop-region --image scheme.png --bbox "10,10,200,120" -o crop.png --json
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Any, Protocol

from _common import (
    ChemDataError,
    base64_bytes,
    crop_image,
    image_ref,
    main,
    parse_argv,
    parse_bbox,
    read_bytes,
)

TOOL = "ocsr"

SUBCOMMANDS = ("detect", "detect-batch", "crop-region")

DEFAULT_ENDPOINT_ENV = "CHEMDATA_OCSR_ENDPOINT"
DEFAULT_API_KEY_ENV = "CHEMDATA_OCSR_KEY"
DEFAULT_PROVIDER = "uniparser"
IMAGE_SUFFIXES = (".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tif", ".tiff")


# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class OcsrConfig:
    provider: str
    endpoint: str | None
    api_key_env: str
    api_key: str | None
    timeout: float
    endpoint_env: str = DEFAULT_ENDPOINT_ENV

    @property
    def configured(self) -> bool:
        return bool(self.endpoint) and bool(self.api_key)

    @property
    def missing(self) -> list[str]:
        missing = []
        if not self.endpoint:
            missing.append(self.endpoint_env)
        if not self.api_key:
            missing.append(self.api_key_env)
        return missing

    @property
    def endpoint_or_placeholder(self) -> str:
        return self.endpoint or f"<${self.endpoint_env}>"


def resolve_config(
    *,
    provider: str = DEFAULT_PROVIDER,
    endpoint: str | None = None,
    api_key_env: str = DEFAULT_API_KEY_ENV,
    timeout: float = 30.0,
    environ: dict[str, str] | None = None,
) -> OcsrConfig:
    env = dict(os.environ if environ is None else environ)
    resolved_endpoint = endpoint or env.get(DEFAULT_ENDPOINT_ENV) or env.get("CHEMDATA_OCSR_ENDPOINT")
    resolved_key_env = api_key_env or DEFAULT_API_KEY_ENV
    api_key = env.get(resolved_key_env)
    return OcsrConfig(
        provider=provider or DEFAULT_PROVIDER,
        endpoint=resolved_endpoint or None,
        api_key_env=resolved_key_env,
        api_key=api_key or None,
        timeout=timeout,
    )


# ---------------------------------------------------------------------------
# Provider protocol
# ---------------------------------------------------------------------------
class OcsrProvider(Protocol):
    """Minimal marshalling contract a real OCSR backend must satisfy."""

    name: str

    def build_request(self, image: dict[str, Any]) -> dict[str, Any]: ...

    def wire_payload(self, image: dict[str, Any], *, dry_run: bool) -> dict[str, Any]: ...

    def parse_response(self, payload: dict[str, Any]) -> list[dict[str, Any]]: ...

    def detect(self, image: dict[str, Any]) -> dict[str, Any]: ...


def _first_string(payload: dict[str, Any], keys: tuple[str, ...]) -> str | None:
    for key in keys:
        value = payload.get(key)
        if isinstance(value, str) and value.strip():
            return value
    return None


def _first_number(payload: dict[str, Any], keys: tuple[str, ...]) -> float | None:
    for key in keys:
        value = payload.get(key)
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return float(value)
    return None


class UniParserProvider:
    """UniParser HTTP adapter.  Only talks to the network in `detect()`."""

    name = DEFAULT_PROVIDER

    def __init__(self, config: OcsrConfig, *, transport: Any = None) -> None:
        self.config = config
        self._transport = transport or urllib.request.urlopen

    # -- request marshalling -------------------------------------------------
    def build_request(self, image: dict[str, Any]) -> dict[str, Any]:
        return {
            "provider": self.name,
            "endpoint": self.config.endpoint_or_placeholder,
            "image": {
                "name": image.get("name"),
                "path": image.get("path"),
                "sha256": image.get("sha256"),
                "bytes": image.get("bytes"),
                "format": image.get("format"),
                "size": image.get("size"),
            },
            "options": {
                "output": "smiles",
                "includeConfidence": True,
                "includeBoundingBox": True,
            },
        }

    def wire_payload(self, image: dict[str, Any], *, dry_run: bool) -> dict[str, Any]:
        payload = self.build_request(image)
        if dry_run:
            payload["image"]["base64"] = (
                f"<omitted in dry-run: {image.get('bytes')} bytes, "
                f"sha256={image.get('sha256')}>"
            )
        else:
            data = read_bytes(image["path"], what="OCSR image")
            payload["image"]["base64"] = base64_bytes(data)
        return payload

    # -- response marshalling ------------------------------------------------
    def parse_response(self, payload: dict[str, Any]) -> list[dict[str, Any]]:
        results: list[Any] = []
        if isinstance(payload, dict):
            for key in ("results", "structures", "molecules", "predictions", "data"):
                candidate = payload.get(key)
                if isinstance(candidate, list):
                    results = candidate
                    break
        molecules: list[dict[str, Any]] = []
        for item in results:
            if not isinstance(item, dict):
                continue
            smiles = _first_string(
                item, ("smiles", "canonical_smiles", "canonicalSmiles", "structure", "mol")
            )
            if not smiles:
                continue  # never fabricate a structure
            entry: dict[str, Any] = {"smiles": smiles}
            confidence = _first_number(item, ("confidence", "score", "probability"))
            if confidence is not None:
                entry["confidence"] = round(confidence, 6)
            for key in ("bbox", "box", "bounding_box", "coordinates"):
                box = item.get(key)
                if isinstance(box, (list, tuple)) and len(box) == 4 and all(
                    isinstance(value, (int, float)) for value in box
                ):
                    entry["bbox"] = [float(value) for value in box]
                    break
            molecules.append(entry)
        return molecules

    # -- transport -----------------------------------------------------------
    def detect(self, image: dict[str, Any]) -> dict[str, Any]:
        if not self.config.configured:
            raise _not_configured_error(self.config)
        payload = self.wire_payload(image, dry_run=False)
        request = urllib.request.Request(
            self.config.endpoint or "",
            data=json.dumps(payload, sort_keys=True).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {self.config.api_key}",
            },
            method="POST",
        )
        try:
            with self._transport(request, timeout=self.config.timeout) as response:
                body = response.read().decode("utf-8")
        except urllib.error.HTTPError as exc:  # pragma: no cover - network path
            raise ChemDataError(
                "internal_error",
                f"OCSR provider returned HTTP {exc.code}",
                hint="check the endpoint URL, API key and provider logs",
            ) from exc
        except Exception as exc:  # noqa: BLE001 - network path
            raise ChemDataError(
                "provider_not_configured",
                f"OCSR provider is unreachable: {exc}",
                hint="verify the endpoint URL is reachable and the API key is valid",
            ) from exc
        try:
            parsed = json.loads(body)
        except json.JSONDecodeError as exc:  # pragma: no cover - network path
            raise ChemDataError(
                "internal_error",
                f"OCSR provider returned non-JSON content: {exc}",
                hint="check the endpoint URL; it must return JSON",
            ) from exc
        return {
            "request": self.build_request(image),
            "rawResponse": parsed,
            "molecules": self.parse_response(parsed),
        }


def get_provider(name: str) -> type[UniParserProvider]:
    if (name or DEFAULT_PROVIDER).lower() not in {"uniparser"}:
        raise ChemDataError(
            "provider_not_configured",
            f"unknown OCSR provider {name!r}",
            hint="supported providers: uniparser",
        )
    return UniParserProvider


def _not_configured_error(config: OcsrConfig) -> ChemDataError:
    missing = ", ".join(config.missing) if config.missing else "credentials"
    return ChemDataError(
        "provider_not_configured",
        "OCSR provider is not configured (missing: " + missing + ")",
        hint=f"set {config.endpoint_env} to the full recognition endpoint URL and set "
        f"{config.api_key_env} to the API key in the environment, then rerun. "
        "No network call was made and no structure was fabricated. "
        "Use --dry-run to inspect the request payload offline.",
    )


# ---------------------------------------------------------------------------
# Commands
# ---------------------------------------------------------------------------
def _validate_image(path: str) -> dict[str, Any]:
    if not path:
        raise ChemDataError("missing_input", "missing image path", hint="pass --image scheme.png")
    suffix = os.path.splitext(path)[1].lower()
    if suffix not in IMAGE_SUFFIXES:
        raise ChemDataError(
            "missing_input",
            f"unsupported image extension {suffix or '(none)'}",
            hint="supported: " + ", ".join(IMAGE_SUFFIXES),
        )
    return image_ref(path)


def _config_from_options(options: dict[str, Any]) -> OcsrConfig:
    provider = options.get("--provider") or DEFAULT_PROVIDER
    timeout = options.get("--timeout")
    try:
        timeout_value = float(timeout) if timeout is not None else 30.0
    except (TypeError, ValueError) as exc:
        raise ChemDataError("missing_input", f"--timeout must be a number, got {timeout!r}", hint="e.g. --timeout 30") from exc
    if timeout_value <= 0:
        raise ChemDataError("missing_input", "--timeout must be positive", hint="e.g. --timeout 30")
    return resolve_config(
        provider=provider,
        endpoint=options.get("--endpoint"),
        api_key_env=options.get("--api-key-env") or DEFAULT_API_KEY_ENV,
        timeout=timeout_value,
    )


def detect(
    image_path: str,
    *,
    dry_run: bool = False,
    provider: str = DEFAULT_PROVIDER,
    endpoint: str | None = None,
    api_key_env: str = DEFAULT_API_KEY_ENV,
    timeout: float = 30.0,
) -> dict[str, Any]:
    ref = _validate_image(image_path)
    config = resolve_config(
        provider=provider, endpoint=endpoint, api_key_env=api_key_env, timeout=timeout
    )
    provider_impl = get_provider(config.provider)(config)
    warnings: list[str] = []
    if dry_run:
        if not config.configured:
            warnings.append("provider_not_configured")
        return {
            "provider": config.provider,
            "endpoint": config.endpoint_or_placeholder,
            "configured": config.configured,
            "missingEnv": config.missing,
            "dryRun": True,
            "image": ref,
            "request": provider_impl.wire_payload(ref, dry_run=True),
            "response": None,
            "molecules": [],
            "warnings": warnings,
        }
    if not config.configured:
        raise _not_configured_error(config)
    result = provider_impl.detect(ref)
    if not result["molecules"]:
        warnings.append("provider_returned_no_structures")
    return {
        "provider": config.provider,
        "endpoint": config.endpoint,
        "configured": True,
        "dryRun": False,
        "image": ref,
        "request": result["request"],
        "response": result["rawResponse"],
        "molecules": result["molecules"],
        "warnings": warnings,
    }


def detect_batch(
    directory: str,
    *,
    dry_run: bool = False,
    provider: str = DEFAULT_PROVIDER,
    endpoint: str | None = None,
    api_key_env: str = DEFAULT_API_KEY_ENV,
    timeout: float = 30.0,
) -> dict[str, Any]:
    if not directory:
        raise ChemDataError("missing_input", "missing --dir", hint="example: detect-batch --dir figures")
    if not os.path.isdir(directory):
        raise ChemDataError(
            "missing_input",
            f"directory not found: {directory}",
            hint="pass an existing directory containing structure images",
        )
    names = sorted(
        name
        for name in os.listdir(directory)
        if os.path.splitext(name)[1].lower() in IMAGE_SUFFIXES
        and os.path.isfile(os.path.join(directory, name))
    )
    if not names:
        raise ChemDataError(
            "missing_input",
            f"no structure images found in {directory}",
            hint="supported extensions: " + ", ".join(IMAGE_SUFFIXES),
        )
    config = resolve_config(
        provider=provider, endpoint=endpoint, api_key_env=api_key_env, timeout=timeout
    )
    if not dry_run and not config.configured:
        raise _not_configured_error(config)
    results = []
    for name in names:
        path = os.path.join(directory, name)
        entry = detect(
            path,
            dry_run=dry_run,
            provider=provider,
            endpoint=endpoint,
            api_key_env=api_key_env,
            timeout=timeout,
        )
        entry["imageName"] = name
        results.append(entry)
    warnings = sorted_unique(
        "provider_not_configured" if not config.configured else "",
        *(warning for entry in results for warning in entry.get("warnings", [])),
    )
    return {
        "dir": os.path.abspath(directory),
        "count": len(results),
        "dryRun": dry_run,
        "configured": config.configured,
        "provider": config.provider,
        "results": results,
        "warnings": warnings,
    }


def sorted_unique(*items: str) -> list[str]:
    """small local helper to keep warning lists deterministic"""
    found: set[str] = set()
    for item in items:
        if isinstance(item, (list, tuple)):
            found.update(value for value in item if value)
        elif item:
            found.add(item)
    return sorted(found)


def crop_region(image_path: str, bbox_text: str, out_path: str) -> dict[str, Any]:
    if not out_path:
        raise ChemDataError("missing_input", "missing output path", hint="pass -o crop.png")
    bbox = parse_bbox(bbox_text)
    data = crop_image(image_path, bbox, out_path)
    data["purpose"] = "ocsr_provider_crop"
    return data


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
_VALUE_FLAGS = ("--image", "--dir", "--out", "--bbox", "--provider", "--endpoint", "--api-key-env", "--timeout")


def _handle_detect(positionals: list[str], options: dict[str, Any]) -> dict[str, Any]:
    image = options.get("--image")
    if not image:
        raise ChemDataError("missing_input", "missing --image", hint='example: detect --image scheme.png --dry-run')
    config = _config_from_options(options)
    return detect(
        str(image),
        dry_run=bool(options.get("--dry-run")),
        provider=config.provider,
        endpoint=config.endpoint,
        api_key_env=config.api_key_env,
        timeout=config.timeout,
    )


def _handle_detect_batch(positionals: list[str], options: dict[str, Any]) -> dict[str, Any]:
    directory = options.get("--dir")
    if not directory:
        raise ChemDataError("missing_input", "missing --dir", hint="example: detect-batch --dir figures --dry-run")
    config = _config_from_options(options)
    return detect_batch(
        str(directory),
        dry_run=bool(options.get("--dry-run")),
        provider=config.provider,
        endpoint=config.endpoint,
        api_key_env=config.api_key_env,
        timeout=config.timeout,
    )


def _handle_crop_region(positionals: list[str], options: dict[str, Any]) -> dict[str, Any]:
    image = options.get("--image")
    if not image:
        raise ChemDataError("missing_input", "missing --image", hint='example: crop-region --image scheme.png --bbox "10,10,200,120" -o crop.png')
    bbox = options.get("--bbox")
    if not bbox:
        raise ChemDataError("missing_input", "missing --bbox", hint='example: --bbox "10,10,200,120"')
    out = options.get("--out")
    if not out:
        raise ChemDataError("missing_input", "missing output path", hint="pass -o crop.png")
    return crop_region(str(image), str(bbox), str(out))


_HANDLERS = {
    "detect": _handle_detect,
    "detect-batch": _handle_detect_batch,
    "crop-region": _handle_crop_region,
}

_SHORT_FLAGS = {"-o": "--out"}


def dispatch(argv: list[str]) -> tuple[str, dict[str, Any]]:
    positionals, options = parse_argv(
        argv,
        value_flags=_VALUE_FLAGS,
        bool_flags={"--json", "--dry-run"},
        short_flags=_SHORT_FLAGS,
    )
    if not positionals:
        raise ChemDataError(
            "missing_input",
            "missing ocsr subcommand",
            hint="subcommands: " + ", ".join(SUBCOMMANDS),
        )
    command = positionals[0].lower()
    if command not in _HANDLERS:
        raise ChemDataError(
            "missing_input",
            f"unknown ocsr subcommand {command!r}",
            hint="subcommands: " + ", ".join(SUBCOMMANDS),
        )
    return command, _HANDLERS[command](positionals[1:], options)


def main_cli(argv: list[str] | None = None) -> int:
    return main(TOOL, dispatch, argv)


if __name__ == "__main__":
    raise SystemExit(main_cli())
