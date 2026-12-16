// Thin message-bridge adapter around the reusable local Ketcher iframe.
// It never reloads Ketcher for a record/theme/resize change and never calls fit.
export class KetcherAdapter {
  constructor(iframe, handlers = {}) {
    this.iframe = iframe;
    this.handlers = handlers;
    this.ready = false;
    this.initialized = false;
    this.pending = new Map();
    this.sequence = 0;
    this.generation = 0;
    this.loaded = null; // { generation, smiles }
    this._acceptChanges = false;
    this._setQueue = Promise.resolve();
    this._readyResolve = null;
    this._readyReject = null;
    this._readyPromise = new Promise((resolve, reject) => {
      this._readyResolve = resolve; this._readyReject = reject;
    });
    this._onMessage = (event) => this._handleMessage(event);
  }

  async init() {
    if (this.initialized) return this._readyPromise;
    this.initialized = true;
    window.addEventListener('message', this._onMessage);
    this.iframe.hidden = false;
    this.iframe.src = '/ketcher_frame?block=';
    return this._readyPromise;
  }

  _handleMessage(event) {
    if (event.source !== this.iframe.contentWindow) return;
    if (event.origin !== location.origin) return;
    const d = event.data;
    if (!d || typeof d !== 'object') return;
    if (d.type === 'ketcher-ready') {
      this.ready = true;
      this._readyResolve && this._readyResolve(true);
      if (this.handlers.onReady) this.handlers.onReady();
      return;
    }
    if (d.type === 'ketcher-error') {
      this.ready = false;
      const error = new Error(d.message || 'Ketcher 加载失败');
      error.code = 'ketcher_error';
      this._readyReject && this._readyReject(error);
      if (this.handlers.onError) this.handlers.onError(error);
      return;
    }
    if (d.type === 'content-change') {
      if (this.ready && this._acceptChanges && d.source !== 'program') {
        if (this.handlers.onContentChange) this.handlers.onContentChange({ source: d.source || 'ketcher' });
      }
      return;
    }
    if (!d.id) return;
    const waiter = this.pending.get(d.id);
    if (!waiter) return;
    this.pending.delete(d.id);
    clearTimeout(waiter.timer);
    if (d.type === 'error') {
      const error = new Error(d.message || 'Ketcher 请求失败');
      error.code = d.code || 'ketcher_error';
      waiter.reject(error);
    } else {
      waiter.resolve(d);
    }
  }

  _request(type, extra = {}, timeoutMs = 20000) {
    if (!this.ready) {
      const error = new Error('Ketcher 尚未就绪');
      error.code = 'ketcher_not_ready';
      return Promise.reject(error);
    }
    return new Promise((resolve, reject) => {
      const id = `cx-k-${++this.sequence}`;
      const timer = setTimeout(() => {
        if (!this.pending.has(id)) return;
        this.pending.delete(id);
        const error = new Error(type === 'get-smiles' ? '读取画布超时' : '结构编辑器未响应');
        error.code = 'ketcher_timeout';
        reject(error);
      }, timeoutMs);
      this.pending.set(id, { resolve, reject, timer });
      this.iframe.contentWindow.postMessage({ type, id, ...extra }, location.origin);
    });
  }

  _post(type, extra = {}) {
    if (!this.ready || !this.iframe.contentWindow) return;
    try { this.iframe.contentWindow.postMessage({ type, ...extra }, location.origin); } catch { /* iframe is going away */ }
  }

  resize() {
    if (!this.ready) return;
    // Ketcher's own resize notification is a parent->iframe message. The
    // frame implementation calls the installed editor resize API; no fit.
    this._post('resize', {});
  }

  ping() {
    return this._request('ping', {}, 3000);
  }

  getSmiles() {
    return this._request('get-smiles', {}, 20000).then((d) => String(d.smiles || '').trim());
  }

  getMolfile() {
    return this._request('get-molfile', {}, 20000).then((d) => String(d.molfile || ''));
  }

  clear() {
    return this._request('clear', {}, 20000);
  }

  // Generation guards stale replies at the caller. Set operations are queued
  // in the frame's message order so an old record's slow set cannot finish
  // after the new record's set and overwrite it.
  setSmiles(smiles, options = {}) {
    const generation = options.generation ?? this.generation;
    const value = smiles == null ? '' : String(smiles).trim();
    this._acceptChanges = false;
    const run = async () => {
      if (generation !== this.generation) return { stale: true, smiles: value };
      this._acceptChanges = false;
      try {
        await this._request('set-smiles', { smiles: value, reason: options.reason || 'program' }, 30000);
        if (generation === this.generation) {
          this.loaded = { generation, smiles: value };
          this._acceptChanges = true;
        }
        return { stale: generation !== this.generation, smiles: value };
      } catch (err) {
        if (generation === this.generation) this._acceptChanges = false;
        throw err;
      }
    };
    const next = this._setQueue.catch(() => {}).then(run);
    this._setQueue = next;
    return next;
  }

  // Called by the host UI when moving to another record. Incrementing the
  // generation makes queued-but-not-yet-sent programmatic sets stale and keeps
  // the previous record's late content-change notifications out of the new one.
  newRecord() {
    this.generation += 1;
    this._acceptChanges = false;
    return this.generation;
  }

  cancelPending() {
    for (const [id, waiter] of this.pending) {
      this.pending.delete(id);
      clearTimeout(waiter.timer);
      const error = new Error('结构请求已作废');
      error.code = 'ketcher_stale';
      waiter.reject(error);
    }
    this._acceptChanges = false;
  }
}
