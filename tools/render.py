from __future__ import annotations
from chemex.paths import state_root
import argparse, base64, hashlib, json, math, mimetypes, os, re, shutil, socket, sqlite3, subprocess, tempfile, threading, time, uuid
from pathlib import Path
from rdkit import Chem
from chemex.tools.util import sha256_file
from chemex.tools.tool_cli import (
    CliError,
    DEFAULT_KETCHER_DIR,
    PROD_DB,
    ROOT,
    _batch_summary,
    _error_result,
    _in_prod_tree,
    _load_batch,
    _ok_result,
)


# 8. render-mol: shared-viewpoint 2D depiction (RDKit CoordGen + optional template match) and Ketcher/Indigo rendering
_KETCHER_HTML = """<!doctype html>
<html><head><meta charset="utf-8">
<link rel="stylesheet" href="/legacy/assets/__BASE_CSS__">
<link rel="stylesheet" href="/legacy/assets/__MAIN_CSS__">
<link rel="stylesheet" href="/legacy/assets/__KETCHER_CSS__">
<style>html,body{margin:0;padding:0;background:#fff;overflow:hidden}#host{position:absolute;inset:0;width:100%;height:100%}</style>
</head><body><div id="host"></div>
<script type="module">
window.__state = 'loading'; window.__err = ''; window.__api = null; window.__core = null;
try {
  const mod = await import('/legacy/assets/__CHUNK__');
  let registry = null;
  for (const v of Object.values(mod)) { try { if (v && typeof v === 'object' && typeof v.getKetcher === 'function') { registry = v; break; } } catch (e) {} }
  let loader = mod.cP || mod;
  let mount = loader.mountKetcher || loader.default;
  if (typeof mount !== 'function') { for (const v of Object.values(mod)) { try { if (v && typeof v === 'object') { const f = v.mountKetcher || v.default; if (typeof f === 'function') { mount = f; break; } } } catch (e) {} } }
  if (typeof mount !== 'function') throw new Error('legacy Ketcher mount export not found');
  await mount(document.getElementById('host'), {
    block: '', staticResourcesUrl: '/legacy/ketcher/',
    onReady: function (api) { window.__api = api; try { window.__core = registry ? registry.getKetcher() : null; } catch (e) { window.__err = 'core: ' + String(e); } window.__state = 'ready'; },
    onError: function (e) { window.__err = String(e && e.stack || e); window.__state = 'error'; }
  });
} catch (e) { window.__err = String(e && e.stack || e); window.__state = 'error'; }
</script></body></html>"""

def _ketcher_html(ketcher_dir):
    assets = Path(ketcher_dir) / "assets"
    chunks = sorted(assets.glob("ketcherCanvas-*.js")) if assets.is_dir() else []
    kcss = sorted(assets.glob("ketcherCanvas-*.css")) if assets.is_dir() else []
    css = sorted(assets.glob("index-*.css"), key=lambda p: p.stat().st_size) if assets.is_dir() else []
    if not chunks or not kcss or not css: raise CliError("KETCHER_RENDER_UNAVAILABLE", f"Ketcher static assets not found under {ketcher_dir}")
    html = _KETCHER_HTML
    for key, val in {"__CHUNK__": chunks[0].name, "__KETCHER_CSS__": kcss[0].name, "__BASE_CSS__": css[0].name, "__MAIN_CSS__": css[-1].name}.items(): html = html.replace(key, val)
    return html.encode("utf-8")

def _find_browser():
    env = os.environ.get("CHEMEX_BROWSER") or os.environ.get("CHEMEX_CHROME") or os.environ.get("CHROME_PATH")
    candidates = [env] if env else []
    candidates += [r"C:\Program Files\Google\Chrome\Application\chrome.exe", r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
                   r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe", r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"]
    local = os.environ.get("LOCALAPPDATA")
    if local:
        mp = Path(local) / "ms-playwright"
        for pat in ("chromium-*/chrome-win64/chrome.exe", "chromium_headless_shell-*/chrome-headless-shell-win64/chrome-headless-shell.exe"):
            candidates += [str(p) for p in sorted(mp.glob(pat))]
    if os.name != "nt":
        mp = Path(os.environ.get("PLAYWRIGHT_BROWSERS_PATH") or Path.home() / ".cache/ms-playwright")
        for pattern in ("chromium-*/chrome-linux*/chrome", "chromium_headless_shell-*/chrome-headless-shell-linux*/chrome-headless-shell"):
            candidates.extend(map(str, sorted(mp.glob(pattern), reverse=True)))
    for c in candidates:
        try:
            if c and Path(c).is_file(): return str(c)
        except OSError: pass
    for name in ("chromium", "chromium-browser", "google-chrome", "google-chrome-stable", "microsoft-edge", "chrome", "chrome.exe", "msedge", "msedge.exe"):
        found = shutil.which(name)
        if found: return found
    return None

