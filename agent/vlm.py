"""File-first VLM gateway for ChemEx P4 multi-agent extraction.

The gateway sends *real* request packets (prompt + image paths + SHA-256
digests) to either (a) an OpenAI-compatible multimodal endpoint configured by
environment variables, or (b) a DSH host relay directory whose responses are
written by a multimodal agent that actually inspected the images.  It never
invents a model answer: with neither a live endpoint nor a recorded response it
raises :class:`VLMUnavailable`.

Every request is addressed by a caller-supplied ``request_id`` plus a digest
of (role, prompt version, prompt, ordered image hashes).  Cached answers whose
digest no longer matches are never reused.  Each call is accounted in
``token_usage.jsonl`` (API usage when present, otherwise explicitly marked
estimates).
"""
from __future__ import annotations

import base64
import hashlib
import json
import math
import os
import re
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Mapping


PROMPT_VERSION = "chemex.vlm.p4.20261219"
REQUEST_SCHEMA = "chemex.vlm-agent-request.v1"
RESPONSE_SCHEMA = "chemex.vlm-agent-response.v1"
USAGE_SCHEMA = "chemex.vlm-usage.v1"
_REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,95}$")


def _file_key(request_id: str) -> str:
    """Filesystem-safe key; logical ids keep ':' namespaces."""
    return re.sub(r"[^A-Za-z0-9._-]", "__", request_id)


def utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def sha256_text(text: str) -> str:
    return hashlib.sha256(str(text).encode("utf-8")).hexdigest()


