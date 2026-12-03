"""Probe which route models actually answer a molecule-image prompt with SMILES (not reasoning-only)."""
from __future__ import annotations

import base64
import concurrent.futures
import json
import sys
import time
import urllib.error
import urllib.request
import uuid

sys.path.insert(0, ".")
sys.path.insert(0, "tmp/v012-molecule/pylibs")
sys.path.insert(0, "benchmark/v012/molecule")
from benchmark.runners import _read_credential  # noqa: E402
from vision_ocsr import clean_smiles, load_rows  # noqa: E402

CANDIDATES = ["glm-5.3-flash", "qwen3.8-flash", "gemini-4-argon", "claude-haiku-5-5",
              "mimo-v2.6-flash", "gpt-6-luna", "deepseek-v4.1-flash", "hy4-flash"]
PROMPT = ("Return ONLY the SMILES string for the molecule in this image on a single line. "
          "No prose, no markdown, no explanation.")


def call(model: str, b64: str, key: str, max_tokens: int = 4000) -> dict:
    body = {"model": model, "messages": [{"role": "user", "content": [
        {"type": "text", "text": PROMPT},
        {"type": "image_url", "image_url": {"url": "data:image/png;base64," + b64}}]}],
        "max_tokens": max_tokens, "temperature": 0.0, "stream": False}
    request = urllib.request.Request(
        "https://opencode.ai/inference/go/v1/chat/completions",
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json", "Authorization": "Bearer " + key,
                 "User-Agent": "chemex-v012-probe/1.0", "x-opencode-session": str(uuid.uuid4())},
        method="POST")
    started = time.perf_counter()
    try:
        with urllib.request.urlopen(request, timeout=300) as response:
            payload = json.loads(response.read().decode())
        choice = (payload.get("choices") or [{}])[0]
        message = choice.get("message") or {}
        content = message.get("content") or ""
        if isinstance(content, list):
            content = "".join(part.get("text", "") for part in content if isinstance(part, dict))
        return {"model": model, "status": 200, "finish": choice.get("finish_reason"),
                "contentChars": len(content), "content": content[:200],
                "smiles": clean_smiles(content), "reasoningChars": len(message.get("reasoning_content") or ""),
                "usage": payload.get("usage"), "seconds": round(time.perf_counter() - started, 1)}
    except urllib.error.HTTPError as exc:
        return {"model": model, "status": exc.code, "error": exc.read().decode("utf-8", "replace")[:200]}
    except Exception as exc:  # noqa: BLE001
        return {"model": model, "status": None, "error": f"{type(exc).__name__}: {exc}"[:200]}


def main() -> int:
    key = _read_credential("OPENCODE_GO_API_KEY")
    sample = load_rows("ACS", 1, 20261203)[0]
    b64 = base64.b64encode(sample["imageBytes"]).decode()
    print("gold:", sample["goldSmiles"])
    results = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=len(CANDIDATES)) as pool:
        for result in pool.map(lambda model: call(model, b64, key), CANDIDATES):
            results.append(result)
            print(json.dumps({k: v for k, v in result.items() if k != "usage"}, ensure_ascii=False))
    with open("benchmark/reports/v012/molecule/vision-model-probe.json", "w", encoding="utf-8") as handle:
        json.dump({"gold": sample["goldSmiles"], "results": results}, handle, ensure_ascii=False, indent=2)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