def _ketcher_server(ketcher_dir, html):
    import http.server
    root = Path(ketcher_dir).resolve()
    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args): return
        def do_GET(self):
            path = self.path.split("?", 1)[0]
            if path in ("/", "/index.html"):
                body = html; ctype = "text/html; charset=utf-8"
            else:
                rel = path[len("/legacy/"):] if path.startswith("/legacy/") else (path[1:] if path.startswith(("/assets/", "/ketcher/")) else None)
                if rel is None: self.send_error(404); return
                try:
                    target = (root / rel).resolve(); target.relative_to(root)
                    if not target.is_file(): raise FileNotFoundError(path)
                    body = target.read_bytes()
                except Exception: self.send_error(404); return
                ctype = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
                if target.suffix == ".js": ctype = "text/javascript"
                elif target.suffix == ".css": ctype = "text/css"
                elif target.suffix == ".wasm": ctype = "application/wasm"
            self.send_response(200); self.send_header("Content-Type", ctype); self.send_header("Content-Length", str(len(body))); self.send_header("Cache-Control", "no-store"); self.end_headers()
            try: self.wfile.write(body)
            except Exception: pass
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler); srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
    return srv

class _CdpConnection:
    def __init__(self, ws_url):
        from websockets.sync.client import connect
        self._ctx = connect(ws_url, max_size=None, open_timeout=20, close_timeout=5)
        self.ws = self._ctx.__enter__(); self._id = 0; self.events = []
    def close(self):
        ctx = getattr(self, "_ctx", None)
        if ctx is not None:
            try: ctx.__exit__(None, None, None)
            except Exception: pass
            self._ctx = None
    def call(self, method, params=None, timeout=60):
        self._id += 1; want = self._id
        self.ws.send(json.dumps({"id": want, "method": method, "params": params or {}}))
        deadline = time.time() + timeout
        while True:
            left = deadline - time.time()
            if left <= 0: raise TimeoutError(method)
            msg = json.loads(self.ws.recv(timeout=left))
            if msg.get("id") == want:
                if "error" in msg: raise RuntimeError(f"{method}: {msg['error']}")
                return msg.get("result") or {}
            if msg.get("method") in ("Runtime.exceptionThrown", "Runtime.consoleAPICalled", "Log.entryAdded", "Network.loadingFailed") and len(self.events) < 200: self.events.append(msg)
    def evaluate(self, expr, timeout=60):
        res = self.call("Runtime.evaluate", {"expression": expr, "returnByValue": True, "awaitPromise": True}, timeout)
        if res.get("exceptionDetails"):
            det = res["exceptionDetails"]; ex = det.get("exception") or {}
            raise RuntimeError(ex.get("description") or det.get("text") or "Runtime.evaluate failed")
        return (res.get("result") or {}).get("value")

