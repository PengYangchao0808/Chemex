#!/usr/bin/env python3
"""Drive the workbench + reusable Ketcher iframe in real headless Chrome.

Requires: websocket-client and a local Chrome/Edge executable. It starts the
loopback ChemEx editor in-process, opens one existing reaction in edit mode,
waits for the re-used legacy Ketcher bundle to signal ready, then writes a
screenshot and a small JSON evidence record. It never clicks confirm.
"""
from __future__ import annotations

import argparse
import base64
import json
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from chemex import editor, store  # noqa: E402
from websocket import create_connection  # noqa: E402


def free_port() -> int:
    s = socket.socket(); s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]; s.close(); return port


class CDP:
    def __init__(self, ws_url: str):
        self.ws = create_connection(ws_url, timeout=20)
        self.next_id = 0
        self.events: list[dict] = []

    def call(self, method: str, params: dict | None = None) -> dict:
        self.next_id += 1
        wanted = self.next_id
        self.ws.send(json.dumps({"id": wanted, "method": method, "params": params or {}}))
        deadline = time.time() + 30
        while time.time() < deadline:
            msg = json.loads(self.ws.recv())
            if msg.get("id") == wanted:
                if "error" in msg:
                    raise RuntimeError(f"{method}: {msg['error']}")
                return msg.get("result", {})
            if msg.get("method", "") in {"Runtime.exceptionThrown", "Runtime.consoleAPICalled", "Log.entryAdded"}:
                self.events.append(msg)
        raise TimeoutError(method)

    def evaluate(self, expression: str):
        result = self.call("Runtime.evaluate", {"expression": expression, "returnByValue": True, "awaitPromise": True})
        if result.get("exceptionDetails"):
            raise RuntimeError(result["exceptionDetails"].get("text"))
        return (result.get("result") or {}).get("value")

    def close(self):
        self.ws.close()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data-dir", default=str(ROOT / "02_reactions"))
    ap.add_argument("--vault-dir", default=str(ROOT / "03_obsidian_vault"))
    ap.add_argument("--chrome", default=r"C:\Program Files\Google\Chrome\Application\chrome.exe")
    ap.add_argument("--out", default=str(ROOT / "chemex/reports/editor_ketcher_verified.png"))
    ap.add_argument("--evidence", default=str(ROOT / "chemex/reports/editor_ketcher_verification.json"))
    args = ap.parse_args()
    data_dir = Path(args.data_dir).resolve(); vault_dir = Path(args.vault_dir).resolve()
    conn = store.connect(data_dir)
    try:
        ids = [r[0] for r in conn.execute("SELECT reaction_id FROM reactions ORDER BY reaction_id")]
    finally:
        conn.close()
    if not ids:
        raise SystemExit("no reactions to open")
    server, info = editor.make_server(data_dir, vault_dir, port=0)
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True); thread.start()
    Path(args.out).resolve().parent.mkdir(parents=True, exist_ok=True)
    profile = Path(tempfile.mkdtemp(prefix="chemex-chrome-profile-", dir=str(Path(args.out).resolve().parent)))
    debug_port = free_port()
    cmd = [args.chrome, "--headless=new", "--disable-gpu", "--no-first-run", "--no-default-browser-check",
           "--disable-extensions", "--disable-background-networking", "--remote-allow-origins=*",
           "--window-size=1500,1100", f"--remote-debugging-port={debug_port}", f"--user-data-dir={profile}", "about:blank"]
    chrome = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    cdp = None
    try:
        version = None
        for _ in range(120):
            try:
                version = json.loads(urllib.request.urlopen(f"http://127.0.0.1:{debug_port}/json/version", timeout=2).read())
                break
            except Exception:
                time.sleep(0.25)
        if version is None:
            raise RuntimeError("Chrome remote debugging did not start")
        target_url = info["url"] + f"?rxn={ids[0]}"
        targets = json.loads(urllib.request.urlopen(f"http://127.0.0.1:{debug_port}/json/list", timeout=10).read())
        target = next(t for t in targets if t.get("type") == "page")
        cdp = CDP(target["webSocketDebuggerUrl"])
        cdp.call("Page.enable"); cdp.call("Runtime.enable"); cdp.call("Log.enable")
        # Navigate via CDP, not /json/new?url=...: a URL fragment carrying the
        # session token must survive, whereas an HTTP query would drop it.
        cdp.call("Page.navigate", {"url": target_url})
        values = {}
        deadline = time.time() + 60
        while time.time() < deadline:
            values = cdp.evaluate("JSON.stringify({title:document.getElementById('title') ? document.getElementById('title').textContent : '', meta:document.getElementById('meta') ? document.getElementById('meta').textContent : '', ketcher:document.getElementById('ketcherStatus') ? document.getElementById('ketcherStatus').textContent : '', shellVisible:!document.getElementById('shell').classList.contains('hidden'), frameSrc:document.getElementById('ketcherFrame') ? document.getElementById('ketcherFrame').getAttribute('src') : '', inner:(()=>{try{const f=document.getElementById('ketcherFrame'); return f && f.contentDocument ? f.contentDocument.body.innerText.slice(0,300) : ''}catch(e){return 'cross-origin'}})()})") or "{}"
            values = json.loads(values)
            if "Ketcher 已就绪" in (values.get("ketcher") or "") or "Ketcher 就绪" in (values.get("inner") or ""):
                break
            if "加载失败" in (values.get("ketcher") or "") or "加载失败" in (values.get("inner") or ""):
                raise RuntimeError(f"Ketcher failed: {values}")
            time.sleep(0.5)
        else:
            raise TimeoutError(f"Ketcher not ready: {values}; events={cdp.events[-8:]}")
        time.sleep(1.0)
        shot = cdp.call("Page.captureScreenshot", {"format": "png", "captureBeyondViewport": False})
        Path(args.out).write_bytes(base64.b64decode(shot["data"]))
        shot_path = Path(args.out).resolve()
        try:
            shot_rel = shot_path.relative_to(ROOT).as_posix()
        except ValueError:
            shot_rel = shot_path.name
        evidence = {"verified_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "reaction_id": ids[0],
                    "editor_url": info["url"], "chrome_version": version.get("Browser"), "values": values,
                    "screenshot": shot_rel, "confirm_clicked": False}
        Path(args.evidence).write_text(json.dumps(evidence, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(json.dumps(evidence, ensure_ascii=False))
        return 0
    finally:
        if cdp is not None:
            try: cdp.close()
            except Exception: pass
        try: chrome.terminate(); chrome.wait(timeout=8)
        except Exception:
            try: chrome.kill()
            except Exception: pass
        server.shutdown(); server.server_close(); thread.join(timeout=5)
        shutil.rmtree(profile, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
