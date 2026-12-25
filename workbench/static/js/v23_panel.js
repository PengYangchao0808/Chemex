/* ChemEx v2.3 isolated review overlay inside the unified workbench.html Apple HIG shell.
 * Activated ONLY when URL contains ?v23=1 (standalone /?review=1&v23=1 or Obsidian /?embed=panel&v23=1).
 * Persists human verdicts exclusively to /api/v23/save -> v23_human_verdicts.json.
 */
(function () {
  "use strict";
  var sp;
  try { sp = new URLSearchParams(window.location.search); } catch (e) { return; }
  if (sp.get("v23") !== "1") { return; }

  var IS_EMBED = sp.get("embed") === "panel";
  var INIT_MODE = sp.get("mode") === "all373" ? "all373" : "blind60";
  var CODES = [
    { code: 1, label: "全对" },
    { code: 2, label: "骨架/官能团错" },
    { code: 3, label: "立体构型错" },
    { code: 4, label: "跳步/中间体错" },
    { code: 5, label: "条件/产率错" }
  ];

  var state = {
    mode: INIT_MODE,
    paper: "all",
    tier: "all",
    light: "ALL",
    status: "ALL",
    cards: [],
    verdicts: {},
    stats: null,
    facets: null,
    idx: 0,
    blindMask: INIT_MODE === "blind60",
    theme: "light",
    busy: false,
    autoNext: true
  };

  function h(tag, cls, text) {
    var n = document.createElement(tag);
    if (cls) { n.className = cls; }
    if (text !== undefined && text !== null) { n.textContent = String(text); }
    return n;
  }
  function clear(n) { while (n && n.firstChild) { n.removeChild(n.firstChild); } }

  // Mount stylesheet & hide legacy app container cleanly without altering legacy DOM/JS.
  document.documentElement.classList.add("cx-v23-active");
  if (IS_EMBED) { document.documentElement.classList.add("cx-embed-panel"); }
  var link = document.createElement("link");
  link.rel = "stylesheet";
  link.href = "/static/v23_overlay.css";
  document.head.appendChild(link);

  function setTheme(theme) {
    state.theme = theme === "dark" ? "dark" : "light";
    document.documentElement.setAttribute("data-theme", state.theme);
    var root = document.getElementById("cxV23Root");
    if (root) { root.setAttribute("data-theme", state.theme); }
    var btn = document.getElementById("v23ThemeBtn");
    if (btn) { btn.textContent = state.theme === "dark" ? "☀" : "☾"; }
  }

  function buildUI() {
    var legacy = document.getElementById("cxApp");
    if (legacy) { legacy.style.display = "none"; }
    var root = h("div");
    root.id = "cxV23Root";
    root.setAttribute("data-theme", state.theme);

    // Top bar
    var top = h("header", "v23-topbar");
    var bw = h("div", "v23-brand v23-brand-wrap");
    bw.append(h("span", "v23-brand-dot"), h("span", null, "ChemEx · 反应审核工作台 (v2.3 隔离)"));
    top.appendChild(bw);

    var seg = h("div", "v23-seg");
    var bBlind = h("button", state.mode === "blind60" ? "is-active" : "", "60 盲检");
    bBlind.id = "v23ModeBlind"; bBlind.type = "button";
    var bAll = h("button", state.mode === "all373" ? "is-active" : "", "373 全量");
    bAll.id = "v23ModeAll"; bAll.type = "button";
    seg.append(bBlind, bAll);
    top.appendChild(seg);

    var bMask = h("button", "v23-btn", "");
    bMask.id = "v23MaskBtn"; bMask.type = "button";
    bMask.title = "盲检时隐藏灯号/机器结论防锚定；核验时可展开";
    top.appendChild(bMask);

    top.appendChild(h("span", "v23-spacer"));
    var prog = h("span", "v23-progress", "加载中…");
    prog.id = "v23Progress";
    top.appendChild(prog);

    var bPrev = h("button", "v23-btn", "‹"); bPrev.id = "v23Prev"; bPrev.type = "button"; bPrev.title = "上一条 (←)";
    var bNext = h("button", "v23-btn", "›"); bNext.id = "v23Next"; bNext.type = "button"; bNext.title = "下一条 (→)";
    top.append(bPrev, bNext);

    var bPdf = h("button", "v23-btn", "跳 PDF");
    bPdf.id = "v23JumpPdf"; bPdf.type = "button"; bPdf.hidden = !IS_EMBED;
    bPdf.title = "在 Obsidian 阅读栏打开该篇原文 PDF";
    top.appendChild(bPdf);

    var bStats = h("button", "v23-btn v23-btn-accent", "准确率统计");
    bStats.id = "v23StatsBtn"; bStats.type = "button";
    top.appendChild(bStats);

    var bTheme = h("button", "v23-btn v23-theme-btn", "☾");
    bTheme.id = "v23ThemeBtn"; bTheme.type = "button"; bTheme.title = "切换亮暗主题";
    top.appendChild(bTheme);
    root.appendChild(top);

    // Filter bar
    var fbar = h("div", "v23-filters");
    function mkSel(id, firstLabel) {
      var s = h("select", "v23-select"); s.id = id;
      var o = h("option", null, firstLabel); o.value = id.indexOf("Light") >= 0 || id.indexOf("Status") >= 0 ? "ALL" : "all";
      s.appendChild(o);
      return s;
    }
    fbar.append(
      mkSel("v23SelPaper", "全部论文"),
      mkSel("v23SelTier", "全部分层"),
      mkSel("v23SelLight", "全部灯号"),
      mkSel("v23SelStatus", "全部视觉状态"),
      h("span", "v23-iso", "隔离写盘 · v23_human_verdicts.json")
    );
    root.appendChild(fbar);

    // Main split body
    var body = h("main", "v23-body");
    body.id = "v23Body";

    var left = h("section", "v23-pane");
    var lHead = h("div", "v23-pane-head");
    var lTitle = h("strong", null, "原图裁图 ↔ Ketcher 同视角回画");
    var lSub = h("span", "v23-sub", "点击图片放大");
    lSub.style.marginLeft = "auto";
    lHead.append(lTitle, lSub);
    var cWrap = h("div", "v23-compare-wrap"); cWrap.id = "v23CompareWrap";
    left.append(lHead, cWrap);

    var right = h("section", "v23-pane");
    var rHead = h("div", "v23-pane-head");
    var rTitle = h("strong", null, "当前条目"); rTitle.id = "v23CardTitle";
    var rState = h("span", "v23-pill", "待判定"); rState.id = "v23StatePill";
    rState.style.marginLeft = "auto";
    rHead.append(rTitle, rState);
    var rScroll = h("div", "v23-info-scroll"); rScroll.id = "v23InfoScroll";
    right.append(rHead, rScroll);

    body.append(left, right);
    root.appendChild(body);

    // Bottom verdict dock
    var dock = h("footer", "v23-dock");
    var ansRow = h("div", "v23-ans-row"); ansRow.id = "v23AnsRow";
    CODES.forEach(function (item) {
      var btn = h("button", "v23-ans");
      btn.type = "button"; btn.setAttribute("data-code", String(item.code));
      btn.append(h("kbd", null, String(item.code)), h("span", null, item.label));
      btn.addEventListener("click", function () { btn.blur(); saveVerdict(item.code); });
      ansRow.appendChild(btn);
    });
    var noteRow = h("div", "v23-note-row");
    var noteInput = h("input", "v23-note-input");
    noteInput.id = "v23NoteInput"; noteInput.type = "text"; noteInput.maxLength = 2000;
    noteInput.placeholder = "可选备注：写明错位官能团、手性中心、漏掉的中间体或条件…";
    var bSaveNote = h("button", "v23-btn", "保存备注"); bSaveNote.id = "v23SaveNote"; bSaveNote.type = "button";
    var chkLbl = h("label", "v23-sub");
    var chk = h("input"); chk.type = "checkbox"; chk.id = "v23AutoNext"; chk.checked = true;
    chkLbl.append(chk, document.createTextNode(" 判定后自动下一条"));
    var toast = h("span", "v23-toast", ""); toast.id = "v23Toast";
    noteRow.append(noteInput, bSaveNote, chkLbl, toast);
    dock.append(ansRow, noteRow);
    root.appendChild(dock);

    // Stats dialog
    var dlg = h("dialog", "v23-dialog"); dlg.id = "v23StatsDlg";
    var dh = h("div", "v23-dlg-head");
    dh.append(h("strong", null, "2D 与立体化学准确率统计（实时）"));
    var dhBtns = h("div"); dhBtns.style.display = "flex"; dhBtns.style.gap = "8px";
    var bCopy = h("button", "v23-btn", "复制 JSON"); bCopy.type = "button"; bCopy.id = "v23CopyStats";
    var bClose = h("button", "v23-btn", "关闭"); bClose.type = "button";
    bClose.addEventListener("click", function () { dlg.close(); });
    dhBtns.append(bCopy, bClose); dh.appendChild(dhBtns);
    var db = h("div", "v23-dlg-body"); db.id = "v23StatsBody";
    dlg.append(dh, db);
    root.appendChild(dlg);

    // Image lightbox
    var imgDlg = h("dialog", "v23-dialog"); imgDlg.id = "v23ImgDlg"; imgDlg.style.width = "96vw";
    var ih = h("div", "v23-dlg-head");
    ih.append(h("strong", null, "高清放大对比图"));
    var iClose = h("button", "v23-btn", "关闭"); iClose.type = "button";
    iClose.addEventListener("click", function () { imgDlg.close(); });
    ih.appendChild(iClose);
    var ib = h("div", "v23-dlg-body"); ib.style.textAlign = "center";
    var iEl = h("img"); iEl.id = "v23ImgBig"; iEl.style.maxWidth = "100%"; iEl.style.background = "#fff";
    ib.appendChild(iEl); imgDlg.append(ih, ib);
    root.appendChild(imgDlg);

    document.body.appendChild(root);

    // Wire controls
    bBlind.addEventListener("click", function () {
      state.mode = "blind60"; state.blindMask = true; loadData();
    });
    bAll.addEventListener("click", function () {
      state.mode = "all373"; state.blindMask = false; loadData();
    });
    bMask.addEventListener("click", function () {
      state.blindMask = !state.blindMask; renderCard();
    });
    bPrev.addEventListener("click", function () { move(-1); });
    bNext.addEventListener("click", function () { move(1); });
    bPdf.addEventListener("click", function () { postJumpPdf(); });
    bStats.addEventListener("click", function () { openStats(); });
    bTheme.addEventListener("click", function () { setTheme(state.theme === "dark" ? "light" : "dark"); });
    bSaveNote.addEventListener("click", function () {
      var cur = currentCard();
      if (!cur) { return; }
      var v = state.verdicts[cur.record_key];
      if (!v) { setToast("请先按 1–5 判定，备注会一并保存"); return; }
      saveVerdict(Number(v.error_code), true);
    });
    chk.addEventListener("change", function () { state.autoNext = chk.checked; });
    bCopy.addEventListener("click", function () {
      var txt = JSON.stringify(state.stats || {}, null, 2);
      if (navigator.clipboard && navigator.clipboard.writeText) {
        navigator.clipboard.writeText(txt).then(function () { setToast("已复制统计 JSON"); });
      }
    });
    ["v23SelPaper", "v23SelTier", "v23SelLight", "v23SelStatus"].forEach(function (id) {
      document.getElementById(id).addEventListener("change", function () {
        state.paper = document.getElementById("v23SelPaper").value;
        state.tier = document.getElementById("v23SelTier").value;
        state.light = document.getElementById("v23SelLight").value;
        state.status = document.getElementById("v23SelStatus").value;
        loadData();
      });
    });

    document.addEventListener("keydown", function (e) {
      var t = e.target || {};
      var tag = String(t.tagName || "").toLowerCase();
      if (tag === "input" || tag === "textarea" || tag === "select") {
        if (e.key === "Escape") { t.blur(); }
        return;
      }
      if (dlg.open || imgDlg.open) {
        if (e.key === "Escape") { dlg.close(); imgDlg.close(); }
        return;
      }
      if (e.ctrlKey || e.metaKey || e.altKey) { return; }
      if ("12345".indexOf(e.key) >= 0) { e.preventDefault(); saveVerdict(Number(e.key)); }
      else if (e.key === "ArrowLeft" || e.key === "k" || e.key === "K") { e.preventDefault(); move(-1); }
      else if (e.key === "ArrowRight" || e.key === "j" || e.key === "J" || e.key === "s" || e.key === "S" || e.key === " ") { e.preventDefault(); move(1); }
    });

    // Obsidian postMessage bridge (same protocol as legacy embed panel!)
    window.addEventListener("message", function (ev) {
      var msg = ev.data;
      if (!msg || typeof msg !== "object" || typeof msg.type !== "string") { return; }
      if (msg.type === "chemex:set-theme") { setTheme(msg.theme); }
      else if (msg.type === "chemex:load-paper" && msg.paperId) {
        var pid = String(msg.paperId).trim();
        var sel = document.getElementById("v23SelPaper");
        if (sel && Array.from(sel.options).some(function (o) { return o.value === pid; })) {
          state.mode = "all373"; state.blindMask = false;
          state.paper = pid; sel.value = pid;
          loadData();
        }
      }
    });
    if (IS_EMBED && window.parent && window.parent !== window) {
      try { window.parent.postMessage({ type: "chemex:ready", v23: true }, "*"); } catch (e) {}
    }
  }

  function setToast(msg) {
    var el = document.getElementById("v23Toast");
    if (!el) { return; }
    el.textContent = msg || "";
    if (msg) { setTimeout(function () { if (el.textContent === msg) { el.textContent = ""; } }, 2200); }
  }

  function currentCard() { return state.cards[state.idx] || null; }

  function postJumpPdf() {
    var c = currentCard();
    if (!c || !window.parent || window.parent === window) { return; }
    try {
      window.parent.postMessage({
        type: "chemex:jump-pdf",
        paperId: c.paper_id,
        docType: "main",
        page: 1,
        reactionId: c.record_key
      }, "*");
      setToast("已请求阅读栏切换 " + c.paper_id);
    } catch (e) {}
  }

  function fillSelect(id, vals, firstLabel) {
    var s = document.getElementById(id);
    if (!s || s.options.length > 1) { return; }
    s.options[0].textContent = firstLabel;
    (vals || []).forEach(function (v) {
      var o = h("option", null, v); o.value = v; s.appendChild(o);
    });
  }

  function renderCard() {
    var bBlind = document.getElementById("v23ModeBlind");
    var bAll = document.getElementById("v23ModeAll");
    bBlind.classList.toggle("is-active", state.mode === "blind60");
    bAll.classList.toggle("is-active", state.mode === "all373");
    var bMask = document.getElementById("v23MaskBtn");
    bMask.textContent = state.blindMask ? "盲检遮罩：开" : "盲检遮罩：关";

    var answered = state.cards.filter(function (c) { return !!state.verdicts[c.record_key]; }).length;
    document.getElementById("v23Progress").textContent =
      (state.cards.length ? (state.idx + 1) : 0) + " / " + state.cards.length + "（已判 " + answered + "）";

    var cWrap = document.getElementById("v23CompareWrap");
    var rScroll = document.getElementById("v23InfoScroll");
    clear(cWrap); clear(rScroll);

    var c = currentCard();
    if (!c) {
      document.getElementById("v23CardTitle").textContent = "无匹配条目";
      cWrap.appendChild(h("div", "v23-empty", "当前筛选条件下没有记录，请切换队列或放宽筛选。"));
      return;
    }

    document.getElementById("v23CardTitle").textContent = c.paper_id + " · " + (c.label || c.unit_id);
    var v = state.verdicts[c.record_key];
    var spPill = document.getElementById("v23StatePill");
    if (v) {
      spPill.className = "v23-pill ok";
      spPill.textContent = "已判：" + v.label;
    } else {
      spPill.className = "v23-pill";
      spPill.textContent = "待判定";
    }

    // Left: single clean side-by-side compare image (or fallback to crop if compare missing)
    var imgSrc = c.compare_image || c.crop_image;
    if (imgSrc) {
      var img = h("img");
      img.src = imgSrc;
      img.alt = c.paper_id + " " + c.label;
      img.addEventListener("click", function () {
        document.getElementById("v23ImgBig").src = imgSrc;
        document.getElementById("v23ImgDlg").showModal();
      });
      cWrap.appendChild(img);
    } else {
      cWrap.appendChild(h("div", "v23-empty", "未找到对比图"));
    }

    // Right: Machine badges (hidden when blindMask is ON to prevent anchoring!)
    if (!state.blindMask) {
      var bCard = h("div", "v23-card");
      bCard.appendChild(h("div", "v23-card-title", "质谱 / 立体 / 冲突徽章"));
      var brow = h("div", "v23-badges");
      var lt = String(c.light || "").toLowerCase();
      brow.appendChild(h("span", "v23-pill " + (lt === "green" ? "ok" : lt === "red" ? "bad" : "warn"), "灯号 " + (c.light || "—")));
      var vs = String(c.visual_status || "UNRESOLVED");
      brow.appendChild(h("span", "v23-pill " + (vs === "PASS" ? "ok" : vs === "REPAIRED" ? "" : "bad"), "视觉 " + vs + (c.repair_rounds ? " · 修" + c.repair_rounds + "轮" : "")));
      brow.appendChild(h("span", "v23-pill " + (c.stereo_scope === "absolute" ? "warn" : ""), c.stereo_scope === "absolute" ? "绝对构型" : "相对构型"));
      brow.appendChild(h("span", "v23-pill", "分层 " + (c.record_tier || "unknown")));
      if (c.conflicts && c.conflicts.length) { brow.appendChild(h("span", "v23-pill bad", "冲突 ×" + c.conflicts.length)); }
      if (c.multi_product) { brow.appendChild(h("span", "v23-pill warn", "多产物/异构体")); }
      bCard.appendChild(brow);
      if (c.unresolved_reason) { bCard.appendChild(h("div", "v23-sub", "待修原因：" + c.unresolved_reason)); }
      if (c.upgrade_source) { bCard.appendChild(h("div", "v23-sub", "修复来源：" + c.upgrade_source)); }
      if (c.formula_mismatch_attribution) {
        bCard.appendChild(h("div", "v23-sub", "分子式差异归因：" + c.formula_mismatch_attribution.category));
      }
      if (c.unlisted_rule_attribution) {
        bCard.appendChild(h("div", "v23-sub", "未命中规则归因：" + c.unlisted_rule_attribution.category));
      }
      if (c.isomer_split && Array.isArray(c.isomer_split.components)) {
        var txt = c.isomer_split.components.map(function (x) { return (x.role || "") + ":" + (x.label || "?"); }).join(" / ");
        bCard.appendChild(h("div", "v23-sub", "异构体拆分：" + txt + (c.isomer_split.ratio_raw ? " (" + c.isomer_split.ratio_raw + ")" : "")));
      }
      if (c.product_smiles) { bCard.appendChild(h("div", "v23-smiles", c.product_smiles)); }
      if (c.previous_product_smiles) { bCard.appendChild(h("div", "v23-smiles", "原草稿：" + c.previous_product_smiles)); }
      rScroll.appendChild(bCard);
    } else {
      var mCard = h("div", "v23-card");
      mCard.appendChild(h("div", "v23-sub", "盲检遮罩已开启：机器灯号、归因与修复记录已隐藏，点击顶部「盲检遮罩」可展开核对。"));
      rScroll.appendChild(mCard);
    }

    // Reaction details card (single source, no duplication)
    var pCard = h("div", "v23-card");
    pCard.appendChild(h("div", "v23-card-title", "反应路径与条件"));
    var dl = h("dl", "v23-kv");
    var rp = c.reaction_path || {};
    function kv(k, val) { dl.append(h("dt", null, k), h("dd", null, val === null || val === undefined || val === "" ? "—" : String(val))); }
    kv("条目", rp.unit_label || c.label);
    kv("图表", rp.graph_id || c.group);
    kv("条件", (rp.conditions && rp.conditions.conditions_raw) || "—");
    kv("产率", (rp.yield && rp.yield.raw) || "未报告");
    kv("结局", rp.reaction_outcome || "formed");
    pCard.appendChild(dl);
    rScroll.appendChild(pCard);

    // Single HRMS card (no duplicate!)
    var hr = c.hrms || {};
    var hCard = h("div", "v23-card");
    hCard.appendChild(h("div", "v23-card-title", "HRMS 校验"));
    if (hr.status || hr.observed_formula || hr.found_mz) {
      var hdl = h("dl", "v23-kv");
      function hkv(k, val) { hdl.append(h("dt", null, k), h("dd", null, val === null || val === undefined || val === "" ? "—" : String(val))); }
      hkv("状态", (hr.status || "—") + (hr.isotope_peak ? " [" + hr.isotope_peak + "]" : ""));
      hkv("偏差", typeof hr.delta_ppm === "number" ? (hr.delta_ppm >= 0 ? "+" : "") + hr.delta_ppm.toFixed(3) + " ppm" : "—");
      hkv("分子式", hr.observed_formula || "—");
      hkv("理论 / 实测", (hr.calcd_mz || "—") + " / " + (hr.found_mz || "—"));
      hkv("加合物", hr.adduct || "—");
      hCard.appendChild(hdl);
    } else {
      hCard.appendChild(h("div", "v23-sub", "原文未报告 HRMS"));
    }
    rScroll.appendChild(hCard);

    // Highlight selected button + populate note
    var btns = document.querySelectorAll("#v23AnsRow .v23-ans");
    btns.forEach(function (b) {
      b.classList.toggle("is-selected", !!v && Number(b.getAttribute("data-code")) === Number(v.error_code));
    });
    document.getElementById("v23NoteInput").value = v ? (v.note || "") : "";
  }

  function move(delta) {
    if (!state.cards.length || state.busy) { return; }
    state.idx = (state.idx + delta + state.cards.length) % state.cards.length;
    renderCard();
  }

  function saveVerdict(code, stayHere) {
    var c = currentCard();
    if (!c || state.busy) { return; }
    state.busy = true;
    var note = document.getElementById("v23NoteInput").value || "";
    fetch("/api/v23/save", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ record_key: c.record_key, error_code: code, note: note })
    }).then(function (r) {
      return r.json().then(function (d) { if (!r.ok) { throw new Error(d.error || r.status); } return d; });
    }).then(function (data) {
      state.verdicts[c.record_key] = data.verdict;
      if (data.stats) { state.stats = data.stats; }
      state.busy = false;
      setToast("已保存 → v23_human_verdicts.json");
      if (!stayHere && state.autoNext && state.cards.length > 1) {
        state.idx = (state.idx + 1) % state.cards.length;
      }
      renderCard();
    }).catch(function (err) {
      state.busy = false;
      setToast("保存失败：" + err.message);
    });
  }

  function openStats() {
    var dlg = document.getElementById("v23StatsDlg");
    var body = document.getElementById("v23StatsBody");
    fetch("/api/v23/stats", { cache: "no-store" })
      .then(function (r) { return r.json(); })
      .then(function (st) {
        state.stats = st;
        clear(body);
        var b60 = st.blind60 || {};
        var all = st.all373 || {};
        var kpis = h("div", "v23-kpi-row");
        function kpi(k, v) { var d = h("div", "v23-kpi"); d.append(h("div", "k", k), h("div", "v", v)); kpis.appendChild(d); }
        kpi("60 盲检已判", (b60.answered || 0) + " / " + (b60.total || 0));
        kpi("60 盲检 2D 准确率", b60.accuracy_2d_pct == null ? "—" : b60.accuracy_2d_pct.toFixed(1) + "%");
        kpi("60 盲检立体准确率", b60.accuracy_stereo_pct == null ? "—" : b60.accuracy_stereo_pct.toFixed(1) + "%");
        kpi("373 全量已判", (all.answered || 0) + " / " + (all.total || 0));
        body.appendChild(kpis);
        function tbl(title, obj) {
          body.appendChild(h("div", "v23-card-title", title));
          var t = h("table", "v23-table");
          var tr = h("tr");
          ["分组", "已判/总数", "2D 正确", "2D 准确率", "立体正确", "立体准确率", "错误码(1/2/3/4/5)"].forEach(function (x, i) {
            tr.appendChild(h("th", i >= 1 && i <= 5 ? "num" : "", x));
          });
          t.appendChild(tr);
          Object.keys(obj || {}).forEach(function (key) {
            var b = obj[key] || {};
            var row = h("tr");
            row.appendChild(h("td", null, key));
            row.appendChild(h("td", "num", (b.answered || 0) + " / " + (b.total || 0)));
            row.appendChild(h("td", "num", String(b.correct_2d || 0)));
            row.appendChild(h("td", "num", b.accuracy_2d_pct == null ? "—" : b.accuracy_2d_pct.toFixed(1) + "%"));
            row.appendChild(h("td", "num", String(b.correct_stereo || 0)));
            row.appendChild(h("td", "num", b.accuracy_stereo_pct == null ? "—" : b.accuracy_stereo_pct.toFixed(1) + "%"));
            var cc = b.error_code_counts || {};
            row.appendChild(h("td", null, [1, 2, 3, 4, 5].map(function (n) { return n + ":" + (cc[String(n)] || 0); }).join(" ")));
            t.appendChild(row);
          });
          body.appendChild(t);
        }
        tbl("总览", { "60 条盲检": b60, "373 条全量": all });
        tbl("按记录分层 (record_tier)", st.by_tier);
        tbl("按灯号 (light)", st.by_light);
        tbl("按机器视觉状态 (visual_status)", st.by_visual_status);
        dlg.showModal();
      });
  }

  function loadData() {
    var qs = new URLSearchParams({
      mode: state.mode, paper: state.paper, tier: state.tier, light: state.light, status: state.status
    });
    fetch("/api/v23/data?" + qs.toString(), { cache: "no-store" })
      .then(function (r) {
        return r.json().then(function (d) { if (!r.ok) { throw new Error(d.error || r.status); } return d; });
      })
      .then(function (data) {
        state.cards = data.cards || [];
        state.verdicts = data.verdicts || {};
        state.stats = data.stats || null;
        if (data.facets) {
          fillSelect("v23SelPaper", data.facets.papers, "全部论文");
          fillSelect("v23SelTier", data.facets.tiers, "全部分层");
          fillSelect("v23SelLight", data.facets.lights, "全部灯号");
          fillSelect("v23SelStatus", data.facets.statuses, "全部视觉状态");
        }
        state.idx = 0;
        for (var i = 0; i < state.cards.length; i++) {
          if (!state.verdicts[state.cards[i].record_key]) { state.idx = i; break; }
        }
        renderCard();
      })
      .catch(function (err) {
        document.getElementById("v23Progress").textContent = "加载失败：" + err.message;
      });
  }

  buildUI();
  loadData();
})();
