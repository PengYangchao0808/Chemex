"""Opt-in collaborator authentication, reviewer identity, and per-paper claim locking.

When no token is configured (the default), the workbench stays strictly loopback-only
with zero behavior change.  When a strong token (>= 12 chars) is supplied, non-loopback
LAN binding is permitted, every API/page request requires a session cookie set via
POST /api/collab/login, reviewer names are stamped from the authenticated session, and
per-paper claim leases prevent two collaborators from overwriting the same paper.
"""
from __future__ import annotations

import hmac
import ipaddress
import json
import re
import secrets
import threading
import time
from datetime import datetime, timezone
from http.cookies import SimpleCookie
from pathlib import Path
from typing import Any

MIN_TOKEN_LENGTH = 12
COOKIE_NAME = "cx_collab"
SESSION_TTL_SECONDS = 24 * 3600
CLAIM_TTL_SECONDS = 2 * 3600
MAX_FAILED_ATTEMPTS = 5
LOCKOUT_SECONDS = 30
_NAME_RE = re.compile(r"^[\w.\-\u4e00-\u9fff ]{1,40}$")


class ClaimConflict(Exception):
    """Raised when another collaborator currently holds an active claim on a paper."""

    def __init__(self, paper_id: str, owner: str, expires_at: str) -> None:
        super().__init__(f"Paper {paper_id} is claimed by {owner} until {expires_at}")
        self.paper_id = paper_id
        self.owner = owner
        self.expires_at = expires_at


def sanitize_reviewer(raw: Any) -> str:
    text = str(raw or "").strip()
    text = re.sub(r"\s+", " ", text)
    if not text or not _NAME_RE.match(text):
        raise ValueError("reviewer name must be 1-40 letters, digits, CJK, space, '_', '-' or '.'")
    return text


def validate_bind_host(host: str | None, collab_token: str | None) -> str:
    raw = str(host or "127.0.0.1").strip()
    if raw.lower() == "localhost":
        raw = "127.0.0.1"
    if raw.startswith("[") and raw.endswith("]"):
        raw = raw[1:-1]
    addr = ipaddress.ip_address(raw)
    if not addr.is_loopback and len(str(collab_token or "")) < MIN_TOKEN_LENGTH:
        raise ValueError(
            f"Refusing non-loopback bind {host!r} without --collab-token / CHEMEX_COLLAB_TOKEN "
            f"(at least {MIN_TOKEN_LENGTH} chars)"
        )
    return str(addr)


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat()