def sha256_file(path: str | Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


class VLMError(RuntimeError):
    """Base class for gateway errors; ``code`` is machine readable."""

    def __init__(self, message: str, *, code: str | None = None, request_id: str | None = None):
        super().__init__(message)
        self.code = code or type(self).__name__
        self.request_id = request_id


class VLMUnavailable(VLMError):
    """No live endpoint and no recorded answer for this request."""

    def __init__(self, message: str, *, request_id: str | None = None):
        super().__init__(message, code="VLM_UNAVAILABLE", request_id=request_id)


class VLMResponsePending(VLMError):
    """The request packet was written; a host VLM must answer it."""

    def __init__(self, request_id: str, request_path: str):
        super().__init__(f"VLM_RESPONSE_PENDING:{request_id}:{request_path}",
                         code="VLM_RESPONSE_PENDING", request_id=request_id)
        self.request_path = request_path


class VLMResponseInvalid(VLMError):
    """The response was malformed, stale, or failed the requested schema."""

    def __init__(self, message: str, *, code: str = "VLM_RESPONSE_INVALID", request_id: str | None = None):
        super().__init__(message, code=code, request_id=request_id)


def _canonical_digest(value: Any) -> str:
    return sha256_text(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")))


def estimate_text_tokens(text: str) -> int:
    """Rough tokenizer-agnostic estimate; always reported as an estimate."""
    return max(1, int(math.ceil(len(str(text or "")) / 4.0)))


def estimate_image_tokens(width: int, height: int) -> int:
    """Conservative 750 px/token image estimate (reported, never metered)."""
    return max(1, int(math.ceil((int(width) * int(height)) / 750.0)))


def _image_meta(path: str | Path) -> dict[str, Any]:
    p = Path(path).resolve()
    if not p.is_file():
        raise VLMError(f"image not found: {p}", code="VLM_IMAGE_MISSING")
    try:
        from PIL import Image

        with Image.open(p) as im:
            w, h = im.size
    except Exception as exc:  # pragma: no cover - corrupt image
        raise VLMError(f"image not decodable: {p}: {type(exc).__name__}", code="VLM_IMAGE_INVALID") from exc
    return {"path": str(p), "sha256": sha256_file(p), "width": int(w), "height": int(h),
            "est_image_tokens": estimate_image_tokens(w, h)}


def strip_json_fence(text: str) -> str:
    """Return the JSON object/array inside an optional fenced model reply."""
    s = str(text or "").strip()
    m = re.match(r"^```(?:json)?\s*(.*?)\s*```$", s, flags=re.S | re.I)
    if m:
        return m.group(1).strip()
    start = min([i for i in (s.find("{"), s.find("[")) if i >= 0] or [-1])
    if start > 0:
        s = s[start:]
    return s.strip()


def parse_json_text(text: str) -> Any:
    s = strip_json_fence(text)
    try:
        return json.loads(s)
    except Exception as exc:
        raise VLMResponseInvalid(f"model reply is not valid JSON: {exc}", code="VLM_JSON_INVALID") from exc


def _check_required_schema(data: Any, schema: Mapping[str, Any] | None) -> None:
    """Small, dependency-free subset of JSON Schema (type/required/properties)."""
    if not isinstance(schema, Mapping):
        return
    expected = schema.get("type")
    if expected == "object" and not isinstance(data, dict):
        raise VLMResponseInvalid("response root must be an object", code="VLM_SCHEMA_INVALID")
    if expected == "array" and not isinstance(data, list):
        raise VLMResponseInvalid("response root must be an array", code="VLM_SCHEMA_INVALID")
    if isinstance(data, dict):
        for key in schema.get("required") or []:
            if key not in data:
                raise VLMResponseInvalid(f"response missing required field: {key}", code="VLM_SCHEMA_INVALID")
        for key, sub in (schema.get("properties") or {}).items():
            if key in data and isinstance(sub, Mapping):
                if sub.get("type") == "array" and not isinstance(data[key], list):
                    raise VLMResponseInvalid(f"field {key} must be an array", code="VLM_SCHEMA_INVALID")
                if sub.get("type") == "object" and not isinstance(data[key], dict):
                    raise VLMResponseInvalid(f"field {key} must be an object", code="VLM_SCHEMA_INVALID")


@dataclass
class VLMResponse:
    request_id: str
    role: str
    data: Any
    text: str
    provider: str
    model: str
    digest: str
    cache_hit: bool
    usage: dict[str, Any]
    image_sha256: list[str]
    request_path: str | None = None
    response_path: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {"request_id": self.request_id, "role": self.role, "data": self.data,
                "provider": self.provider, "model": self.model, "digest": self.digest,
                "cache_hit": self.cache_hit, "usage": self.usage,
                "image_sha256": self.image_sha256, "request_path": self.request_path,
                "response_path": self.response_path}


class VLMGateway:
    """Two-phase gateway: write a grounded request, consume a recorded/live answer.

    Parameters
    ----------
    out_dir: per-run gateway directory (requests/, responses/, cache/, usage log).
    responses_dir: optional extra directory searched for ``<request_id>.json``.
    live_client: optional callable accepting a request payload and returning
        ``{"data": ..., "usage": ..., "provider": ..., "model": ...}``.
        If omitted and ``from_env()`` is used, OpenAI-compatible HTTP is used.
    """

    def __init__(self, out_dir: str | Path, *, responses_dir: str | Path | None = None,
                 live_client: Callable[[dict[str, Any]], Mapping[str, Any]] | None = None,
                 provider: str = "host-relay", model: str = "dsh-host-multimodal",
                 prompt_version: str = PROMPT_VERSION, env: Mapping[str, str] | None = None):
        self.out_dir = Path(out_dir).resolve()
        self.requests_dir = self.out_dir / "requests"
        self.responses_dir = Path(responses_dir).resolve() if responses_dir else self.out_dir / "responses"
        self.cache_dir = self.out_dir / "cache"
        self.usage_path = self.out_dir / "token_usage.jsonl"
        for d in (self.requests_dir, self.responses_dir, self.cache_dir):
            d.mkdir(parents=True, exist_ok=True)
        self.live_client = live_client
        self.provider = provider
        self.model = model
        self.prompt_version = prompt_version
        self.env = dict(os.environ if env is None else env)
        self._live_announced = False

    @classmethod
    def from_env(cls, out_dir: str | Path, *, responses_dir: str | Path | None = None,
                 env: Mapping[str, str] | None = None) -> "VLMGateway":
        env2 = dict(os.environ if env is None else env)
        base = env2.get("CHEMEX_VLM_BASE_URL") or ""
        client = OpenAICompatClient.from_env(env2) if base else None
        gw = cls(out_dir, responses_dir=responses_dir, live_client=client,
                 provider="openai-compatible" if client else "host-relay",
                 model=(client.model if client else "dsh-host-multimodal"), env=env2)
        return gw

    # ------------------------------------------------------------------
    def digest_for(self, *, role: str, prompt: str, images: list[dict[str, Any]]) -> str:
        return _canonical_digest({"prompt_version": self.prompt_version, "role": role,
                                  "prompt": prompt, "images": [i["sha256"] for i in images]})

    def _read_usage(self) -> list[dict[str, Any]]:
        if not self.usage_path.is_file():
            return []
        out: list[dict[str, Any]] = []
        for line in self.usage_path.read_text(encoding="utf-8").splitlines():
            try:
                row = json.loads(line)
            except Exception:
                continue
            if isinstance(row, dict):
                out.append(row)
        return out

    def _append_usage(self, entry: dict[str, Any]) -> None:
        self.usage_path.parent.mkdir(parents=True, exist_ok=True)
        with open(self.usage_path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n")

    def _normalise_usage(self, raw: Mapping[str, Any] | None, *, prompt: str, images: list[dict[str, Any]],
                         output_text: str) -> dict[str, Any]:
        raw = dict(raw or {})
        if any(k in raw for k in ("prompt_tokens", "completion_tokens", "input_tokens", "output_tokens")):
            inp = raw.get("input_tokens", raw.get("prompt_tokens", 0)) or 0
            out = raw.get("output_tokens", raw.get("completion_tokens", 0)) or 0
            img = raw.get("image_tokens", 0) or 0
            return {"input_tokens": int(inp), "output_tokens": int(out), "image_tokens": int(img),
                    "total_tokens": int(inp) + int(out) + int(img), "estimated": bool(raw.get("estimated", False)),
                    "source": "provider_usage"}
        inp = int(raw.get("input_tokens") or 0) or estimate_text_tokens(prompt)
        out = int(raw.get("output_tokens") or 0) or estimate_text_tokens(output_text)
        img = int(raw.get("image_tokens") or 0) or sum(int(i.get("est_image_tokens") or 0) for i in images)
        return {"input_tokens": inp, "output_tokens": out, "image_tokens": img,
                "total_tokens": inp + out + img, "estimated": True, "source": "gateway_estimate"}

    def _load_response_file(self, path: Path) -> dict[str, Any]:
        try:
            raw = json.loads(path.read_text(encoding="utf-8-sig"))
        except Exception as exc:
            raise VLMResponseInvalid(f"recorded response is not valid JSON: {path}: {exc}",
                                     code="VLM_JSON_INVALID") from exc
        if not isinstance(raw, dict):
            raise VLMResponseInvalid(f"recorded response must be an object: {path}")
        return raw

    def ask(self, request_id: str, *, role: str, prompt: str, images: list[str | Path] | None = None,
            expect_json: bool = True, schema: Mapping[str, Any] | None = None,
            metadata: Mapping[str, Any] | None = None, model: str | None = None) -> VLMResponse:
        if not _REQUEST_ID_RE.match(request_id):
            raise VLMError(f"invalid request_id: {request_id!r}", code="VLM_REQUEST_ID_INVALID")
        imgs = [_image_meta(p) for p in (images or [])]
        digest = self.digest_for(role=role, prompt=prompt, images=imgs)
        short = digest[:12]
        fkey = _file_key(request_id)
        req_path = self.requests_dir / f"{fkey}.request.json"
        cache_path = self.cache_dir / f"{fkey}.{short}.json"
        resp_path = self.responses_dir / f"{fkey}.json"
        wanted_model = model or (self.env.get("CHEMEX_VLM_TEXT_MODEL") if role.startswith("agent3") else None) or self.model

        if cache_path.is_file():
            cached = self._load_response_file(cache_path)
            data = cached.get("data")
            text = str(cached.get("text") or json.dumps(data, ensure_ascii=False))
            if expect_json and data is None and text:
                data = parse_json_text(text)
            _check_required_schema(data, schema)
            usage = dict(cached.get("usage") or {})
            usage["cache_hit"] = True
            entry = self._usage_entry(request_id, role, cached.get("provider") or self.provider,
                                      cached.get("model") or wanted_model, usage, cache_hit=True,
                                      images=imgs, digest=digest)
            self._append_usage(entry)
            return VLMResponse(request_id=request_id, role=role, data=data, text=text,
                               provider=str(cached.get("provider") or self.provider),
                               model=str(cached.get("model") or wanted_model), digest=digest,
                               cache_hit=True, usage=usage, image_sha256=[i["sha256"] for i in imgs],
                               request_path=str(req_path), response_path=str(cached.get("response_path") or resp_path))

        payload: dict[str, Any] | None = None
        provider = self.provider
        used_model = wanted_model
        source_path: Path | None = None
        if resp_path.is_file():
            raw = self._load_response_file(resp_path)
            if str(raw.get("request_id") or "") and str(raw.get("request_id")) != request_id:
                raise VLMResponseInvalid("response request_id mismatch", code="VLM_REQUEST_ID_MISMATCH", request_id=request_id)
            rdig = raw.get("request_digest")
            if rdig and str(rdig) != digest:
                raise VLMResponseInvalid("recorded response was produced for a different prompt/image digest",
                                         code="VLM_DIGEST_MISMATCH", request_id=request_id)
            if raw.get("ok") is False:
                raise VLMResponseInvalid(str(raw.get("error") or "recorded response is not ok"),
                                         code="VLM_RESPONSE_REJECTED", request_id=request_id)
            data = raw.get("data") if "data" in raw else {k: v for k, v in raw.items()
                                                            if k not in {"schema", "request_id", "request_digest", "provider", "model", "usage", "usage_note", "ok"}}
            text = str(raw.get("text") or "")
            if data is None and text:
                data = parse_json_text(text) if expect_json else None
            elif expect_json and isinstance(data, str):
                data = parse_json_text(data)
            _check_required_schema(data, schema)
            payload = {"data": data, "text": text or json.dumps(data, ensure_ascii=False),
                       "usage": dict(raw.get("usage") or {}), "provider": str(raw.get("provider") or provider),
                       "model": str(raw.get("model") or used_model), "source_path": str(resp_path)}
        elif self.live_client is not None:
            # Live endpoint is attempted only when no recorded response exists.
            request_payload = {"request_id": request_id, "role": role, "prompt": prompt,
                               "prompt_version": self.prompt_version, "model": wanted_model,
                               "images": imgs, "expect_json": expect_json}
            try:
                live = dict(self.live_client(request_payload) or {})
            except VLMError:
                raise
            except Exception as exc:
                raise VLMUnavailable(f"live VLM call failed: {type(exc).__name__}: {exc}", request_id=request_id) from exc
            data = live.get("data")
            text = str(live.get("text") or "")
            if data is None and text:
                data = parse_json_text(text)
            _check_required_schema(data, schema)
            payload = {"data": data, "text": text or json.dumps(data, ensure_ascii=False),
                       "usage": dict(live.get("usage") or {}), "provider": str(live.get("provider") or provider),
                       "model": str(live.get("model") or wanted_model)}
        else:
            # First phase: materialise the request for the DSH host agent.
            packet = {"schema": REQUEST_SCHEMA, "request_id": request_id, "role": role,
                      "prompt_version": self.prompt_version, "request_digest": digest,
                      "created_at": utc_now(), "prompt": prompt, "expect_json": expect_json,
                      "schema_hint": dict(schema or {}), "images": imgs,
                      "response_path": str(resp_path),
                      "response_contract": {"schema": RESPONSE_SCHEMA, "request_id": request_id,
                                            "request_digest": digest, "data": "JSON object per prompt",
                                            "provider": "dsh-subagent", "model": "<model id>",
                                            "usage": {"estimated": True}},
                      "metadata": dict(metadata or {})}
            req_path.write_text(json.dumps(packet, ensure_ascii=False, indent=2, sort_keys=True), encoding="utf-8")
            raise VLMResponsePending(request_id, str(req_path))

        assert payload is not None
        usage = self._normalise_usage(payload.get("usage"), prompt=prompt, images=imgs,
                                      output_text=payload.get("text") or "")
        provider2 = str(payload.get("provider") or provider)
        model2 = str(payload.get("model") or used_model)
        cached = {"schema": RESPONSE_SCHEMA, "request_id": request_id, "request_digest": digest,
                  "provider": provider2, "model": model2, "data": payload.get("data"),
                  "text": payload.get("text"), "usage": usage,
                  "response_path": payload.get("source_path") or str(resp_path),
                  "cached_at": utc_now()}
        cache_path.write_text(json.dumps(cached, ensure_ascii=False, indent=2, sort_keys=True), encoding="utf-8")
        entry = self._usage_entry(request_id, role, provider2, model2, usage, cache_hit=False,
                                  images=imgs, digest=digest)
        self._append_usage(entry)
        return VLMResponse(request_id=request_id, role=role, data=payload.get("data"),
                           text=str(payload.get("text") or json.dumps(payload.get("data"), ensure_ascii=False)),
                           provider=provider2, model=model2, digest=digest, cache_hit=False,
                           usage=usage, image_sha256=[i["sha256"] for i in imgs],
                           request_path=str(req_path), response_path=payload.get("source_path") or str(resp_path))

    def _usage_entry(self, request_id: str, role: str, provider: str, model: str,
                     usage: Mapping[str, Any], *, cache_hit: bool, images: list[dict[str, Any]], digest: str) -> dict[str, Any]:
        return {"schema": USAGE_SCHEMA, "at": utc_now(), "request_id": request_id, "role": role,
                "paper_id": request_id.split(":", 1)[0], "provider": provider, "model": model,
                "cache_hit": bool(cache_hit), "charged": not bool(cache_hit),
                "request_digest": digest, "image_count": len(images),
                "image_sha256": [i["sha256"] for i in images],
                "input_tokens": int(usage.get("input_tokens") or 0),
                "output_tokens": int(usage.get("output_tokens") or 0),
                "image_tokens": int(usage.get("image_tokens") or 0),
                "total_tokens": int(usage.get("total_tokens") or 0),
                "estimated": bool(usage.get("estimated", True)),
                "usage_source": usage.get("source") or "unknown",
                "latency_ms": usage.get("latency_ms")}

    def summary(self) -> dict[str, Any]:
        entries = self._read_usage()
        charged = [e for e in entries if e.get("charged")]
        by_role: dict[str, dict[str, Any]] = {}
        by_paper: dict[str, dict[str, Any]] = {}
        by_model: dict[str, dict[str, Any]] = {}

        def acc(bucket: dict[str, Any], e: Mapping[str, Any]) -> None:
            bucket["calls"] = int(bucket.get("calls") or 0) + 1
            for k in ("input_tokens", "output_tokens", "image_tokens", "total_tokens"):
                bucket[k] = int(bucket.get(k) or 0) + int(e.get(k) or 0)
            if e.get("estimated"):
                bucket["estimated"] = True

        for e in charged:
            acc(by_role.setdefault(str(e.get("role")), {}), e)
            acc(by_paper.setdefault(str(e.get("paper_id")), {}), e)
            acc(by_model.setdefault(str(e.get("model")), {}), e)
        totals = {k: sum(int(e.get(k) or 0) for e in charged)
                  for k in ("input_tokens", "output_tokens", "image_tokens", "total_tokens")}
        totals["calls"] = len(charged)
        totals["cache_hit_calls"] = sum(1 for e in entries if e.get("cache_hit"))
        totals["estimated"] = any(bool(e.get("estimated")) for e in charged)
        return {"schema": "chemex.vlm-usage-summary.v1", "generated_at": utc_now(),
                "request_id": "all", "totals": totals, "by_role": by_role, "by_paper": by_paper,
                "by_model": by_model, "entries": entries}


class OpenAICompatClient:
    """Minimal stdlib OpenAI-compatible multimodal chat client (opt-in by env)."""

    def __init__(self, base_url: str, api_key: str, model: str, *, timeout_s: float = 120.0,
                 opener: Callable[..., Any] | None = None, max_tokens: int = 4096):
        self.base_url = str(base_url).rstrip("/")
        self.api_key = str(api_key or "")
        self.model = model
        self.timeout_s = float(timeout_s)
        self.opener = opener or urllib.request.urlopen
        self.max_tokens = int(max_tokens)

    @classmethod
    def from_env(cls, env: Mapping[str, str]) -> "OpenAICompatClient | None":
        base = env.get("CHEMEX_VLM_BASE_URL")
        model = env.get("CHEMEX_VLM_MODEL")
        if not base or not model:
            return None
        key = env.get("CHEMEX_VLM_API_KEY") or env.get("OPENAI_API_KEY") or ""
        try:
            timeout = float(env.get("CHEMEX_VLM_TIMEOUT_S") or 120)
        except ValueError:
            timeout = 120.0
        return cls(base, key, model, timeout_s=timeout,
                   max_tokens=int(env.get("CHEMEX_VLM_MAX_TOKENS") or 4096))

    def _endpoint(self) -> str:
        u = self.base_url
        if u.endswith("/chat/completions"):
            return u
        if u.endswith("/v1"):
            return u + "/chat/completions"
        return u + "/v1/chat/completions"

    def __call__(self, request: Mapping[str, Any]) -> dict[str, Any]:
        content: list[dict[str, Any]] = [{"type": "text", "text": str(request.get("prompt") or "")}]
        for img in request.get("images") or []:
            path = Path(str(img["path"]))
            b64 = base64.b64encode(path.read_bytes()).decode("ascii")
            content.append({"type": "image_url", "image_url": {"url": "data:image/png;base64," + b64}})
        body = {"model": request.get("model") or self.model,
                "messages": [{"role": "user", "content": content}],
                "temperature": 0, "max_tokens": self.max_tokens}
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = "Bearer " + self.api_key
        req = urllib.request.Request(self._endpoint(), data=data, headers=headers, method="POST")
        t0 = time.perf_counter()
        try:
            with self.opener(req, timeout=self.timeout_s) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")[:500] if hasattr(exc, "read") else str(exc)
            raise VLMUnavailable(f"VLM HTTP {getattr(exc, 'code', '?')}: {detail}",
                                 request_id=str(request.get("request_id") or "")) from exc
        except Exception as exc:
            raise VLMUnavailable(f"VLM HTTP failed: {type(exc).__name__}: {exc}",
                                 request_id=str(request.get("request_id") or "")) from exc
        latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        try:
            msg = payload["choices"][0]["message"]
            text = msg.get("content") or ""
            if isinstance(text, list):
                text = "".join(str(x.get("text") or "") for x in text if isinstance(x, Mapping))
        except Exception as exc:
            raise VLMResponseInvalid(f"unexpected chat completion shape: {exc}", code="VLM_HTTP_SHAPE") from exc
        usage_raw = payload.get("usage") or {}
        usage = {"input_tokens": int(usage_raw.get("prompt_tokens") or 0),
                 "output_tokens": int(usage_raw.get("completion_tokens") or 0),
                 "image_tokens": int(usage_raw.get("image_tokens") or 0),
                 "estimated": not bool(usage_raw), "latency_ms": latency_ms,
                 "source": "provider_usage" if usage_raw else "gateway_estimate"}
        return {"data": parse_json_text(text) if request.get("expect_json") else None,
                "text": text, "usage": usage, "provider": "openai-compatible",
                "model": str(body["model"])}


__all__ = ["PROMPT_VERSION", "REQUEST_SCHEMA", "RESPONSE_SCHEMA", "USAGE_SCHEMA",
           "VLMError", "VLMUnavailable", "VLMResponsePending", "VLMResponseInvalid",
           "VLMResponse", "VLMGateway", "OpenAICompatClient", "parse_json_text",
           "strip_json_fence", "estimate_text_tokens", "estimate_image_tokens", "sha256_file",
           "sha256_text", "utc_now"]
