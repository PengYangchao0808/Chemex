// Optional collaborator toolbar (activates ONLY when server enables --collab-token).
(() => {
  'use strict';
  let me = null;
  let claims = {};
  let bar = null;

  function activePaperId() {
    const idEl = document.getElementById('currentId');
    const text = (idEl && idEl.textContent) || '';
    const m = /^([A-Za-z0-9_-]+):/.exec(text.trim());
    if (m) return m[1];
    const sp = new URLSearchParams(location.search);
    return sp.get('pf') || sp.get('paper') || '';
  }

  function renderBar() {
    if (!bar || !me || !me.enabled) return;
    const pid = activePaperId();
    const claim = pid ? claims[pid] : null;
    const who = bar.querySelector('[data-cx-who]');
    const status = bar.querySelector('[data-cx-claim-status]');
    const btn = bar.querySelector('[data-cx-claim-btn]');
    if (who) who.textContent = me.reviewer;
    if (!pid) {
      if (status) status.textContent = '打开任意论文后可认领';
      if (btn) { btn.hidden = true; }
      return;
    }
    if (btn) btn.hidden = false;
    if (!claim) {
      if (status) { status.textContent = pid + ' · 未认领'; status.style.color = '#64748b'; }
      if (btn) { btn.textContent = '认领本篇'; btn.dataset.action = 'claim'; btn.disabled = false; }
    } else if (claim.reviewer === me.reviewer) {
      if (status) { status.textContent = pid + ' · 你已认领'; status.style.color = '#147a46'; }
      if (btn) { btn.textContent = '释放认领'; btn.dataset.action = 'release'; btn.disabled = false; }
    } else {
      if (status) { status.textContent = pid + ' · ' + claim.reviewer + ' 正在审'; status.style.color = '#b42318'; }
      if (btn) { btn.textContent = '已锁定'; btn.dataset.action = 'locked'; btn.disabled = true; }
    }
  }

  async function refreshClaims() {
    if (!me || !me.enabled) return;
    try {
      const r = await fetch('/api/collab/claims', { credentials: 'same-origin' });
      if (r.ok) {
        const d = await r.json();
        claims = d.claims || {};
        renderBar();
      }
    } catch { /* ignore transient network error */ }
  }

  function mountBar() {
    if (bar) return;
    bar = document.createElement('div');
    bar.id = 'cxCollabBar';
    bar.style.cssText = 'display:flex;align-items:center;gap:8px;flex-wrap:wrap;padding:6px 14px;background:#eef4ff;border-bottom:1px solid #c9dbf8;font:13px/1.3 -apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC",sans-serif;color:#1e293b;z-index:25;';
    bar.innerHTML =
      '<strong style="color:#1769e0">协作</strong>' +
      '<span data-cx-who style="font-weight:600"></span>' +
      '<span style="color:#94a3b8">|</span>' +
      '<span data-cx-claim-status style="font-weight:500"></span>' +
      '<button type="button" data-cx-claim-btn style="height:28px;padding:0 10px;border:1px solid #b8d2ff;border-radius:8px;background:#fff;color:#1769e0;font:600 12.5px inherit;cursor:pointer" hidden>认领本篇</button>' +
      '<button type="button" data-cx-logout style="margin-left:auto;height:28px;padding:0 10px;border:1px solid #cbd5e1;border-radius:8px;background:#fff;color:#475569;font:550 12.5px inherit;cursor:pointer">退出</button>';
    const app = document.getElementById('cxApp');
    if (app && app.firstChild) app.insertBefore(bar, app.firstChild);
    else document.body.prepend(bar);

    bar.querySelector('[data-cx-claim-btn]').addEventListener('click', async (e) => {
      const pid = activePaperId();
      const action = e.currentTarget.dataset.action;
      if (!pid || action === 'locked') return;
      const endpoint = action === 'release' ? '/api/collab/release' : '/api/collab/claim';
      const r = await fetch(endpoint, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ paper_id: pid }),
      });
      if (!r.ok) {
        const d = await r.json().catch(() => ({}));
        alert(d.error || ('操作失败 HTTP ' + r.status));
      }
      await refreshClaims();
    });
    bar.querySelector('[data-cx-logout]').addEventListener('click', async () => {
      await fetch('/api/collab/logout', { method: 'POST' });
      location.href = '/collab-login';
    });

    const idEl = document.getElementById('currentId');
    if (idEl && window.MutationObserver) {
      new MutationObserver(() => renderBar()).observe(idEl, { childList: true, characterData: true, subtree: true });
    }
    setInterval(refreshClaims, 30000);
  }

  async function init() {
    try {
      const r = await fetch('/api/collab/me', { credentials: 'same-origin' });
      if (!r.ok) return;
      me = await r.json();
      if (!me || !me.enabled) return;
      mountBar();
      await refreshClaims();
    } catch { /* stay invisible in loopback mode */ }
  }

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init);
  else init();
})();
