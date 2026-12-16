export class ApiError extends Error {
  constructor(message, options = {}) {
    super(message);
    this.name = 'ApiError';
    this.status = options.status ?? 0;
    this.code = options.code ?? null;
    this.details = options.details ?? {};
    this.payload = options.payload ?? null;
    this.timedOut = Boolean(options.timedOut);
    this.aborted = Boolean(options.aborted);
    this.network = Boolean(options.network);
  }
}

export async function api(path, options = {}) {
  const {
    method = 'GET', body, timeoutMs = 15000, signal: externalSignal = null,
    headers = {}, credentials = 'same-origin',
  } = options;
  const controller = new AbortController();
  let timedOut = false;
  const timer = setTimeout(() => { timedOut = true; controller.abort(); }, timeoutMs);
  const onExternalAbort = () => controller.abort();
  if (externalSignal) {
    if (externalSignal.aborted) controller.abort();
    else externalSignal.addEventListener('abort', onExternalAbort, { once: true });
  }
  let res;
  try {
    const init = { method, credentials, headers: { Accept: 'application/json', ...headers }, signal: controller.signal };
    if (body !== undefined) {
      init.headers['Content-Type'] = 'application/json';
      init.body = JSON.stringify(body);
    }
    res = await fetch(path, init);
  } catch (err) {
    clearTimeout(timer);
    if (externalSignal) externalSignal.removeEventListener('abort', onExternalAbort);
    if (timedOut) {
      throw new ApiError('请求超时，服务暂未响应', { timedOut: true, network: true });
    }
    if (externalSignal && externalSignal.aborted) {
      throw new ApiError('请求已取消', { aborted: true, network: false });
    }
    throw new ApiError('无法连接本机 ChemEx 服务', { network: true, code: 'network_error' });
  }
  clearTimeout(timer);
  if (externalSignal) externalSignal.removeEventListener('abort', onExternalAbort);
  const text = await res.text();
  let payload = null;
  try { payload = text ? JSON.parse(text) : null; } catch { payload = { error: text || `HTTP ${res.status}` }; }
  if (!res.ok) {
    throw new ApiError((payload && (payload.error || payload.message)) || `HTTP ${res.status}`, {
      status: res.status, code: payload && payload.code,
      details: payload && payload.details, payload,
    });
  }
  return payload;
}

export async function probeHealth(timeoutMs = 2500) {
  const health = await api('/health', { timeoutMs });
  if (!health || health.ok !== true || health.service !== 'chemex-editor') {
    throw new ApiError('健康检查返回了未知响应', { code: 'bad_health' });
  }
  return health;
}
