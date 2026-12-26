"""Disposable SQLite index of completed MCS patterns. No mutable atom maps or verdicts."""

from __future__ import annotations

from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
import time

from chemex import paths
from chemex.tools import mcs_solver as solver


def location(workspace):
    root = Path(workspace).resolve()
    directory = root / ".cache/chemex/mcs/v1"
    file = directory / "patterns.sqlite3"
    if directory.resolve() != directory or file.is_symlink():
        return None
    for base in (root, paths.ROOT.resolve()):
        if any(
            file.is_relative_to((base / area).resolve())
            for area in ("data/reactions", "dsh-plugin-chemdata")
        ):
            return None
    if file.is_relative_to(paths.prod_db(root).parent):
        return None
    if file.exists() and file.stat().st_nlink != 1:
        return None
    return file


def _digest(key, value):
    return sha256((key + value).encode("utf8")).hexdigest()


class Cache:
    def __init__(self, workspace, cooldown=300):
        self.file = None
        self.errors = 0
        self.cooldown = cooldown
        self.deferred = 0
        if workspace is not None:
            try:
                self.file = location(workspace)
                if self.file is None:
                    self.errors += 1
                    return
                self.file.parent.mkdir(parents=True, exist_ok=True)
                with closing(self._connect()) as c:
                    c.execute(
                        "CREATE TABLE IF NOT EXISTS patterns (key TEXT PRIMARY KEY, value TEXT NOT NULL, digest TEXT NOT NULL)"
                    )
                    c.execute(
                        "CREATE TABLE IF NOT EXISTS cancellations (key TEXT PRIMARY KEY, attempted_at REAL NOT NULL)"
                    )
            except (OSError, sqlite3.Error, RuntimeError):
                self.errors += 1
                self.file = None

    def _connect(self):
        return sqlite3.connect(self.file, timeout=1.0)

    def read(self, requests):
        found = {}
        if not self.file or not requests:
            return found
        keyed = {r.key: r for r in requests}
        keys = list(keyed)
        try:
            with closing(self._connect()) as c:
                for i in range(0, len(keys), 400):
                    batch = keys[i : i + 400]
                    marks = ",".join("?" * len(batch))
                    rows = c.execute(
                        f"SELECT key,value,digest FROM patterns WHERE key IN ({marks})", batch
                    ).fetchall()
                    for key, value, digest in rows:
                        try:
                            if _digest(key, value) != digest:
                                raise ValueError("invalid checksum")
                            pattern, atoms, bonds = json.loads(value)
                            if (
                                type(pattern) is not str
                                or type(atoms) is not int
                                or type(bonds) is not int
                            ):
                                raise ValueError("invalid pattern record")
                            result = solver.Result("completed", pattern, atoms, bonds)
                            if not solver.valid(keyed[key], result):
                                raise ValueError("invalid pattern")
                            found[keyed[key]] = result
                        except (TypeError, ValueError, RuntimeError, OverflowError):
                            self.errors += 1
                    if self.cooldown:
                        now = time.time()
                        rows = c.execute(
                            f"SELECT key FROM cancellations WHERE key IN ({marks}) AND attempted_at BETWEEN ? AND ?",
                            [*batch, now - self.cooldown, now],
                        )
                        for (key,) in rows:
                            if keyed[key] not in found:
                                self.deferred += 1
                                found[keyed[key]] = solver.Result("canceled")
        except sqlite3.Error:
            self.errors += 1
        return found

    def write(self, results):
        if not self.file:
            return
        rows = []
        for request, result in results.items():
            if result.status != "completed":
                continue
            value = json.dumps([result.smarts, result.atoms, result.bonds], separators=(",", ":"))
            key = request.key
            rows.append((key, value, _digest(key, value)))
        canceled = [
            (req.key, time.time())
            for req, result in results.items()
            if self.cooldown and result.status == "canceled"
        ]
        if rows or canceled:
            try:
                with closing(self._connect()) as c, c:
                    c.executemany(
                        "INSERT OR REPLACE INTO patterns(key,value,digest) VALUES(?,?,?)", rows
                    )
                    c.executemany("DELETE FROM cancellations WHERE key=?", [(r[0],) for r in rows])
                    c.execute("DELETE FROM cancellations WHERE attempted_at < ?", (time.time() - 86400,))
                    c.executemany(
                        "INSERT OR REPLACE INTO cancellations(key,attempted_at) VALUES(?,?)", canceled
                    )
            except sqlite3.Error:
                self.errors += 1