class _KetcherSession:
    def __init__(self, ketcher_dir):
        self.ketcher_dir = Path(ketcher_dir); self.proc = None; self.srv = None; self.cdp = None; self.profile = None
    def start(self):
        html = _ketcher_html(self.ketcher_dir); browser = _find_browser()
        if not browser: raise CliError("KETCHER_RENDER_UNAVAILABLE", "no headless Chrome/Edge browser executable found")
        try:
            self.srv = _ketcher_server(self.ketcher_dir, html); self.port = self.srv.server_address[1]
            sk = socket.socket(); sk.bind(("127.0.0.1", 0)); dport = sk.getsockname()[1]; sk.close()
            self.profile = tempfile.mkdtemp(prefix="chemex-ketcher-")
            cmd = [browser, "--headless=new", "--disable-gpu", "--no-sandbox", "--no-first-run", "--no-default-browser-check",
                   "--disable-extensions", "--disable-background-networking", "--disable-dev-shm-usage", "--remote-allow-origins=*",
                   "--window-size=1400,1000", f"--remote-debugging-port={dport}", f"--user-data-dir={self.profile}", "about:blank"]
            self.proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            import urllib.request
            version = None; deadline = time.time() + 30
            while time.time() < deadline:
                if self.proc.poll() is not None: break
                try: version = json.loads(urllib.request.urlopen(f"http://127.0.0.1:{dport}/json/version", timeout=1).read()); break
                except Exception: time.sleep(0.25)
            if version is None: raise RuntimeError(f"browser remote debugging did not start (exit={self.proc.poll()})")
            targets = json.loads(urllib.request.urlopen(f"http://127.0.0.1:{dport}/json/list", timeout=5).read())
            target = next((t for t in targets if t.get("type") == "page"), None)
            if target is None: raise RuntimeError("no page target in headless browser")
            self.cdp = _CdpConnection(target["webSocketDebuggerUrl"])
            self.cdp.call("Page.enable"); self.cdp.call("Runtime.enable"); self.cdp.call("Log.enable")
            self.cdp.call("Page.navigate", {"url": f"http://127.0.0.1:{self.port}/"})
            state = self.cdp.evaluate("new Promise((resolve)=>{const t0=Date.now();const tick=()=>{if(window.__state==='ready'||window.__state==='error'){resolve(window.__state+'|'+String(window.__err||''));return;}if(Date.now()-t0>60000){resolve('timeout|'+String(window.__err||''));return;}setTimeout(tick,100);};tick();})", 75)
            if not str(state).startswith("ready"):
                hint = " | " + str(self.cdp.events[-1])[:500] if self.cdp.events else ""
                raise RuntimeError(f"Ketcher page load failed: {str(state)[:600]}{hint}")
            probe = self.cdp.evaluate("(async()=>{const t0=Date.now();while(Date.now()-t0<15000){if(window.__core&&typeof window.__core.generateImage==='function')return 'ok';await new Promise(r=>setTimeout(r,100));}return 'missing|'+String(window.__err||'');})()", 30)
            if probe != "ok": raise RuntimeError(f"Ketcher generateImage API unavailable: {probe}")
        except Exception:
            self.close(); raise
    def render(self, molblock):
        expr = ("(async()=>{try{const b=await window.__core.generateImage(" + json.dumps(molblock) + ",{outputFormat:'png',backgroundColor:'255,255,255'});"
                "const u=await new Promise((res,rej)=>{const r=new FileReader();r.onload=()=>res(String(r.result));r.onerror=()=>rej(r.error||'FileReader failed');r.readAsDataURL(b);});"
                "return {ok:true,data:u};}catch(e){return {ok:false,error:String(e&&e.stack||e)}}})()")
        res = self.cdp.evaluate(expr, 90)
        if not isinstance(res, dict) or not res.get("ok"): raise RuntimeError(str(res.get("error") if isinstance(res, dict) else res)[:1000])
        data = str(res.get("data") or "")
        if "," not in data: raise RuntimeError("Ketcher generateImage returned no PNG data")
        return base64.b64decode(data.split(",", 1)[1])
    def close(self):
        if self.cdp is not None:
            try: self.cdp.close()
            except Exception: pass
            self.cdp = None
        if self.proc is not None:
            try: self.proc.terminate(); self.proc.wait(timeout=8)
            except Exception:
                try: self.proc.kill()
                except Exception: pass
            self.proc = None
        if self.srv is not None:
            try: self.srv.shutdown(); self.srv.server_close()
            except Exception: pass
            self.srv = None
        if self.profile:
            shutil.rmtree(self.profile, ignore_errors=True); self.profile = None

def _ketch_error(exc):
    if isinstance(exc, CliError) and exc.code == "KETCHER_RENDER_UNAVAILABLE": return exc
    return CliError("KETCHER_RENDER_UNAVAILABLE", f"{type(exc).__name__}: {exc}"[:1800])

def _render_rotate(raw):
    if raw is None: return 0.0
    if isinstance(raw, bool): raise CliError("BAD_ARGS", "rotate must be a finite number")
    try: value = float(raw)
    except (TypeError, ValueError): raise CliError("BAD_ARGS", "rotate must be a finite number")
    if not math.isfinite(value): raise CliError("BAD_ARGS", "rotate must be a finite number")
    return value

