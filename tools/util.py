from __future__ import annotations
import hashlib, json, os, re, tempfile
from datetime import datetime, timezone
from pathlib import Path
def now_iso() -> str: return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
def sha256_bytes(value: bytes) -> str: return hashlib.sha256(value).hexdigest()
def sha256_text(value: str) -> str: return sha256_bytes(value.encode("utf-8"))
def sha256_file(path: str | Path) -> str:
    with open(path, "rb") as fh: return hashlib.file_digest(fh, "sha256").hexdigest()
def canonical_json(value) -> str: return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
def sha256_json(value) -> str: return sha256_text(canonical_json(value))
def write_text_atomic(path: str | Path, text: str) -> None:
    path = Path(path); path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".chemex-", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as fh: fh.write(text.encode("utf-8")); fh.flush(); os.fsync(fh.fileno())
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp): os.unlink(tmp)
def write_json_atomic(path: str | Path, value) -> None:
    write_text_atomic(path, json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n")
def read_json(path: str | Path):
    with open(path, "r", encoding="utf-8") as fh: return json.load(fh)
def relpath(path: str | Path, start: str | Path) -> str:
    """Portable relative path for storage, never an absolute path."""
    return Path(os.path.relpath(Path(path).resolve(), Path(start).resolve())).as_posix()
def compact_ws(value: str) -> str: return re.sub(r"\s+", " ", value).strip()