class CollabState:
    """Thread-safe session & paper-claim manager; persists claims atomically to JSON."""

    def __init__(self, *, token: str | None = None, claims_path: Path | None = None) -> None:
        tok = str(token or "").strip()
        if tok and len(tok) < MIN_TOKEN_LENGTH:
            raise ValueError(f"collab token must be at least {MIN_TOKEN_LENGTH} characters")
        self._token = tok
        self._claims_path = Path(claims_path).resolve() if claims_path else None
        self._lock = threading.RLock()
        self._paper_locks: dict[str, threading.Lock] = {}
        self._sessions: dict[str, dict[str, Any]] = {}
        self._fails: dict[str, list[float]] = {}
        self._claims: dict[str, dict[str, Any]] = {}
        if self._claims_path and self._claims_path.is_file():
            try:
                loaded = json.loads(self._claims_path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    self._claims = loaded
            except (OSError, json.JSONDecodeError):
                self._claims = {}

    @property
    def enabled(self) -> bool:
        return bool(self._token)

    def paper_lock(self, paper_id: str) -> threading.Lock:
        with self._lock:
            lock = self._paper_locks.get(paper_id)
            if lock is None:
                lock = threading.Lock()
                self._paper_locks[paper_id] = lock
            return lock

    def _prune_locked(self, now: float) -> None:
        expired_s = [k for k, v in self._sessions.items() if float(v.get("expires_ts", 0)) <= now]
        for k in expired_s:
            self._sessions.pop(k, None)
        expired_c = [k for k, v in self._claims.items() if float(v.get("expires_ts", 0)) <= now]
        if expired_c:
            for k in expired_c:
                self._claims.pop(k, None)
            self._persist_claims_locked()

    def _persist_claims_locked(self) -> None:
        if self._claims_path is None:
            return
        self._claims_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self._claims_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self._claims, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(self._claims_path)

    def check_rate_limit(self, client_ip: str) -> None:
        now = time.time()
        with self._lock:
            recent = [t for t in self._fails.get(client_ip, []) if now - t < LOCKOUT_SECONDS]
            self._fails[client_ip] = recent
            if len(recent) >= MAX_FAILED_ATTEMPTS:
                raise PermissionError("too many failed login attempts; wait 30 seconds")

    def login(self, token: str, reviewer: str, client_ip: str) -> tuple[str, dict[str, Any]]:
        if not self.enabled:
            raise ValueError("collaborator auth is disabled")
        self.check_rate_limit(client_ip)
        clean_name = sanitize_reviewer(reviewer)
        if not hmac.compare_digest(str(token or ""), self._token):
            with self._lock:
                self._fails.setdefault(client_ip, []).append(time.time())
            raise PermissionError("invalid collaborator token")
        with self._lock:
            self._fails.pop(client_ip, None)
            now = time.time()
            self._prune_locked(now)
            sid = secrets.token_urlsafe(32)
            sess = {"reviewer": clean_name, "created_at": _iso(now), "expires_ts": now + SESSION_TTL_SECONDS}
            self._sessions[sid] = sess
            return sid, {"reviewer": clean_name, "expires_at": _iso(sess["expires_ts"])}

    def logout(self, cookie_header: str | None) -> None:
        sid = self._extract_sid(cookie_header)
        if sid:
            with self._lock:
                self._sessions.pop(sid, None)

    def _extract_sid(self, cookie_header: str | None) -> str | None:
        if not cookie_header:
            return None
        jar = SimpleCookie()
        try:
            jar.load(cookie_header)
        except Exception:
            return None
        morsel = jar.get(COOKIE_NAME)
        return morsel.value if morsel else None

    def authenticate(self, cookie_header: str | None) -> dict[str, Any] | None:
        if not self.enabled:
            return None
        sid = self._extract_sid(cookie_header)
        if not sid:
            return None
        with self._lock:
            now = time.time()
            self._prune_locked(now)
            sess = self._sessions.get(sid)
            if sess is None:
                return None
            return {"reviewer": sess["reviewer"], "expires_at": _iso(sess["expires_ts"])}

    def make_cookie(self, sid: str, *, secure: bool = False) -> str:
        attrs = [f"{COOKIE_NAME}={sid}", "Path=/", "HttpOnly", "SameSite=Lax", f"Max-Age={SESSION_TTL_SECONDS}"]
        if secure:
            attrs.append("Secure")
        return "; ".join(attrs)

    def clear_cookie(self) -> str:
        return f"{COOKIE_NAME}=; Path=/; HttpOnly; SameSite=Lax; Max-Age=0"

    def list_claims(self) -> dict[str, dict[str, Any]]:
        with self._lock:
            self._prune_locked(time.time())
            return {
                pid: {
                    "paper_id": pid,
                    "reviewer": c["reviewer"],
                    "claimed_at": c["claimed_at"],
                    "expires_at": _iso(float(c["expires_ts"])),
                }
                for pid, c in sorted(self._claims.items())
            }

    def claim(self, paper_id: str, reviewer: str, *, ttl_seconds: int = CLAIM_TTL_SECONDS) -> dict[str, Any]:
        pid = str(paper_id or "").strip()
        if not re.fullmatch(r"[A-Za-z0-9_-]+", pid):
            raise ValueError("invalid paper_id")
        clean_name = sanitize_reviewer(reviewer)
        with self._lock:
            now = time.time()
            self._prune_locked(now)
            existing = self._claims.get(pid)
            if existing and existing["reviewer"] != clean_name:
                raise ClaimConflict(pid, existing["reviewer"], _iso(float(existing["expires_ts"])))
            entry = {
                "paper_id": pid,
                "reviewer": clean_name,
                "claimed_at": existing["claimed_at"] if existing else _iso(now),
                "expires_ts": now + max(60, int(ttl_seconds)),
            }
            self._claims[pid] = entry
            self._persist_claims_locked()
            return {
                "paper_id": pid,
                "reviewer": clean_name,
                "claimed_at": entry["claimed_at"],
                "expires_at": _iso(entry["expires_ts"]),
            }

    def release(self, paper_id: str, reviewer: str, *, force: bool = False) -> bool:
        pid = str(paper_id or "").strip()
        clean_name = sanitize_reviewer(reviewer)
        with self._lock:
            self._prune_locked(time.time())
            existing = self._claims.get(pid)
            if not existing:
                return False
            if not force and existing["reviewer"] != clean_name:
                raise ClaimConflict(pid, existing["reviewer"], _iso(float(existing["expires_ts"])))
            self._claims.pop(pid, None)
            self._persist_claims_locked()
            return True

    def check_write_allowed(self, paper_id: str, reviewer: str) -> None:
        if not paper_id:
            return
        with self._lock:
            self._prune_locked(time.time())
            existing = self._claims.get(paper_id)
            if existing and existing["reviewer"] != reviewer:
                raise ClaimConflict(paper_id, existing["reviewer"], _iso(float(existing["expires_ts"])))