def _resolve_ketcher_dir(raw):
    if raw is None or (isinstance(raw, str) and not raw.strip()): return DEFAULT_KETCHER_DIR.resolve()
    p = Path(str(raw)).expanduser()
    if not p.is_absolute():
        c = Path.cwd() / p; p = c if c.exists() else ROOT / p
    return p.resolve()

def _transform_coords(mol, rotate, flip_x, flip_y):
    conf = mol.GetConformer(); n = mol.GetNumAtoms()
    if not n: return
    cx = sum(conf.GetAtomPosition(i).x for i in range(n)) / n; cy = sum(conf.GetAtomPosition(i).y for i in range(n)) / n
    th = math.radians(rotate or 0.0); co = math.cos(th); si = math.sin(th)
    for i in range(n):
        p = conf.GetAtomPosition(i); x = p.x - cx; y = p.y - cy
        if flip_x: x = -x
        if flip_y: y = -y
        conf.SetAtomPosition(i, (cx + co * x - si * y, cy + si * x + co * y, 0.0))

def _load_align_template(spec):
    from rdkit.Chem import rdDepictor
    if spec is None: return None
    if not isinstance(spec, str) or not spec.strip(): raise CliError("BAD_ARGS", "align-template must be a SMILES or molfile path")
    s = spec.strip(); text = None
    if "M  END" in spec or "V2000" in spec or "V3000" in spec: text = spec
    else:
        p = Path(s)
        if p.is_file(): text = p.read_text(encoding="utf-8", errors="replace")
    mol = None
    if text is not None:
        t = text.lstrip("\ufeff").split("$$$$")[0].rstrip("\r\n\t ")
        try: mol = Chem.MolFromMolBlock(t, sanitize=True, removeHs=False)
        except Exception: mol = None
        if mol is None:
            lines = [x.strip() for x in t.splitlines() if x.strip()]
            if len(lines) == 1: mol = Chem.MolFromSmiles(lines[0])
    else: mol = Chem.MolFromSmiles(s)
    if mol is None: raise CliError("INVALID_ALIGN_TEMPLATE", f"cannot parse --align-template as SMILES or molfile: {s[:120]}")
    if mol.GetNumConformers() == 0: rdDepictor.Compute2DCoords(mol)
    return mol

def _prepare_render_mol(smiles, align_template, rotate, flip_x, flip_y):
    from rdkit.Chem import rdDepictor
    if not isinstance(smiles, str) or not smiles.strip(): raise CliError("INVALID_SMILES", "smiles must be a non-empty string", {"valid": False})
    mol = Chem.MolFromSmiles(smiles.strip())
    if mol is None: raise CliError("INVALID_SMILES", f"RDKit rejected smiles: {smiles}", {"valid": False})
    rdDepictor.SetPreferCoordGen(True)
    canonical = Chem.MolToSmiles(mol, isomericSmiles=True, canonical=True)
    template = _load_align_template(align_template); aligned = False
    if template is not None:
        try:
            if rotate or flip_x or flip_y: _transform_coords(template, rotate, flip_x, flip_y)
            rdDepictor.GenerateDepictionMatching2DStructure(mol, template); aligned = True
        except Exception as exc: raise CliError("TEMPLATE_MISMATCH", f"align template does not match the candidate: {exc}")
    else:
        rdDepictor.Compute2DCoords(mol)
        if rotate or flip_x or flip_y: _transform_coords(mol, rotate, flip_x, flip_y)
    for a in mol.GetAtoms(): a.SetAtomMapNum(0)
    conf = mol.GetConformer(); conf.Set3D(False)
    molblock = Chem.MolToMolBlock(mol, forceV3000=False, kekulize=True)
    return mol, molblock, canonical, aligned

def _rdkit_png(mol):
    from rdkit.Chem.Draw import rdMolDraw2D
    conf = mol.GetConformer(); xs = [conf.GetAtomPosition(i).x for i in range(mol.GetNumAtoms())]; ys = [conf.GetAtomPosition(i).y for i in range(mol.GetNumAtoms())]
    w = int(max(520, min(2000, (max(xs) - min(xs)) * 44 + 120))); h = int(max(380, min(1600, (max(ys) - min(ys)) * 44 + 120)))
    drawer = rdMolDraw2D.MolDraw2DCairo(w, h); opts = drawer.drawOptions(); opts.clearBackground = True; opts.bondLineWidth = 2.0
    rdMolDraw2D.PrepareAndDrawMolecule(drawer, mol); drawer.FinishDrawing()
    return drawer.GetDrawingText()

def _trim_white(im, pad=16):
    from PIL import Image, ImageChops
    im = im.convert("RGB")
    diff = ImageChops.difference(im, Image.new("RGB", im.size, (255, 255, 255))).convert("L")
    box = diff.point(lambda v: 255 if v > 10 else 0).getbbox()
    if box is None: raise CliError("RENDER_EMPTY", "rendered image is blank")
    l, t, r, b = box
    return im.crop((max(0, l - pad), max(0, t - pad), min(im.width, r + pad), min(im.height, b + pad)))

def _upscale_view(im):
    from PIL import Image
    factor = max(1, min(3, math.ceil(360 / max(1, im.height))))
    if factor > 1: im = im.resize((im.width * factor, im.height * factor), Image.LANCZOS)
    return im

def _view_font(size, text=""):
    from PIL import ImageFont
    names = ([r"C:\Windows\Fonts\msyh.ttc", r"C:\Windows\Fonts\arial.ttf", "arial.ttf", "DejaVuSans.ttf"] if any(ord(c) > 127 for c in (text or ""))
             else [r"C:\Windows\Fonts\arial.ttf", r"C:\Windows\Fonts\msyh.ttc", "arial.ttf", "DejaVuSans.ttf"])
    for name in names:
        try: return ImageFont.truetype(name, size)
        except Exception: pass
    try: return ImageFont.load_default(size=size)
    except Exception: return ImageFont.load_default()

def _compose_compare(orig, rend, label, renderer):
    from PIL import Image, ImageDraw
    H = min(640, max(360, orig.height, rend.height))
    def fit(im):
        w = max(1, int(round(im.width * H / im.height)))
        return im.resize((w, H), Image.LANCZOS) if im.size != (w, H) else im
    left = fit(orig); right = fit(rend)
    caption = "Original Crop | Ketcher Render" if renderer == "ketcher" else "Original Crop | RDKit Render"
    header = (str(label).strip() + " | " + caption) if label else caption
    pad = 16; gap = 16; font = _view_font(max(15, min(24, H // 16)), header)
    probe = ImageDraw.Draw(Image.new("RGB", (10, 10))); tb = probe.textbbox((0, 0), header, font=font); tw = tb[2] - tb[0]; th = tb[3] - tb[1]
    top = 12; header_h = th + 24
    W = max(pad * 2 + left.width + gap + right.width, pad * 2 + tw)
    out = Image.new("RGB", (W, header_h + H + pad), (255, 255, 255)); draw = ImageDraw.Draw(out)
    draw.text(((W - tw) // 2, top - tb[1]), header, fill=(25, 25, 25), font=font)
    x0 = pad; y0 = header_h; x1 = x0 + left.width + gap
    out.paste(left, (x0, y0)); out.paste(right, (x1, y0))
    draw.rectangle([x0 - 1, y0 - 1, x0 + left.width, y0 + H], outline=(190, 190, 190), width=1)
    draw.rectangle([x1 - 1, y0 - 1, x1 + right.width, y0 + H], outline=(190, 190, 190), width=1)
    draw.line([(x0 + left.width + gap // 2, y0), (x0 + left.width + gap // 2, y0 + H)], fill=(210, 210, 210), width=1)
    return out

def _render_mol_config(opts):
    smiles = opts.get("smiles"); out_spec = opts.get("out")
    if not isinstance(smiles, str) or not smiles.strip(): raise CliError("INVALID_SMILES", "smiles must be a non-empty string", {"valid": False})
    if not isinstance(out_spec, str) or not out_spec.strip(): raise CliError("BAD_ARGS", "out is required")
    out_path = Path(out_spec).resolve()
    if _in_prod_tree(out_path) and not (out_path.is_relative_to(state_root()) and out_path.suffix.lower() == ".png"): raise CliError("PRODUCTION_DIR_FORBIDDEN", f"refusing to write rendered output into production tree: {PROD_DB.parent}", {"out": str(out_path)})
    renderer = str(opts.get("renderer") or "ketcher").strip().lower()
    if renderer not in ("ketcher", "rdkit"): raise CliError("BAD_RENDERER", f"renderer must be ketcher or rdkit, got: {renderer}")
    rotate = _render_rotate(opts.get("rotate")); flip_x = bool(opts.get("flip_x")); flip_y = bool(opts.get("flip_y"))
    align_template = opts.get("align_template"); compare_crop = opts.get("compare_crop"); label = opts.get("label")
    if label is not None: label = str(label)
    if compare_crop is not None and not isinstance(compare_crop, str): raise CliError("BAD_ARGS", "compare-crop must be a PNG path")
    mol, molblock, canonical, aligned = _prepare_render_mol(smiles, align_template, rotate, flip_x, flip_y)
    return {"out_path": out_path, "renderer": renderer, "rotate": rotate, "flip_x": flip_x, "flip_y": flip_y,
            "align_template": align_template, "compare_crop": compare_crop, "label": label,
            "ketcher_dir": _resolve_ketcher_dir(opts.get("ketcher_dir")), "mol": mol, "molblock": molblock,
            "canonical": canonical, "aligned": aligned}

def _finish_render(cfg, png):
    import io
    from PIL import Image
    try:
        with Image.open(io.BytesIO(png)) as raw: raw.load(); im = raw.convert("RGB")
    except Exception as exc: raise CliError("RENDER_IMAGE_INVALID", f"{type(exc).__name__}: {exc}")
    trimmed = _trim_white(im); cc = cfg.get("compare_crop")
    if cc:
        cp = Path(cc)
        if not cp.is_file(): raise CliError("COMPARE_CROP_NOT_FOUND", f"compare-crop image not found: {cc}")
        try:
            with Image.open(cp) as raw: raw.load(); orig = raw.convert("RGB")
        except Exception as exc: raise CliError("COMPARE_CROP_INVALID", f"{type(exc).__name__}: {exc}")
        final = _compose_compare(orig, trimmed, cfg.get("label"), cfg["renderer"])
    else: final = _upscale_view(trimmed)
    out = cfg["out_path"]; out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_name(out.name + "." + uuid.uuid4().hex[:8] + ".tmp.png")
    try: final.save(tmp, format="PNG"); os.replace(tmp, out)
    finally: tmp.unlink(missing_ok=True)
    return {"out_path": str(out), "renderer": cfg["renderer"], "aligned": bool(cfg["aligned"]), "compared": bool(cc),
            "width": final.width, "height": final.height, "sha256": sha256_file(out), "canonical_smiles": cfg["canonical"], "label": cfg.get("label")}

def _cmd_render_mol(args):
    base = {k: getattr(args, k) for k in ("align_template", "rotate", "flip_x", "flip_y", "label", "renderer", "ketcher_dir", "compare_crop")}
    if args.batch is not None:
        items = _load_batch(args.batch); results = [None] * len(items); session = None; kerr = None
        try:
            for i, item in enumerate(items):
                try:
                    if not isinstance(item, dict): raise CliError("INVALID_BATCH_ITEM", "batch item must be a JSON object")
                    opts = dict(base)
                    for k, v in item.items():
                        if v is not None: opts[k.replace("-", "_")] = v
                    cfg = _render_mol_config(opts)
                    if cfg["renderer"] == "ketcher":
                        if kerr is not None: raise kerr
                        if session is None:
                            candidate = _KetcherSession(cfg["ketcher_dir"])
                            try: candidate.start()
                            except Exception as exc: candidate.close(); kerr = _ketch_error(exc); raise kerr
                            session = candidate
                        try: png = session.render(cfg["molblock"])
                        except Exception as exc: raise _ketch_error(exc)
                    else: png = _rdkit_png(cfg["mol"])
                    results[i] = _ok_result(i, item, _finish_render(cfg, png))
                except Exception as exc: results[i] = _error_result(i, item, exc)
        finally:
            if session is not None: session.close()
        return _batch_summary(results)
    if args.smiles is None: raise CliError("BAD_ARGS", "--smiles is required")
    if not args.out: raise CliError("BAD_ARGS", "--out is required")
    opts = dict(base); opts["smiles"] = args.smiles; opts["out"] = args.out
    cfg = _render_mol_config(opts)
    if cfg["renderer"] == "ketcher":
        session = _KetcherSession(cfg["ketcher_dir"])
        try:
            try: session.start()
            except Exception as exc: raise _ketch_error(exc)
            try: png = session.render(cfg["molblock"])
            except Exception as exc: raise _ketch_error(exc)
        finally: session.close()
    else: png = _rdkit_png(cfg["mol"])
    return _finish_render(cfg, png)
