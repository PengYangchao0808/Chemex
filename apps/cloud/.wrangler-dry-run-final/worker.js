var __defProp = Object.defineProperty;
var __name = (target, value) => __defProp(target, "name", { value, configurable: true });
var __export = (target, all) => {
  for (var name in all)
    __defProp(target, name, { get: all[name], enumerable: true });
};

// node_modules/.pnpm/unenv@2.0.0-rc.24/node_modules/unenv/dist/runtime/_internal/utils.mjs
// @__NO_SIDE_EFFECTS__
function createNotImplementedError(name) {
  return new Error(`[unenv] ${name} is not implemented yet!`);
}
__name(createNotImplementedError, "createNotImplementedError");
// @__NO_SIDE_EFFECTS__
function notImplemented(name) {
  const fn = /* @__PURE__ */ __name(() => {
    throw /* @__PURE__ */ createNotImplementedError(name);
  }, "fn");
  return Object.assign(fn, { __unenv__: true });
}
__name(notImplemented, "notImplemented");
// @__NO_SIDE_EFFECTS__
function notImplementedClass(name) {
  return class {
    __unenv__ = true;
    constructor() {
      throw new Error(`[unenv] ${name} is not implemented yet!`);
    }
  };
}
__name(notImplementedClass, "notImplementedClass");

// node_modules/.pnpm/unenv@2.0.0-rc.24/node_modules/unenv/dist/runtime/node/internal/perf_hooks/performance.mjs
var _timeOrigin = globalThis.performance?.timeOrigin ?? Date.now();
var _performanceNow = globalThis.performance?.now ? globalThis.performance.now.bind(globalThis.performance) : () => Date.now() - _timeOrigin;
var nodeTiming = {
  name: "node",
  entryType: "node",
  startTime: 0,
  duration: 0,
  nodeStart: 0,
  v8Start: 0,
  bootstrapComplete: 0,
  environment: 0,
  loopStart: 0,
  loopExit: 0,
  idleTime: 0,
  uvMetricsInfo: {
    loopCount: 0,
    events: 0,
    eventsWaiting: 0
  },
  detail: void 0,
  toJSON() {
    return this;
  }
};
var PerformanceEntry = class {
  static {
    __name(this, "PerformanceEntry");
  }
  __unenv__ = true;
  detail;
  entryType = "event";
  name;
  startTime;
  constructor(name, options) {
    this.name = name;
    this.startTime = options?.startTime || _performanceNow();
    this.detail = options?.detail;
  }
  get duration() {
    return _performanceNow() - this.startTime;
  }
  toJSON() {
    return {
      name: this.name,
      entryType: this.entryType,
      startTime: this.startTime,
      duration: this.duration,
      detail: this.detail
    };
  }
};
var PerformanceMark = class PerformanceMark2 extends PerformanceEntry {
  static {
    __name(this, "PerformanceMark");
  }
  entryType = "mark";
  constructor() {
    super(...arguments);
  }
  get duration() {
    return 0;
  }
};
var PerformanceMeasure = class extends PerformanceEntry {
  static {
    __name(this, "PerformanceMeasure");
  }
  entryType = "measure";
};
var PerformanceResourceTiming = class extends PerformanceEntry {
  static {
    __name(this, "PerformanceResourceTiming");
  }
  entryType = "resource";
  serverTiming = [];
  connectEnd = 0;
  connectStart = 0;
  decodedBodySize = 0;
  domainLookupEnd = 0;
  domainLookupStart = 0;
  encodedBodySize = 0;
  fetchStart = 0;
  initiatorType = "";
  name = "";
  nextHopProtocol = "";
  redirectEnd = 0;
  redirectStart = 0;
  requestStart = 0;
  responseEnd = 0;
  responseStart = 0;
  secureConnectionStart = 0;
  startTime = 0;
  transferSize = 0;
  workerStart = 0;
  responseStatus = 0;
};
var PerformanceObserverEntryList = class {
  static {
    __name(this, "PerformanceObserverEntryList");
  }
  __unenv__ = true;
  getEntries() {
    return [];
  }
  getEntriesByName(_name, _type) {
    return [];
  }
  getEntriesByType(type) {
    return [];
  }
};
var Performance = class {
  static {
    __name(this, "Performance");
  }
  __unenv__ = true;
  timeOrigin = _timeOrigin;
  eventCounts = /* @__PURE__ */ new Map();
  _entries = [];
  _resourceTimingBufferSize = 0;
  navigation = void 0;
  timing = void 0;
  timerify(_fn, _options) {
    throw createNotImplementedError("Performance.timerify");
  }
  get nodeTiming() {
    return nodeTiming;
  }
  eventLoopUtilization() {
    return {};
  }
  markResourceTiming() {
    return new PerformanceResourceTiming("");
  }
  onresourcetimingbufferfull = null;
  now() {
    if (this.timeOrigin === _timeOrigin) {
      return _performanceNow();
    }
    return Date.now() - this.timeOrigin;
  }
  clearMarks(markName) {
    this._entries = markName ? this._entries.filter((e) => e.name !== markName) : this._entries.filter((e) => e.entryType !== "mark");
  }
  clearMeasures(measureName) {
    this._entries = measureName ? this._entries.filter((e) => e.name !== measureName) : this._entries.filter((e) => e.entryType !== "measure");
  }
  clearResourceTimings() {
    this._entries = this._entries.filter((e) => e.entryType !== "resource" || e.entryType !== "navigation");
  }
  getEntries() {
    return this._entries;
  }
  getEntriesByName(name, type) {
    return this._entries.filter((e) => e.name === name && (!type || e.entryType === type));
  }
  getEntriesByType(type) {
    return this._entries.filter((e) => e.entryType === type);
  }
  mark(name, options) {
    const entry = new PerformanceMark(name, options);
    this._entries.push(entry);
    return entry;
  }
  measure(measureName, startOrMeasureOptions, endMark) {
    let start;
    let end;
    if (typeof startOrMeasureOptions === "string") {
      start = this.getEntriesByName(startOrMeasureOptions, "mark")[0]?.startTime;
      end = this.getEntriesByName(endMark, "mark")[0]?.startTime;
    } else {
      start = Number.parseFloat(startOrMeasureOptions?.start) || this.now();
      end = Number.parseFloat(startOrMeasureOptions?.end) || this.now();
    }
    const entry = new PerformanceMeasure(measureName, {
      startTime: start,
      detail: {
        start,
        end
      }
    });
    this._entries.push(entry);
    return entry;
  }
  setResourceTimingBufferSize(maxSize) {
    this._resourceTimingBufferSize = maxSize;
  }
  addEventListener(type, listener, options) {
    throw createNotImplementedError("Performance.addEventListener");
  }
  removeEventListener(type, listener, options) {
    throw createNotImplementedError("Performance.removeEventListener");
  }
  dispatchEvent(event) {
    throw createNotImplementedError("Performance.dispatchEvent");
  }
  toJSON() {
    return this;
  }
};
var PerformanceObserver = class {
  static {
    __name(this, "PerformanceObserver");
  }
  __unenv__ = true;
  static supportedEntryTypes = [];
  _callback = null;
  constructor(callback) {
    this._callback = callback;
  }
  takeRecords() {
    return [];
  }
  disconnect() {
    throw createNotImplementedError("PerformanceObserver.disconnect");
  }
  observe(options) {
    throw createNotImplementedError("PerformanceObserver.observe");
  }
  bind(fn) {
    return fn;
  }
  runInAsyncScope(fn, thisArg, ...args) {
    return fn.call(thisArg, ...args);
  }
  asyncId() {
    return 0;
  }
  triggerAsyncId() {
    return 0;
  }
  emitDestroy() {
    return this;
  }
};
var performance = globalThis.performance && "addEventListener" in globalThis.performance ? globalThis.performance : new Performance();

// node_modules/.pnpm/@cloudflare+unenv-preset@2._70358a7d75c677e999cc2aa85615c6ac/node_modules/@cloudflare/unenv-preset/dist/runtime/polyfill/performance.mjs
if (!("__unenv__" in performance)) {
  const proto = Performance.prototype;
  for (const key of Object.getOwnPropertyNames(proto)) {
    if (key !== "constructor" && !(key in performance)) {
      const desc = Object.getOwnPropertyDescriptor(proto, key);
      if (desc) {
        Object.defineProperty(performance, key, desc);
      }
    }
  }
}
globalThis.performance = performance;
globalThis.Performance = Performance;
globalThis.PerformanceEntry = PerformanceEntry;
globalThis.PerformanceMark = PerformanceMark;
globalThis.PerformanceMeasure = PerformanceMeasure;
globalThis.PerformanceObserver = PerformanceObserver;
globalThis.PerformanceObserverEntryList = PerformanceObserverEntryList;
globalThis.PerformanceResourceTiming = PerformanceResourceTiming;

// node_modules/.pnpm/unenv@2.0.0-rc.24/node_modules/unenv/dist/runtime/node/console.mjs
import { Writable } from "node:stream";

// node_modules/.pnpm/unenv@2.0.0-rc.24/node_modules/unenv/dist/runtime/mock/noop.mjs
var noop_default = Object.assign(() => {
}, { __unenv__: true });

// node_modules/.pnpm/unenv@2.0.0-rc.24/node_modules/unenv/dist/runtime/node/console.mjs
var _console = globalThis.console;
var _ignoreErrors = true;
var _stderr = new Writable();
var _stdout = new Writable();
var log = _console?.log ?? noop_default;
var info = _console?.info ?? log;
var trace = _console?.trace ?? info;
var debug = _console?.debug ?? log;
var table = _console?.table ?? log;
var error = _console?.error ?? log;
var warn = _console?.warn ?? error;
var createTask = _console?.createTask ?? /* @__PURE__ */ notImplemented("console.createTask");
var clear = _console?.clear ?? noop_default;
var count = _console?.count ?? noop_default;
var countReset = _console?.countReset ?? noop_default;
var dir = _console?.dir ?? noop_default;
var dirxml = _console?.dirxml ?? noop_default;
var group = _console?.group ?? noop_default;
var groupEnd = _console?.groupEnd ?? noop_default;
var groupCollapsed = _console?.groupCollapsed ?? noop_default;
var profile = _console?.profile ?? noop_default;
var profileEnd = _console?.profileEnd ?? noop_default;
var time = _console?.time ?? noop_default;
var timeEnd = _console?.timeEnd ?? noop_default;
var timeLog = _console?.timeLog ?? noop_default;
var timeStamp = _console?.timeStamp ?? noop_default;
var Console = _console?.Console ?? /* @__PURE__ */ notImplementedClass("console.Console");
var _times = /* @__PURE__ */ new Map();
var _stdoutErrorHandler = noop_default;
var _stderrErrorHandler = noop_default;

// node_modules/.pnpm/@cloudflare+unenv-preset@2._70358a7d75c677e999cc2aa85615c6ac/node_modules/@cloudflare/unenv-preset/dist/runtime/node/console.mjs
var workerdConsole = globalThis["console"];
var {
  assert,
  clear: clear2,
  // @ts-expect-error undocumented public API
  context,
  count: count2,
  countReset: countReset2,
  // @ts-expect-error undocumented public API
  createTask: createTask2,
  debug: debug2,
  dir: dir2,
  dirxml: dirxml2,
  error: error2,
  group: group2,
  groupCollapsed: groupCollapsed2,
  groupEnd: groupEnd2,
  info: info2,
  log: log2,
  profile: profile2,
  profileEnd: profileEnd2,
  table: table2,
  time: time2,
  timeEnd: timeEnd2,
  timeLog: timeLog2,
  timeStamp: timeStamp2,
  trace: trace2,
  warn: warn2
} = workerdConsole;
Object.assign(workerdConsole, {
  Console,
  _ignoreErrors,
  _stderr,
  _stderrErrorHandler,
  _stdout,
  _stdoutErrorHandler,
  _times
});
var console_default = workerdConsole;

// node_modules/.pnpm/wrangler@4.169.1_@cloudflar_48315135a68a231584fdb5f63b66e29d/node_modules/wrangler/_virtual_unenv_global_polyfill-@cloudflare-unenv-preset-node-console
globalThis.console = console_default;

// node_modules/.pnpm/unenv@2.0.0-rc.24/node_modules/unenv/dist/runtime/node/internal/process/hrtime.mjs
var hrtime = /* @__PURE__ */ Object.assign(/* @__PURE__ */ __name(function hrtime2(startTime) {
  const now = Date.now();
  const seconds = Math.trunc(now / 1e3);
  const nanos = now % 1e3 * 1e6;
  if (startTime) {
    let diffSeconds = seconds - startTime[0];
    let diffNanos = nanos - startTime[0];
    if (diffNanos < 0) {
      diffSeconds = diffSeconds - 1;
      diffNanos = 1e9 + diffNanos;
    }
    return [diffSeconds, diffNanos];
  }
  return [seconds, nanos];
}, "hrtime"), { bigint: /* @__PURE__ */ __name(function bigint() {
  return BigInt(Date.now() * 1e6);
}, "bigint") });

// node_modules/.pnpm/unenv@2.0.0-rc.24/node_modules/unenv/dist/runtime/node/internal/process/process.mjs
import { EventEmitter } from "node:events";

// node_modules/.pnpm/unenv@2.0.0-rc.24/node_modules/unenv/dist/runtime/node/internal/tty/read-stream.mjs
var ReadStream = class {
  static {
    __name(this, "ReadStream");
  }
  fd;
  isRaw = false;
  isTTY = false;
  constructor(fd) {
    this.fd = fd;
  }
  setRawMode(mode) {
    this.isRaw = mode;
    return this;
  }
};

// node_modules/.pnpm/unenv@2.0.0-rc.24/node_modules/unenv/dist/runtime/node/internal/tty/write-stream.mjs
var WriteStream = class {
  static {
    __name(this, "WriteStream");
  }
  fd;
  columns = 80;
  rows = 24;
  isTTY = false;
  constructor(fd) {
    this.fd = fd;
  }
  clearLine(dir3, callback) {
    callback && callback();
    return false;
  }
  clearScreenDown(callback) {
    callback && callback();
    return false;
  }
  cursorTo(x, y, callback) {
    callback && typeof callback === "function" && callback();
    return false;
  }
  moveCursor(dx, dy, callback) {
    callback && callback();
    return false;
  }
  getColorDepth(env2) {
    return 1;
  }
  hasColors(count3, env2) {
    return false;
  }
  getWindowSize() {
    return [this.columns, this.rows];
  }
  write(str, encoding, cb) {
    if (str instanceof Uint8Array) {
      str = new TextDecoder().decode(str);
    }
    try {
      console.log(str);
    } catch {
    }
    cb && typeof cb === "function" && cb();
    return false;
  }
};

// node_modules/.pnpm/unenv@2.0.0-rc.24/node_modules/unenv/dist/runtime/node/internal/process/node-version.mjs
var NODE_VERSION = "22.14.0";

// node_modules/.pnpm/unenv@2.0.0-rc.24/node_modules/unenv/dist/runtime/node/internal/process/process.mjs
var Process = class _Process extends EventEmitter {
  static {
    __name(this, "Process");
  }
  env;
  hrtime;
  nextTick;
  constructor(impl) {
    super();
    this.env = impl.env;
    this.hrtime = impl.hrtime;
    this.nextTick = impl.nextTick;
    for (const prop of [...Object.getOwnPropertyNames(_Process.prototype), ...Object.getOwnPropertyNames(EventEmitter.prototype)]) {
      const value = this[prop];
      if (typeof value === "function") {
        this[prop] = value.bind(this);
      }
    }
  }
  // --- event emitter ---
  emitWarning(warning, type, code) {
    console.warn(`${code ? `[${code}] ` : ""}${type ? `${type}: ` : ""}${warning}`);
  }
  emit(...args) {
    return super.emit(...args);
  }
  listeners(eventName) {
    return super.listeners(eventName);
  }
  // --- stdio (lazy initializers) ---
  #stdin;
  #stdout;
  #stderr;
  get stdin() {
    return this.#stdin ??= new ReadStream(0);
  }
  get stdout() {
    return this.#stdout ??= new WriteStream(1);
  }
  get stderr() {
    return this.#stderr ??= new WriteStream(2);
  }
  // --- cwd ---
  #cwd = "/";
  chdir(cwd2) {
    this.#cwd = cwd2;
  }
  cwd() {
    return this.#cwd;
  }
  // --- dummy props and getters ---
  arch = "";
  platform = "";
  argv = [];
  argv0 = "";
  execArgv = [];
  execPath = "";
  title = "";
  pid = 200;
  ppid = 100;
  get version() {
    return `v${NODE_VERSION}`;
  }
  get versions() {
    return { node: NODE_VERSION };
  }
  get allowedNodeEnvironmentFlags() {
    return /* @__PURE__ */ new Set();
  }
  get sourceMapsEnabled() {
    return false;
  }
  get debugPort() {
    return 0;
  }
  get throwDeprecation() {
    return false;
  }
  get traceDeprecation() {
    return false;
  }
  get features() {
    return {};
  }
  get release() {
    return {};
  }
  get connected() {
    return false;
  }
  get config() {
    return {};
  }
  get moduleLoadList() {
    return [];
  }
  constrainedMemory() {
    return 0;
  }
  availableMemory() {
    return 0;
  }
  uptime() {
    return 0;
  }
  resourceUsage() {
    return {};
  }
  // --- noop methods ---
  ref() {
  }
  unref() {
  }
  // --- unimplemented methods ---
  umask() {
    throw createNotImplementedError("process.umask");
  }
  getBuiltinModule() {
    return void 0;
  }
  getActiveResourcesInfo() {
    throw createNotImplementedError("process.getActiveResourcesInfo");
  }
  exit() {
    throw createNotImplementedError("process.exit");
  }
  reallyExit() {
    throw createNotImplementedError("process.reallyExit");
  }
  kill() {
    throw createNotImplementedError("process.kill");
  }
  abort() {
    throw createNotImplementedError("process.abort");
  }
  dlopen() {
    throw createNotImplementedError("process.dlopen");
  }
  setSourceMapsEnabled() {
    throw createNotImplementedError("process.setSourceMapsEnabled");
  }
  loadEnvFile() {
    throw createNotImplementedError("process.loadEnvFile");
  }
  disconnect() {
    throw createNotImplementedError("process.disconnect");
  }
  cpuUsage() {
    throw createNotImplementedError("process.cpuUsage");
  }
  setUncaughtExceptionCaptureCallback() {
    throw createNotImplementedError("process.setUncaughtExceptionCaptureCallback");
  }
  hasUncaughtExceptionCaptureCallback() {
    throw createNotImplementedError("process.hasUncaughtExceptionCaptureCallback");
  }
  initgroups() {
    throw createNotImplementedError("process.initgroups");
  }
  openStdin() {
    throw createNotImplementedError("process.openStdin");
  }
  assert() {
    throw createNotImplementedError("process.assert");
  }
  binding() {
    throw createNotImplementedError("process.binding");
  }
  // --- attached interfaces ---
  permission = { has: /* @__PURE__ */ notImplemented("process.permission.has") };
  report = {
    directory: "",
    filename: "",
    signal: "SIGUSR2",
    compact: false,
    reportOnFatalError: false,
    reportOnSignal: false,
    reportOnUncaughtException: false,
    getReport: /* @__PURE__ */ notImplemented("process.report.getReport"),
    writeReport: /* @__PURE__ */ notImplemented("process.report.writeReport")
  };
  finalization = {
    register: /* @__PURE__ */ notImplemented("process.finalization.register"),
    unregister: /* @__PURE__ */ notImplemented("process.finalization.unregister"),
    registerBeforeExit: /* @__PURE__ */ notImplemented("process.finalization.registerBeforeExit")
  };
  memoryUsage = Object.assign(() => ({
    arrayBuffers: 0,
    rss: 0,
    external: 0,
    heapTotal: 0,
    heapUsed: 0
  }), { rss: /* @__PURE__ */ __name(() => 0, "rss") });
  // --- undefined props ---
  mainModule = void 0;
  domain = void 0;
  // optional
  send = void 0;
  exitCode = void 0;
  channel = void 0;
  getegid = void 0;
  geteuid = void 0;
  getgid = void 0;
  getgroups = void 0;
  getuid = void 0;
  setegid = void 0;
  seteuid = void 0;
  setgid = void 0;
  setgroups = void 0;
  setuid = void 0;
  // internals
  _events = void 0;
  _eventsCount = void 0;
  _exiting = void 0;
  _maxListeners = void 0;
  _debugEnd = void 0;
  _debugProcess = void 0;
  _fatalException = void 0;
  _getActiveHandles = void 0;
  _getActiveRequests = void 0;
  _kill = void 0;
  _preload_modules = void 0;
  _rawDebug = void 0;
  _startProfilerIdleNotifier = void 0;
  _stopProfilerIdleNotifier = void 0;
  _tickCallback = void 0;
  _disconnect = void 0;
  _handleQueue = void 0;
  _pendingMessage = void 0;
  _channel = void 0;
  _send = void 0;
  _linkedBinding = void 0;
};

// node_modules/.pnpm/@cloudflare+unenv-preset@2._70358a7d75c677e999cc2aa85615c6ac/node_modules/@cloudflare/unenv-preset/dist/runtime/node/process.mjs
var globalProcess = globalThis["process"];
var getBuiltinModule = globalProcess.getBuiltinModule;
var workerdProcess = getBuiltinModule("node:process");
var unenvProcess = new Process({
  env: globalProcess.env,
  hrtime,
  // `nextTick` is available from workerd process v1
  nextTick: workerdProcess.nextTick
});
var { exit, features, platform } = workerdProcess;
var {
  _channel,
  _debugEnd,
  _debugProcess,
  _disconnect,
  _events,
  _eventsCount,
  _exiting,
  _fatalException,
  _getActiveHandles,
  _getActiveRequests,
  _handleQueue,
  _kill,
  _linkedBinding,
  _maxListeners,
  _pendingMessage,
  _preload_modules,
  _rawDebug,
  _send,
  _startProfilerIdleNotifier,
  _stopProfilerIdleNotifier,
  _tickCallback,
  abort,
  addListener,
  allowedNodeEnvironmentFlags,
  arch,
  argv,
  argv0,
  assert: assert2,
  availableMemory,
  binding,
  channel,
  chdir,
  config,
  connected,
  constrainedMemory,
  cpuUsage,
  cwd,
  debugPort,
  disconnect,
  dlopen,
  domain,
  emit,
  emitWarning,
  env,
  eventNames,
  execArgv,
  execPath,
  exitCode,
  finalization,
  getActiveResourcesInfo,
  getegid,
  geteuid,
  getgid,
  getgroups,
  getMaxListeners,
  getuid,
  hasUncaughtExceptionCaptureCallback,
  hrtime: hrtime3,
  initgroups,
  kill,
  listenerCount,
  listeners,
  loadEnvFile,
  mainModule,
  memoryUsage,
  moduleLoadList,
  nextTick,
  off,
  on,
  once,
  openStdin,
  permission,
  pid,
  ppid,
  prependListener,
  prependOnceListener,
  rawListeners,
  reallyExit,
  ref,
  release,
  removeAllListeners,
  removeListener,
  report,
  resourceUsage,
  send,
  setegid,
  seteuid,
  setgid,
  setgroups,
  setMaxListeners,
  setSourceMapsEnabled,
  setuid,
  setUncaughtExceptionCaptureCallback,
  sourceMapsEnabled,
  stderr,
  stdin,
  stdout,
  throwDeprecation,
  title,
  traceDeprecation,
  umask,
  unref,
  uptime,
  version,
  versions
} = unenvProcess;
var _process = {
  abort,
  addListener,
  allowedNodeEnvironmentFlags,
  hasUncaughtExceptionCaptureCallback,
  setUncaughtExceptionCaptureCallback,
  loadEnvFile,
  sourceMapsEnabled,
  arch,
  argv,
  argv0,
  chdir,
  config,
  connected,
  constrainedMemory,
  availableMemory,
  cpuUsage,
  cwd,
  debugPort,
  dlopen,
  disconnect,
  emit,
  emitWarning,
  env,
  eventNames,
  execArgv,
  execPath,
  exit,
  finalization,
  features,
  getBuiltinModule,
  getActiveResourcesInfo,
  getMaxListeners,
  hrtime: hrtime3,
  kill,
  listeners,
  listenerCount,
  memoryUsage,
  nextTick,
  on,
  off,
  once,
  pid,
  platform,
  ppid,
  prependListener,
  prependOnceListener,
  rawListeners,
  release,
  removeAllListeners,
  removeListener,
  report,
  resourceUsage,
  setMaxListeners,
  setSourceMapsEnabled,
  stderr,
  stdin,
  stdout,
  title,
  throwDeprecation,
  traceDeprecation,
  umask,
  uptime,
  version,
  versions,
  // @ts-expect-error old API
  domain,
  initgroups,
  moduleLoadList,
  reallyExit,
  openStdin,
  assert: assert2,
  binding,
  send,
  exitCode,
  channel,
  getegid,
  geteuid,
  getgid,
  getgroups,
  getuid,
  setegid,
  seteuid,
  setgid,
  setgroups,
  setuid,
  permission,
  mainModule,
  _events,
  _eventsCount,
  _exiting,
  _maxListeners,
  _debugEnd,
  _debugProcess,
  _fatalException,
  _getActiveHandles,
  _getActiveRequests,
  _kill,
  _preload_modules,
  _rawDebug,
  _startProfilerIdleNotifier,
  _stopProfilerIdleNotifier,
  _tickCallback,
  _disconnect,
  _handleQueue,
  _pendingMessage,
  _channel,
  _send,
  _linkedBinding
};
var process_default = _process;

// node_modules/.pnpm/wrangler@4.169.1_@cloudflar_48315135a68a231584fdb5f63b66e29d/node_modules/wrangler/_virtual_unenv_global_polyfill-@cloudflare-unenv-preset-node-process
globalThis.process = process_default;

// src/errors.ts
var ERROR_STATUS = {
  version_conflict: 409,
  claim_held: 423,
  claim_expired: 409,
  claim_required: 409,
  not_found: 404,
  invalid_payload: 400,
  import_conflict: 409,
  patch_conflict: 409,
  unsupported: 501,
  provider_unavailable: 503
};
var ApiError = class extends Error {
  static {
    __name(this, "ApiError");
  }
  code;
  status;
  currentVersion;
  claimExpiresAt;
  conflictEventIds;
  constructor(code, message, options = {}) {
    super(`${code}: ${message}`);
    this.name = "ApiError";
    this.code = code;
    this.status = options.status ?? ERROR_STATUS[code];
    this.currentVersion = options.currentVersion ?? null;
    this.claimExpiresAt = options.claimExpiresAt ?? null;
    this.conflictEventIds = [...options.conflictEventIds ?? []];
  }
  toBody() {
    return {
      code: this.code,
      message: this.message.replace(/^[a-z_]+: /, ""),
      current_version: this.currentVersion,
      claim_expires_at: this.claimExpiresAt,
      conflict_event_ids: this.conflictEventIds
    };
  }
  toEnvelope() {
    return { ok: false, error: this.toBody() };
  }
};
function isApiError(error3) {
  return error3 instanceof ApiError;
}
__name(isApiError, "isApiError");
function toApiError(error3) {
  if (isApiError(error3)) return error3;
  if (typeof error3 === "object" && error3 !== null && "code" in error3) {
    const candidate = error3;
    if (typeof candidate.code === "string" && typeof candidate.message === "string") {
      const path = typeof candidate.path === "string" ? candidate.path : "$";
      return new ApiError("invalid_payload", `${candidate.message} (at ${path})`);
    }
  }
  const message = error3 instanceof Error ? error3.message : String(error3);
  return new ApiError("provider_unavailable", `internal error: ${message}`, { status: 500 });
}
__name(toApiError, "toApiError");

// src/auth.ts
var DEFAULT_PUBLISHER_GROUP = "chemex-publishers";
var DEFAULT_REVIEWER_GROUP = "chemex-reviewers";
var LEEWAY_SECONDS = 30;
var JWKS_TTL_MS = 5 * 60 * 1e3;
var AccessVerifier = class {
  static {
    __name(this, "AccessVerifier");
  }
  options;
  jwksCache = null;
  fetchFn;
  now;
  constructor(options) {
    this.options = options;
    this.fetchFn = options.fetchFn ?? ((input, init) => fetch(input, init));
    this.now = options.now ?? (() => Date.now());
  }
  /** Verify `token` and return its claims, or throw `ApiError` 401. */
  async verify(token) {
    const parts = token.split(".");
    if (parts.length !== 3) throw unauthorized("Access JWT is malformed");
    const [encodedHeader, encodedPayload, encodedSignature] = parts;
    let header;
    let payload;
    try {
      header = JSON.parse(textDecoder.decode(base64UrlToBytes(encodedHeader)));
      payload = JSON.parse(textDecoder.decode(base64UrlToBytes(encodedPayload)));
    } catch {
      throw unauthorized("Access JWT is malformed");
    }
    if (header.alg !== "RS256") throw unauthorized(`unsupported Access JWT alg ${JSON.stringify(header.alg)}`);
    const signingInput = `${encodedHeader}.${encodedPayload}`;
    const signature = base64UrlToBytes(encodedSignature);
    const jwks = await this.jwks();
    const candidate = header.kid === void 0 ? jwks.keys[0] : jwks.keys.find((key) => key.kid === header.kid);
    if (candidate === void 0) throw unauthorized("Access JWT key id is not in the team JWKS");
    const verified = await this.verifySignature(candidate, textEncoder.encode(signingInput), signature);
    if (!verified) throw unauthorized("Access JWT signature is invalid");
    this.checkClaims(payload);
    if (typeof payload.sub !== "string" || payload.sub.length === 0) {
      throw unauthorized("Access JWT has no subject");
    }
    return payload;
  }
  checkClaims(claims) {
    const nowSeconds = Math.floor(this.now() / 1e3);
    if (typeof claims.exp !== "number" || claims.exp + LEEWAY_SECONDS < nowSeconds) {
      throw unauthorized("Access JWT has expired");
    }
    if (typeof claims.nbf === "number" && claims.nbf > nowSeconds + LEEWAY_SECONDS) {
      throw unauthorized("Access JWT is not valid yet");
    }
    const expectedIssuer = `https://${this.options.teamDomain}`;
    if (claims.iss !== expectedIssuer) {
      throw unauthorized(`Access JWT issuer ${JSON.stringify(claims.iss)} is not ${expectedIssuer}`);
    }
    const audiences = Array.isArray(claims.aud) ? claims.aud : [claims.aud];
    if (!audiences.includes(this.options.audience)) {
      throw unauthorized("Access JWT audience does not match this application");
    }
  }
  async verifySignature(key, data, signature) {
    if (key.kty !== "RSA" || key.n === void 0 || key.e === void 0) return false;
    const cryptoKey = await crypto.subtle.importKey(
      "jwk",
      { kty: "RSA", n: key.n, e: key.e, alg: "RS256", ext: true },
      { name: "RSASSA-PKCS1-v1_5", hash: "SHA-256" },
      false,
      ["verify"]
    );
    return crypto.subtle.verify("RSASSA-PKCS1-v1_5", cryptoKey, signature, data);
  }
  async jwks() {
    if (this.jwksCache !== null && this.now() - this.jwksCache.fetchedAt < JWKS_TTL_MS) {
      return this.jwksCache;
    }
    const url = this.options.jwksUrl ?? `https://${this.options.teamDomain}/cdn-cgi/access/certs`;
    let response;
    try {
      response = await this.fetchFn(url);
    } catch (error3) {
      throw new ApiError("provider_unavailable", `Access JWKS is unreachable: ${String(error3)}`, { status: 502 });
    }
    if (!response.ok) {
      throw new ApiError("provider_unavailable", `Access JWKS returned HTTP ${response.status}`, { status: 502 });
    }
    const body = await response.json();
    if (!Array.isArray(body.keys) || body.keys.length === 0) {
      throw new ApiError("provider_unavailable", "Access JWKS response has no keys", { status: 502 });
    }
    this.jwksCache = { keys: body.keys, fetchedAt: this.now() };
    return this.jwksCache;
  }
};
function rolesFromClaims(options, claims) {
  const publisherGroup = options.publisherGroup ?? DEFAULT_PUBLISHER_GROUP;
  const reviewerGroup = options.reviewerGroup ?? DEFAULT_REVIEWER_GROUP;
  const names = /* @__PURE__ */ new Set();
  for (const entry of claims.groups ?? []) {
    if (typeof entry === "string") names.add(entry);
    else if (entry.name !== void 0) names.add(entry.name);
    else if (entry.id !== void 0) names.add(entry.id);
  }
  for (const role of claims.custom?.roles ?? []) names.add(role);
  const roles = [];
  if (names.has(publisherGroup)) roles.push("publisher");
  if (names.has(reviewerGroup) || names.has(publisherGroup)) roles.push("reviewer");
  return roles;
}
__name(rolesFromClaims, "rolesFromClaims");
function identityFromClaims(options, claims) {
  return {
    actor_id: claims.sub,
    display_name: claims.email ?? claims.sub,
    email: claims.email ?? null,
    roles: rolesFromClaims(options, claims)
  };
}
__name(identityFromClaims, "identityFromClaims");
function requireRole(identity, role, acl = null) {
  if (!identity.roles.includes(role)) {
    throw new ApiError("invalid_payload", `role ${role} is required for this operation`, { status: 403 });
  }
  if (acl === null) return;
  const members = role === "publisher" ? acl.publishers : acl.reviewers;
  if (members.length === 0) return;
  if (!members.includes(identity.actor_id) && !members.includes(identity.email ?? "")) {
    throw new ApiError("invalid_payload", `not a ${role} of this publication`, { status: 403 });
  }
}
__name(requireRole, "requireRole");
function accessToken(request) {
  const header = request.headers.get("Cf-Access-Jwt-Assertion");
  if (header !== null && header.trim() !== "") return header.trim();
  const cookie = request.headers.get("Cookie") ?? request.headers.get("cookie");
  if (cookie !== null) {
    for (const part of cookie.split(";")) {
      const [name, ...rest] = part.trim().split("=");
      if (name === "CF_Authorization" || name === "cf_authorization") {
        const value = rest.join("=").trim();
        if (value !== "") return value;
      }
    }
  }
  return null;
}
__name(accessToken, "accessToken");
function unauthorized(message) {
  return new ApiError("invalid_payload", message, { status: 401 });
}
__name(unauthorized, "unauthorized");
var textEncoder = new TextEncoder();
var textDecoder = new TextDecoder();
function base64UrlToBytes(value) {
  const normalized = value.replace(/-/g, "+").replace(/_/g, "/");
  const padded = normalized + "=".repeat((4 - normalized.length % 4) % 4);
  const binary = atob(padded);
  const bytes = new Uint8Array(binary.length);
  for (let index = 0; index < binary.length; index += 1) bytes[index] = binary.charCodeAt(index);
  return bytes;
}
__name(base64UrlToBytes, "base64UrlToBytes");

// src/http.ts
var API_PREFIX = "/api/v2";
var JSON_CONTENT_TYPE = "application/json; charset=utf-8";
var encoder = new TextEncoder();
var decoder = new TextDecoder();
function jsonResponse(value, status = 200, headers = {}) {
  return new Response(JSON.stringify(value), {
    status,
    headers: { "content-type": JSON_CONTENT_TYPE, "cache-control": "no-store", ...headers }
  });
}
__name(jsonResponse, "jsonResponse");
function okEnvelope(value, status = 200) {
  return jsonResponse({ ok: true, value }, status);
}
__name(okEnvelope, "okEnvelope");
function failureResponse(error3) {
  const apiError = toApiError(error3);
  return jsonResponse(apiError.toEnvelope(), apiError.status);
}
__name(failureResponse, "failureResponse");
async function withJsonErrors(handler) {
  try {
    return await handler();
  } catch (error3) {
    return failureResponse(error3);
  }
}
__name(withJsonErrors, "withJsonErrors");
async function readJsonBody(request, what = "request body") {
  const text = await request.text();
  if (!text.trim()) throw new ApiError("invalid_payload", `${what} must be a JSON object`);
  try {
    return JSON.parse(text);
  } catch {
    throw new ApiError("invalid_payload", `${what} is not valid JSON`);
  }
}
__name(readJsonBody, "readJsonBody");
var DEFAULT_LIMIT = 50;
var MAX_LIMIT = 200;
function readPageQuery(url) {
  const rawLimit = url.searchParams.get("limit");
  let limit = DEFAULT_LIMIT;
  if (rawLimit !== null) {
    const parsed = Number(rawLimit);
    if (!Number.isInteger(parsed) || parsed < 1 || parsed > MAX_LIMIT) {
      throw new ApiError("invalid_payload", `limit must be an integer within 1..${MAX_LIMIT}`);
    }
    limit = parsed;
  }
  const cursor = url.searchParams.get("cursor");
  return { cursor: cursor === null || cursor === "" ? null : cursor, limit };
}
__name(readPageQuery, "readPageQuery");
function decodeCursor(cursor) {
  if (cursor === null) return 0;
  let parsed;
  try {
    parsed = JSON.parse(decoder.decode(base64UrlToBytes2(cursor)));
  } catch {
    throw new ApiError("invalid_payload", "cursor is not a valid page cursor");
  }
  const offset = parsed?.o;
  if (typeof offset !== "number" || !Number.isInteger(offset) || offset < 0) {
    throw new ApiError("invalid_payload", "cursor is not a valid page cursor");
  }
  return offset;
}
__name(decodeCursor, "decodeCursor");
function encodeCursor(offset) {
  return bytesToBase64Url(encoder.encode(JSON.stringify({ o: offset })));
}
__name(encodeCursor, "encodeCursor");
function paginate(items, query) {
  const offset = decodeCursor(query.cursor);
  const slice = items.slice(offset, offset + query.limit);
  const next = offset + query.limit;
  return { items: slice, next_cursor: next < items.length ? encodeCursor(next) : null };
}
__name(paginate, "paginate");
function bytesToBase64Url(bytes) {
  let binary = "";
  for (const byte of bytes) binary += String.fromCharCode(byte);
  return btoa(binary).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
}
__name(bytesToBase64Url, "bytesToBase64Url");
function base64UrlToBytes2(cursor) {
  const normalized = cursor.replace(/-/g, "+").replace(/_/g, "/");
  const padded = normalized + "=".repeat((4 - normalized.length % 4) % 4);
  const binary = atob(padded);
  const bytes = new Uint8Array(binary.length);
  for (let index = 0; index < binary.length; index += 1) bytes[index] = binary.charCodeAt(index);
  return bytes;
}
__name(base64UrlToBytes2, "base64UrlToBytes");
function matchPath(pattern, pathname) {
  const patternParts = pattern.split("/");
  const pathParts = pathname.split("/");
  if (patternParts.length !== pathParts.length) return null;
  const params = {};
  for (let index = 0; index < patternParts.length; index += 1) {
    const expected = patternParts[index];
    const actual = pathParts[index];
    if (expected.startsWith(":")) {
      if (actual === "") return null;
      let decoded;
      try {
        decoded = decodeURIComponent(actual);
      } catch {
        return null;
      }
      params[expected.slice(1)] = decoded;
      continue;
    }
    if (expected !== actual) return null;
  }
  return params;
}
__name(matchPath, "matchPath");

// src/chem-proxy.ts
async function proxyChem(env2, operation, request, options = {}) {
  const base = (env2.CHEM_SERVICE_URL ?? "").replace(/\/+$/, "");
  if (base === "") {
    throw new ApiError("provider_unavailable", "CHEM_SERVICE_URL is not configured for this environment", {
      status: 502
    });
  }
  const fetchFn = options.fetchFn ?? ((input, init) => fetch(input, init));
  const headers = new Headers();
  const contentType = request.headers.get("content-type");
  if (contentType !== null) headers.set("content-type", contentType);
  headers.set("accept", "application/json");
  headers.set("x-chemex-service", `cloud/${env2.CHEMEX_ENV ?? "unknown"}`);
  if (env2.CHEM_SERVICE_TOKEN !== void 0 && env2.CHEM_SERVICE_TOKEN !== "") {
    headers.set("authorization", `Bearer ${env2.CHEM_SERVICE_TOKEN}`);
  }
  let body;
  if (request.method !== "GET" && request.method !== "HEAD") body = await request.arrayBuffer();
  let upstream;
  try {
    upstream = await fetchFn(`${base}/api/v2/chem/${operation}`, {
      method: "POST",
      headers,
      body: body ?? null,
      signal: AbortSignal.timeout(options.timeoutMs ?? 3e4)
    });
  } catch (error3) {
    throw new ApiError(
      "provider_unavailable",
      `chemistry service is unreachable for /chem/${operation}: ${error3 instanceof Error ? error3.message : String(error3)}`,
      { status: 502 }
    );
  }
  const text = await upstream.text();
  let parsed;
  try {
    parsed = text.trim() === "" ? null : JSON.parse(text);
  } catch {
    throw new ApiError(
      "provider_unavailable",
      `chemistry service answered /chem/${operation} with a non-JSON body (HTTP ${upstream.status})`,
      { status: 502 }
    );
  }
  const failure = parsed;
  if (upstream.ok && failure?.ok === true) {
    return new Response(text, {
      status: upstream.status,
      headers: { "content-type": JSON_CONTENT_TYPE, "cache-control": "no-store" }
    });
  }
  if (failure?.ok === false && failure.error?.code !== void 0) {
    throw new ApiError(failure.error.code, failure.error.message ?? "chemistry service failed", {
      status: upstream.status,
      currentVersion: failure.error.current_version ?? null,
      claimExpiresAt: failure.error.claim_expires_at ?? null,
      conflictEventIds: failure.error.conflict_event_ids ?? []
    });
  }
  throw new ApiError(
    "provider_unavailable",
    `chemistry service failed /chem/${operation} with HTTP ${upstream.status}`,
    { status: 502 }
  );
}
__name(proxyChem, "proxyChem");

// src/routes/chem-routes.ts
function chemRoute(operation) {
  return (context2) => proxyChem(
    context2.deps.env,
    operation,
    context2.request,
    context2.deps.chemFetch === void 0 ? {} : { fetchFn: context2.deps.chemFetch }
  );
}
__name(chemRoute, "chemRoute");

// src/env.ts
function objectName(publicationId, projectId, paperId) {
  return `${publicationId}|${projectId}|${paperId}`;
}
__name(objectName, "objectName");

// src/do-client.ts
var DO_ROUTES = {
  seed: "/internal/seed",
  claim: "/internal/claim",
  claimById: "/internal/claim/:claim_id",
  review: "/internal/review",
  snapshot: "/internal/snapshot",
  reaction: "/internal/reaction/:reaction_id",
  summary: "/internal/summary",
  collaboration: "/internal/collaboration",
  patch: "/internal/patch",
  events: "/internal/events",
  live: "/internal/live"
};
function doStub(env2, ref2) {
  return env2.PAPER_DO.get(env2.PAPER_DO.idFromName(objectName(ref2.publication_id, ref2.project_id, ref2.paper_id)));
}
__name(doStub, "doStub");
async function apiErrorFromResponse(response) {
  let body = null;
  try {
    body = await response.json();
  } catch {
    body = null;
  }
  const envelope = body;
  const error3 = envelope?.error;
  if (error3?.code !== void 0) {
    return new ApiError(error3.code, error3.message ?? "durable object error", {
      status: response.status,
      currentVersion: error3.current_version ?? null,
      claimExpiresAt: error3.claim_expires_at ?? null,
      conflictEventIds: error3.conflict_event_ids ?? []
    });
  }
  return new ApiError("provider_unavailable", `Durable Object returned HTTP ${response.status} without a JSON envelope`, {
    status: 502
  });
}
__name(apiErrorFromResponse, "apiErrorFromResponse");
async function callJson(env2, ref2, path, init = {}) {
  const response = await doStub(env2, ref2).fetch(new Request(`https://paper-review-object${path}`, init));
  if (!response.ok) throw await apiErrorFromResponse(response);
  const body = await response.json();
  if (body.ok !== true || body.value === void 0) {
    throw new ApiError("provider_unavailable", "Durable Object returned a malformed success envelope", { status: 502 });
  }
  return body.value;
}
__name(callJson, "callJson");
function jsonInit(method, payload) {
  return {
    method,
    headers: { "content-type": "application/json" },
    body: JSON.stringify(payload)
  };
}
__name(jsonInit, "jsonInit");
function seedPaper(env2, ref2, input) {
  return callJson(
    env2,
    ref2,
    DO_ROUTES.seed,
    jsonInit("POST", { ...ref2, ...input })
  );
}
__name(seedPaper, "seedPaper");
function acquireClaim(env2, ref2, actorId) {
  return callJson(env2, ref2, DO_ROUTES.claim, jsonInit("POST", { actor_id: actorId }));
}
__name(acquireClaim, "acquireClaim");
function renewClaim(env2, ref2, claimId, actorId) {
  return callJson(env2, ref2, `/internal/claim/${encodeURIComponent(claimId)}`, jsonInit("PATCH", { actor_id: actorId }));
}
__name(renewClaim, "renewClaim");
async function releaseClaim(env2, ref2, claimId, actorId, expectedExpiresAt = null) {
  const response = await doStub(env2, ref2).fetch(
    new Request(
      `https://paper-review-object/internal/claim/${encodeURIComponent(claimId)}`,
      jsonInit("DELETE", { actor_id: actorId, expires_at: expectedExpiresAt })
    )
  );
  if (!response.ok && response.status !== 204) throw await apiErrorFromResponse(response);
}
__name(releaseClaim, "releaseClaim");
function submitReview(env2, ref2, actor, command) {
  return callJson(env2, ref2, DO_ROUTES.review, jsonInit("POST", { actor, command }));
}
__name(submitReview, "submitReview");
function paperSnapshot(env2, ref2) {
  return callJson(env2, ref2, DO_ROUTES.snapshot);
}
__name(paperSnapshot, "paperSnapshot");
function paperSummary(env2, ref2) {
  return callJson(env2, ref2, DO_ROUTES.summary);
}
__name(paperSummary, "paperSummary");
function paperCollaboration(env2, ref2) {
  return callJson(env2, ref2, DO_ROUTES.collaboration);
}
__name(paperCollaboration, "paperCollaboration");
function exportPatch(env2, ref2) {
  return callJson(env2, ref2, DO_ROUTES.patch);
}
__name(exportPatch, "exportPatch");
function forwardWebSocket(env2, ref2, request) {
  return doStub(env2, ref2).fetch(
    new Request(`https://paper-review-object${DO_ROUTES.live}${new URL(request.url).search}`, request)
  );
}
__name(forwardWebSocket, "forwardWebSocket");

// ../../contracts/v2/runtime.mjs
var runtime_exports = {};
__export(runtime_exports, {
  API_ERROR_CODES: () => API_ERROR_CODES,
  CONTRACT_ENUMS: () => CONTRACT_ENUMS,
  ContractError: () => ContractError,
  SCHEMA_VERSION: () => SCHEMA_VERSION,
  canonicalJson: () => canonicalJson,
  decodeReactionId: () => decodeReactionId,
  encodeReactionId: () => encodeReactionId,
  isPlainObject: () => isPlainObject,
  journalLineHash: () => journalLineHash,
  rejectUnknownKeys: () => rejectUnknownKeys,
  sha256Hex: () => sha256Hex,
  validateActor: () => validateActor,
  validateApiErrorBody: () => validateApiErrorBody,
  validateApiFailure: () => validateApiFailure,
  validateAutoFlag: () => validateAutoFlag,
  validateBBox: () => validateBBox,
  validateBaselineImport: () => validateBaselineImport,
  validateCheck: () => validateCheck,
  validateChecks: () => validateChecks,
  validateClaim: () => validateClaim,
  validateConditions: () => validateConditions,
  validateCounts: () => validateCounts,
  validateDepiction: () => validateDepiction,
  validateEdit: () => validateEdit,
  validateEvidence: () => validateEvidence,
  validateField: () => validateField,
  validateISOTime: () => validateISOTime,
  validateId: () => validateId,
  validateImportResult: () => validateImportResult,
  validateJournalChain: () => validateJournalChain,
  validateJournalLine: () => validateJournalLine,
  validateJournalPayload: () => validateJournalPayload,
  validateLiveEvent: () => validateLiveEvent,
  validateMol: () => validateMol,
  validateMolblockV3000: () => validateMolblockV3000,
  validateOperation: () => validateOperation,
  validateOutcome: () => validateOutcome,
  validatePage: () => validatePage,
  validatePaper: () => validatePaper,
  validateParticipant: () => validateParticipant,
  validatePatch: () => validatePatch,
  validatePatchResult: () => validatePatchResult,
  validatePatchSequence: () => validatePatchSequence,
  validateProject: () => validateProject,
  validateProposal: () => validateProposal,
  validatePublishCommit: () => validatePublishCommit,
  validatePublishCommitPaper: () => validatePublishCommitPaper,
  validateQty: () => validateQty,
  validateReaction: () => validateReaction,
  validateReactionFile: () => validateReactionFile,
  validateReactionId: () => validateReactionId,
  validateRenderRequest: () => validateRenderRequest,
  validateRenderResult: () => validateRenderResult,
  validateReviewCommand: () => validateReviewCommand,
  validateReviewEvent: () => validateReviewEvent,
  validateSession: () => validateSession,
  validateSha256: () => validateSha256,
  validateSource: () => validateSource,
  validateSourceCrop: () => validateSourceCrop,
  validateStructureCandidate: () => validateStructureCandidate,
  validateTemplate: () => validateTemplate
});
import { createHash } from "node:crypto";
var SCHEMA_VERSION = "2.0.0";
var ContractError = class extends Error {
  static {
    __name(this, "ContractError");
  }
  /**
   * @param {string} code stable machine-readable code
   * @param {string} message human-readable explanation
   * @param {string} path locator of the offending value
   */
  constructor(code, message, path = "$") {
    super(`${code}: ${message} (at ${path})`);
    this.name = "ContractError";
    this.code = code;
    this.path = path;
  }
};
function fail(code, message, path = "$") {
  throw new ContractError(code, message, path);
}
__name(fail, "fail");
var CONTRACT_ENUMS = Object.freeze({
  status: Object.freeze(["pending", "verified", "flagged", "rejected"]),
  field_states: Object.freeze(["reported", "not_reported", "unresolved"]),
  field_origins: Object.freeze(["experiment", "template", "human", "unknown"]),
  qty_operators: Object.freeze(["=", "<", ">", "<=", ">=", "~", "range", "not_reported"]),
  source_kinds: Object.freeze(["main", "si", "workbook", "figure", "other"]),
  evidence_anchor_kinds: Object.freeze(["page", "seed_row", "unresolved"]),
  coordinate_origins: Object.freeze(["none", "document", "chemdraw", "ocsr", "editor", "generated"]),
  depiction_bases: Object.freeze(["native", "template", "generated"]),
  participant_roles: Object.freeze(["substrate", "reagent", "catalyst", "additive", "product", "byproduct", "other"]),
  outcome_roles: Object.freeze(["desired", "competing", "side", "unassigned"]),
  yield_bases: Object.freeze(["isolated", "nmr", "crude", "lcms", "unknown", "not_reported"]),
  yield_scopes: Object.freeze(["single_step", "sequence", "global", "not_reported"]),
  selectivity_kinds: Object.freeze(["dr", "ee", "rr", "er", "other"]),
  severities: Object.freeze(["info", "warning", "error"]),
  check_results: Object.freeze(["unchecked", "matched", "not_reported", "needs_fix"]),
  check_keys: Object.freeze(["structures", "conditions", "outcomes", "provenance"]),
  decision_tags: Object.freeze(["structure", "conditions", "outcome", "evidence", "out_of_scope", "other"]),
  edit_kinds: Object.freeze(["description", "conditions", "outcomes", "participants", "structure", "pose", "checks"]),
  operation_kinds: Object.freeze(["edit", "verify", "flag", "reject", "undo", "adopt_proposal", "set_template"]),
  journal_payload_kinds: Object.freeze(["ingest", "review", "apply_patch"]),
  live_event_kinds: Object.freeze(["ingested", "review_committed", "patch_applied", "resync"]),
  mol_providers: Object.freeze(["molscribe", "indigo", "rdkit"]),
  alignment_results: Object.freeze(["native", "aligned", "generated", "no_match", "ambiguous", "timed_out"]),
  clipboard_formats: Object.freeze(["cdx", "cdxml", "molfile", "smiles"]),
  export_formats: Object.freeze(["review-package", "experiments", "ml-dataset", "rph", "xlsx", "verified-sdf"]),
  session_modes: Object.freeze(["local", "cloud"]),
  capability_keys: Object.freeze(["workspace_write", "review", "native_clipboard", "ocsr", "export_patch", "publish"]),
  ocsr_input_kinds: Object.freeze(["image", "crop"])
});
var STATUS = CONTRACT_ENUMS.status;
var FIELD_STATES = CONTRACT_ENUMS.field_states;
var FIELD_ORIGINS = CONTRACT_ENUMS.field_origins;
var QTY_OPERATORS = CONTRACT_ENUMS.qty_operators;
var SOURCE_KINDS = CONTRACT_ENUMS.source_kinds;
var COORDINATE_ORIGINS = CONTRACT_ENUMS.coordinate_origins;
var DEPICTION_BASES = CONTRACT_ENUMS.depiction_bases;
var PARTICIPANT_ROLES = CONTRACT_ENUMS.participant_roles;
var OUTCOME_ROLES = CONTRACT_ENUMS.outcome_roles;
var YIELD_BASES = CONTRACT_ENUMS.yield_bases;
var YIELD_SCOPES = CONTRACT_ENUMS.yield_scopes;
var SELECTIVITY_KINDS = CONTRACT_ENUMS.selectivity_kinds;
var SEVERITIES = CONTRACT_ENUMS.severities;
var CHECK_RESULTS = CONTRACT_ENUMS.check_results;
var CHECK_KEYS = CONTRACT_ENUMS.check_keys;
var DECISION_TAGS = CONTRACT_ENUMS.decision_tags;
var EDIT_KINDS = CONTRACT_ENUMS.edit_kinds;
var OPERATION_KINDS = CONTRACT_ENUMS.operation_kinds;
var MOL_PROVIDERS = CONTRACT_ENUMS.mol_providers;
var ALIGNMENT_RESULTS = CONTRACT_ENUMS.alignment_results;
var SESSION_MODES = CONTRACT_ENUMS.session_modes;
var CAPABILITY_KEYS = CONTRACT_ENUMS.capability_keys;
var hasOwn = /* @__PURE__ */ __name((obj, key) => Object.prototype.hasOwnProperty.call(obj, key), "hasOwn");
function isPlainObject(value) {
  if (value === null || typeof value !== "object" || Array.isArray(value)) return false;
  const proto = Object.getPrototypeOf(value);
  return proto === Object.prototype || proto === null;
}
__name(isPlainObject, "isPlainObject");
function expectObject(value, path, name) {
  if (!isPlainObject(value)) fail("invalid_type", `${name} must be a plain object`, path);
}
__name(expectObject, "expectObject");
function rejectUnknownKeys(obj, allowed, path = "$", required = allowed, name = "object") {
  expectObject(obj, path, name);
  for (const key of Object.keys(obj)) {
    if (!allowed.includes(key)) fail("unknown_key", `${name} must not carry the field "${key}"`, `${path}.${key}`);
  }
  for (const key of required) {
    if (!hasOwn(obj, key)) fail("missing_key", `${name} requires the field "${key}"`, `${path}.${key}`);
  }
  return obj;
}
__name(rejectUnknownKeys, "rejectUnknownKeys");
function expectString(value, path, what) {
  if (typeof value !== "string") fail("invalid_type", `${what} must be a string`, path);
  return value;
}
__name(expectString, "expectString");
function expectNonEmptyString(value, path, what) {
  expectString(value, path, what);
  if (value.length === 0) fail("invalid_value", `${what} must not be empty`, path);
  return value;
}
__name(expectNonEmptyString, "expectNonEmptyString");
function expectBool(value, path, what) {
  if (typeof value !== "boolean") fail("invalid_type", `${what} must be a boolean`, path);
  return value;
}
__name(expectBool, "expectBool");
function expectFiniteNumber(value, path, what) {
  if (typeof value !== "number" || !Number.isFinite(value)) {
    fail("invalid_number", `${what} must be a finite number`, path);
  }
  return value;
}
__name(expectFiniteNumber, "expectFiniteNumber");
function expectInteger(value, path, what, min) {
  if (typeof value !== "number" || !Number.isInteger(value)) fail("invalid_number", `${what} must be an integer`, path);
  if (min !== void 0 && value < min) fail("invalid_number", `${what} must be >= ${min}`, path);
  return value;
}
__name(expectInteger, "expectInteger");
function expectEnum(value, allowed, path, what) {
  if (!allowed.includes(value)) {
    fail("invalid_enum", `${what} must be one of ${allowed.join("|")}, got ${JSON.stringify(value)}`, path);
  }
  return value;
}
__name(expectEnum, "expectEnum");
function expectArray(value, path, what) {
  if (!Array.isArray(value)) fail("invalid_type", `${what} must be an array`, path);
  return value;
}
__name(expectArray, "expectArray");
function expectNullable(value, path, checker, what) {
  if (value !== null) checker(value, path, what);
  return value;
}
__name(expectNullable, "expectNullable");
var CONTROL_CHARS = /[\u0000-\u001f\u007f-\u009f]/;
var ISO_TIME = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,9})?Z$/;
var SHA256_HEX = /^[a-f0-9]{64}$/;
function validateId(value, path = "$") {
  expectString(value, path, "id");
  if (value.length < 1 || value.length > 200) fail("invalid_id", "id length must be 1..200", path);
  if (value !== value.trim()) fail("invalid_id", "id must not have leading or trailing whitespace", path);
  if (CONTROL_CHARS.test(value)) fail("invalid_id", "id must not contain control characters", path);
  if (value.includes("/") || value.includes("\\")) fail("invalid_id", "id must not contain a path separator", path);
  return value;
}
__name(validateId, "validateId");
function validateSha256(value, path = "$") {
  expectString(value, path, "sha256");
  if (!SHA256_HEX.test(value)) fail("invalid_sha256", "expected 64 lowercase hex characters", path);
  return value;
}
__name(validateSha256, "validateSha256");
function validateISOTime(value, path = "$") {
  expectString(value, path, "timestamp");
  if (!ISO_TIME.test(value)) fail("invalid_time", "timestamp must be RFC 3339 UTC ending in Z", path);
  if (Number.isNaN(Date.parse(value))) fail("invalid_time", "timestamp is not a real instant", path);
  return value;
}
__name(validateISOTime, "validateISOTime");
function validateBBox(bbox, path = "$") {
  expectArray(bbox, path, "bbox");
  if (bbox.length !== 4) fail("invalid_bbox", "bbox must have exactly 4 numbers", path);
  bbox.forEach((value, index) => expectFiniteNumber(value, `${path}[${index}]`, "bbox coordinate"));
  const [x0, y0, x1, y1] = bbox;
  if (x0 < 0 || y0 < 0 || x1 > 1 || y1 > 1) {
    fail("invalid_bbox", "bbox coordinates must all lie inside [0,1]", path);
  }
  if (!(x0 < x1)) fail("invalid_bbox", "bbox must satisfy x0 < x1 (zero-width or inverted box)", path);
  if (!(y0 < y1)) fail("invalid_bbox", "bbox must satisfy y0 < y1 (zero-height or inverted box)", path);
  return bbox;
}
__name(validateBBox, "validateBBox");
function validateMolblockV3000(block, path = "$") {
  expectString(block, path, "molblock_v3000");
  if (block.length === 0) fail("invalid_molblock", "molblock_v3000 must not be empty", path);
  if (!block.includes("V3000")) fail("invalid_molblock", "molblock must be a V3000 molfile", path);
  if (!/(^|\n)M {2}END\s*$/.test(block)) fail("invalid_molblock", "molblock must end with 'M  END'", path);
  return block;
}
__name(validateMolblockV3000, "validateMolblockV3000");
var QTY_KEYS = ["raw", "operator", "value", "range", "unit"];
var COMPARISON_OPERATORS = ["=", "<", ">", "<=", ">=", "~"];
function validateQty(qty, path = "$") {
  rejectUnknownKeys(qty, QTY_KEYS, path, QTY_KEYS, "Qty");
  expectString(qty.raw, `${path}.raw`, "Qty.raw");
  expectNullable(qty.unit, `${path}.unit`, expectString, "Qty.unit");
  if (qty.operator !== null) expectEnum(qty.operator, QTY_OPERATORS, `${path}.operator`, "Qty.operator");
  expectNullable(qty.value, `${path}.value`, expectFiniteNumber, "Qty.value");
  const operator = qty.operator;
  if (COMPARISON_OPERATORS.includes(operator)) {
    if (qty.value === null) fail("invalid_qty", `operator "${operator}" requires a numeric value`, `${path}.value`);
    if (qty.range !== null) fail("invalid_qty", `operator "${operator}" must not carry a range`, `${path}.range`);
  } else if (operator === "range") {
    if (qty.value !== null) fail("invalid_qty", 'operator "range" must have value === null', `${path}.value`);
    rejectUnknownKeys(qty.range, ["min", "max"], `${path}.range`, ["min", "max"], "Qty.range");
    expectFiniteNumber(qty.range.min, `${path}.range.min`, "Qty.range.min");
    expectFiniteNumber(qty.range.max, `${path}.range.max`, "Qty.range.max");
    if (!(qty.range.min <= qty.range.max)) fail("invalid_qty", "range must satisfy min <= max", `${path}.range`);
  } else if (operator === "not_reported") {
    if (qty.value !== null || qty.range !== null || qty.unit !== null) {
      fail("invalid_qty", 'operator "not_reported" requires value, range and unit to be null', path);
    }
  } else {
    if (qty.value !== null) fail("invalid_qty", "unparsed Qty (operator null) must have value === null", `${path}.value`);
    if (qty.range !== null) fail("invalid_qty", "unparsed Qty (operator null) must have range === null", `${path}.range`);
  }
  return qty;
}
__name(validateQty, "validateQty");
var FIELD_KEYS = ["state", "value", "evidence_ids", "origin"];
function validateField(field, valueValidator = null, path = "$") {
  rejectUnknownKeys(field, FIELD_KEYS, path, FIELD_KEYS, "Field");
  expectEnum(field.state, FIELD_STATES, `${path}.state`, "Field.state");
  expectEnum(field.origin, FIELD_ORIGINS, `${path}.origin`, "Field.origin");
  expectArray(field.evidence_ids, `${path}.evidence_ids`, "Field.evidence_ids");
  field.evidence_ids.forEach((id, index) => validateId(id, `${path}.evidence_ids[${index}]`));
  if (field.state === "reported") {
    if (field.value === null) fail("field_state_violation", "reported field requires a non-null value", `${path}.value`);
    if (field.evidence_ids.length === 0) {
      fail("field_state_violation", "reported field requires at least one evidence id", `${path}.evidence_ids`);
    }
    if (field.origin === "unknown") {
      fail("field_state_violation", "reported field requires origin experiment|template|human", `${path}.origin`);
    }
    if (valueValidator) valueValidator(field.value, `${path}.value`);
  } else if (field.value !== null) {
    fail("field_state_violation", `${field.state} field must have value === null`, `${path}.value`);
  }
  return field;
}
__name(validateField, "validateField");
var DEPICTION_KEYS = [
  "basis",
  "template_id",
  "template_revision",
  "aligned_molblock_v3000",
  "rotate_quarters",
  "flip_x",
  "flip_y"
];
function validateDepiction(depiction, path = "$") {
  rejectUnknownKeys(depiction, DEPICTION_KEYS, path, DEPICTION_KEYS, "Mol.depiction");
  expectEnum(depiction.basis, DEPICTION_BASES, `${path}.basis`, "depiction.basis");
  expectNullable(depiction.template_id, `${path}.template_id`, validateId, "template_id");
  expectNullable(depiction.template_revision, `${path}.template_revision`, (value, at) => expectInteger(value, at, "template_revision", 1), "template_revision");
  expectNullable(depiction.aligned_molblock_v3000, `${path}.aligned_molblock_v3000`, validateMolblockV3000, "aligned_molblock_v3000");
  expectInteger(depiction.rotate_quarters, `${path}.rotate_quarters`, "rotate_quarters", 0);
  if (depiction.rotate_quarters > 3) fail("invalid_number", "rotate_quarters must be 0..3", `${path}.rotate_quarters`);
  expectBool(depiction.flip_x, `${path}.flip_x`, "flip_x");
  expectBool(depiction.flip_y, `${path}.flip_y`, "flip_y");
  if (depiction.basis === "template") {
    if (depiction.template_id === null || depiction.template_revision === null) {
      fail("invalid_depiction", 'basis "template" requires template_id and template_revision', path);
    }
    if (depiction.aligned_molblock_v3000 === null) {
      fail("invalid_depiction", 'basis "template" requires aligned_molblock_v3000', `${path}.aligned_molblock_v3000`);
    }
  } else if (depiction.template_id !== null || depiction.template_revision !== null || depiction.aligned_molblock_v3000 !== null) {
    fail("invalid_depiction", `basis "${depiction.basis}" must not carry template fields`, path);
  }
  return depiction;
}
__name(validateDepiction, "validateDepiction");
var MOL_KEYS = ["canonical_smiles", "molblock_v3000", "coordinate_origin", "source_crop_id", "depiction"];
function validateMol(mol, path = "$") {
  rejectUnknownKeys(mol, MOL_KEYS, path, MOL_KEYS, "Mol");
  expectNullable(mol.canonical_smiles, `${path}.canonical_smiles`, expectNonEmptyString, "canonical_smiles");
  expectNullable(mol.molblock_v3000, `${path}.molblock_v3000`, validateMolblockV3000, "molblock_v3000");
  if (mol.canonical_smiles === null && mol.molblock_v3000 === null) {
    fail("invalid_mol", "Mol requires canonical_smiles or molblock_v3000", path);
  }
  expectEnum(mol.coordinate_origin, COORDINATE_ORIGINS, `${path}.coordinate_origin`, "Mol.coordinate_origin");
  expectNullable(mol.source_crop_id, `${path}.source_crop_id`, validateId, "source_crop_id");
  validateDepiction(mol.depiction, `${path}.depiction`);
  return mol;
}
__name(validateMol, "validateMol");
function validateParticipant(participant, path = "$") {
  const keys = ["participant_id", "role", "label", "structure", "equivalents"];
  rejectUnknownKeys(participant, keys, path, keys, "Participant");
  validateId(participant.participant_id, `${path}.participant_id`);
  expectEnum(participant.role, PARTICIPANT_ROLES, `${path}.role`, "Participant.role");
  expectNullable(participant.label, `${path}.label`, expectString, "Participant.label");
  validateField(participant.structure, validateMol, `${path}.structure`);
  validateField(participant.equivalents, validateQty, `${path}.equivalents`);
  return participant;
}
__name(validateParticipant, "validateParticipant");
function validateSolventList(value, path) {
  expectArray(value, path, "solvents");
  value.forEach((solvent, index) => {
    const keys = ["name", "ratio", "volume"];
    rejectUnknownKeys(solvent, keys, `${path}[${index}]`, keys, "solvent");
    expectNonEmptyString(solvent.name, `${path}[${index}].name`, "solvent.name");
    expectNullable(solvent.ratio, `${path}[${index}].ratio`, expectString, "solvent.ratio");
    expectNullable(solvent.volume, `${path}[${index}].volume`, validateQty, "solvent.volume");
  });
}
__name(validateSolventList, "validateSolventList");
function validateEquivalentList(value, path) {
  expectArray(value, path, "equivalents");
  value.forEach((equivalent, index) => {
    const keys = ["participant_id", "label", "amount"];
    rejectUnknownKeys(equivalent, keys, `${path}[${index}]`, keys, "equivalent");
    expectNullable(equivalent.participant_id, `${path}[${index}].participant_id`, validateId, "participant_id");
    expectNonEmptyString(equivalent.label, `${path}[${index}].label`, "equivalent.label");
    expectNullable(equivalent.amount, `${path}[${index}].amount`, validateQty, "equivalent.amount");
  });
}
__name(validateEquivalentList, "validateEquivalentList");
function validateStringList(value, path) {
  expectArray(value, path, "string list");
  value.forEach((item, index) => expectString(item, `${path}[${index}]`, "list item"));
}
__name(validateStringList, "validateStringList");
function validateOtherList(value, path) {
  expectArray(value, path, "conditions.other");
  value.forEach((item, index) => {
    const keys = ["name", "reported_text"];
    rejectUnknownKeys(item, keys, `${path}[${index}]`, keys, "conditions.other entry");
    expectNonEmptyString(item.name, `${path}[${index}].name`, "conditions.other name");
    expectString(item.reported_text, `${path}[${index}].reported_text`, "conditions.other reported_text");
  });
}
__name(validateOtherList, "validateOtherList");
var CONDITION_FIELDS = [
  ["temperature", validateQty],
  ["time", validateQty],
  ["concentration", validateQty],
  ["atmosphere", (value, path) => expectString(value, path, "atmosphere")],
  ["scale", validateQty],
  ["solvents", validateSolventList],
  ["equivalents", validateEquivalentList],
  ["catalysts", validateStringList],
  ["additives", validateStringList],
  ["other", validateOtherList]
];
function validateConditions(conditions, path = "$") {
  const keys = CONDITION_FIELDS.map(([key]) => key);
  rejectUnknownKeys(conditions, keys, path, keys, "Conditions");
  for (const [key, checker] of CONDITION_FIELDS) {
    validateField(conditions[key], checker, `${path}.${key}`);
  }
  return conditions;
}
__name(validateConditions, "validateConditions");
var YIELD_KEYS = ["measure", "basis", "scope"];
function validateYieldValue(value, path) {
  rejectUnknownKeys(value, YIELD_KEYS, path, YIELD_KEYS, "Outcome.yield value");
  validateQty(value.measure, `${path}.measure`);
  expectEnum(value.basis, YIELD_BASES, `${path}.basis`, "yield.basis");
  expectEnum(value.scope, YIELD_SCOPES, `${path}.scope`, "yield.scope");
}
__name(validateYieldValue, "validateYieldValue");
function validateSelectivityValue(value, path) {
  expectArray(value, path, "Outcome.selectivity");
  value.forEach((entry, index) => {
    const keys = ["kind", "raw", "ratio_parts", "percent", "assignment"];
    rejectUnknownKeys(entry, keys, `${path}[${index}]`, keys, "selectivity entry");
    expectEnum(entry.kind, SELECTIVITY_KINDS, `${path}[${index}].kind`, "selectivity.kind");
    expectNonEmptyString(entry.raw, `${path}[${index}].raw`, "selectivity.raw");
    expectNullable(entry.ratio_parts, `${path}[${index}].ratio_parts`, (parts, at) => {
      expectArray(parts, at, "ratio_parts");
      if (parts.length < 2) fail("invalid_selectivity", "ratio_parts needs at least two numbers", at);
      parts.forEach((part, partIndex) => expectFiniteNumber(part, `${at}[${partIndex}]`, "ratio part"));
    }, "ratio_parts");
    expectNullable(entry.percent, `${path}[${index}].percent`, (percent, at) => {
      const number = expectFiniteNumber(percent, at, "selectivity.percent");
      if (number < 0 || number > 100) fail("invalid_selectivity", "selectivity.percent must be within 0..100", at);
    }, "percent");
    expectNullable(entry.assignment, `${path}[${index}].assignment`, expectString, "selectivity.assignment");
  });
}
__name(validateSelectivityValue, "validateSelectivityValue");
function validateOutcome(outcome, path = "$") {
  const keys = ["outcome_id", "product_id", "role", "yield", "selectivity"];
  rejectUnknownKeys(outcome, keys, path, keys, "Outcome");
  validateId(outcome.outcome_id, `${path}.outcome_id`);
  expectNullable(outcome.product_id, `${path}.product_id`, validateId, "Outcome.product_id");
  expectEnum(outcome.role, OUTCOME_ROLES, `${path}.role`, "Outcome.role");
  validateField(outcome.yield, validateYieldValue, `${path}.yield`);
  validateField(outcome.selectivity, validateSelectivityValue, `${path}.selectivity`);
  return outcome;
}
__name(validateOutcome, "validateOutcome");
function validateAutoFlag(flag, path = "$") {
  const keys = ["flag_id", "code", "severity", "message", "field_path", "evidence_ids", "rule_version"];
  rejectUnknownKeys(flag, keys, path, keys, "AutoFlag");
  validateId(flag.flag_id, `${path}.flag_id`);
  expectNonEmptyString(flag.code, `${path}.code`, "AutoFlag.code");
  if (!/^[A-Z][A-Z0-9_]*$/.test(flag.code)) fail("invalid_flag", "AutoFlag.code must be UPPER_SNAKE_CASE", `${path}.code`);
  expectEnum(flag.severity, SEVERITIES, `${path}.severity`, "AutoFlag.severity");
  expectString(flag.message, `${path}.message`, "AutoFlag.message");
  expectNullable(flag.field_path, `${path}.field_path`, expectString, "AutoFlag.field_path");
  expectArray(flag.evidence_ids, `${path}.evidence_ids`, "AutoFlag.evidence_ids");
  flag.evidence_ids.forEach((id, index) => validateId(id, `${path}.evidence_ids[${index}]`));
  expectNonEmptyString(flag.rule_version, `${path}.rule_version`, "AutoFlag.rule_version");
  return flag;
}
__name(validateAutoFlag, "validateAutoFlag");
function validateCheck(check, path = "$") {
  const keys = ["result", "evidence_ids", "reason"];
  rejectUnknownKeys(check, keys, path, keys, "Check");
  expectEnum(check.result, CHECK_RESULTS, `${path}.result`, "Check.result");
  expectArray(check.evidence_ids, `${path}.evidence_ids`, "Check.evidence_ids");
  check.evidence_ids.forEach((id, index) => validateId(id, `${path}.evidence_ids[${index}]`));
  expectNullable(check.reason, `${path}.reason`, expectString, "Check.reason");
  if (check.result !== "unchecked" && check.evidence_ids.length === 0 && check.reason === null) {
    fail("invalid_check", "an addressed Check needs evidence ids or an explicit reason", path);
  }
  return check;
}
__name(validateCheck, "validateCheck");
function validateChecks(checks, path = "$") {
  rejectUnknownKeys(checks, CHECK_KEYS, path, CHECK_KEYS, "Checks");
  for (const key of CHECK_KEYS) validateCheck(checks[key], `${path}.${key}`);
  return checks;
}
__name(validateChecks, "validateChecks");
function validateEvidence(evidence, path = "$") {
  const keys = ["evidence_id", "source_id", "anchor", "quote", "entry_label"];
  rejectUnknownKeys(evidence, keys, path, keys, "Evidence");
  validateId(evidence.evidence_id, `${path}.evidence_id`);
  expectNullable(evidence.source_id, `${path}.source_id`, validateId, "Evidence.source_id");
  const anchor = evidence.anchor;
  expectObject(anchor, `${path}.anchor`, "Evidence.anchor");
  const kind = anchor.kind;
  if (kind === "page") {
    const anchorKeys = ["kind", "page", "bbox"];
    rejectUnknownKeys(anchor, anchorKeys, `${path}.anchor`, anchorKeys, "page anchor");
    expectInteger(anchor.page, `${path}.anchor.page`, "anchor.page", 1);
    expectNullable(anchor.bbox, `${path}.anchor.bbox`, validateBBox, "anchor.bbox");
  } else if (kind === "seed_row") {
    const anchorKeys = ["kind", "sheet", "row", "cell"];
    rejectUnknownKeys(anchor, anchorKeys, `${path}.anchor`, anchorKeys, "seed_row anchor");
    expectNonEmptyString(anchor.sheet, `${path}.anchor.sheet`, "anchor.sheet");
    expectInteger(anchor.row, `${path}.anchor.row`, "anchor.row", 1);
    expectNullable(anchor.cell, `${path}.anchor.cell`, expectString, "anchor.cell");
  } else if (kind === "unresolved") {
    const anchorKeys = ["kind", "source_label"];
    rejectUnknownKeys(anchor, anchorKeys, `${path}.anchor`, anchorKeys, "unresolved anchor");
    expectNonEmptyString(anchor.source_label, `${path}.anchor.source_label`, "anchor.source_label");
  } else {
    fail("invalid_enum", `unknown evidence anchor kind ${JSON.stringify(kind)}`, `${path}.anchor.kind`);
  }
  expectNullable(evidence.quote, `${path}.quote`, expectString, "Evidence.quote");
  expectNullable(evidence.entry_label, `${path}.entry_label`, expectString, "Evidence.entry_label");
  return evidence;
}
__name(validateEvidence, "validateEvidence");
function validateSource(source, path = "$") {
  const keys = ["source_id", "kind", "label", "sha256", "media_id", "page_count"];
  rejectUnknownKeys(source, keys, path, keys, "Source");
  validateId(source.source_id, `${path}.source_id`);
  expectEnum(source.kind, SOURCE_KINDS, `${path}.kind`, "Source.kind");
  expectString(source.label, `${path}.label`, "Source.label");
  expectNullable(source.sha256, `${path}.sha256`, validateSha256, "Source.sha256");
  expectNullable(source.media_id, `${path}.media_id`, validateId, "Source.media_id");
  expectNullable(source.page_count, `${path}.page_count`, (value, at) => expectInteger(value, at, "page_count", 1), "Source.page_count");
  return source;
}
__name(validateSource, "validateSource");
function validateSourceCrop(crop, path = "$") {
  const keys = ["crop_id", "evidence_id", "source_id", "page", "bbox", "media_id", "sha256", "width_px", "height_px"];
  rejectUnknownKeys(crop, keys, path, keys, "SourceCrop");
  validateId(crop.crop_id, `${path}.crop_id`);
  validateId(crop.evidence_id, `${path}.evidence_id`);
  validateId(crop.source_id, `${path}.source_id`);
  expectInteger(crop.page, `${path}.page`, "SourceCrop.page", 1);
  validateBBox(crop.bbox, `${path}.bbox`);
  validateId(crop.media_id, `${path}.media_id`);
  validateSha256(crop.sha256, `${path}.sha256`);
  expectInteger(crop.width_px, `${path}.width_px`, "SourceCrop.width_px", 1);
  expectInteger(crop.height_px, `${path}.height_px`, "SourceCrop.height_px", 1);
  return crop;
}
__name(validateSourceCrop, "validateSourceCrop");
function validateTemplate(template, path = "$") {
  const keys = [
    "template_id",
    "revision",
    "scope_label",
    "role",
    "source_reaction_id",
    "source_participant_id",
    "source_crop_id",
    "molblock_v3000",
    "created_by",
    "created_at"
  ];
  rejectUnknownKeys(template, keys, path, keys, "Template");
  validateId(template.template_id, `${path}.template_id`);
  expectInteger(template.revision, `${path}.revision`, "Template.revision", 1);
  expectNonEmptyString(template.scope_label, `${path}.scope_label`, "Template.scope_label");
  expectEnum(template.role, PARTICIPANT_ROLES, `${path}.role`, "Template.role");
  validateId(template.source_reaction_id, `${path}.source_reaction_id`);
  validateId(template.source_participant_id, `${path}.source_participant_id`);
  validateId(template.source_crop_id, `${path}.source_crop_id`);
  validateMolblockV3000(template.molblock_v3000, `${path}.molblock_v3000`);
  validateId(template.created_by, `${path}.created_by`);
  validateISOTime(template.created_at, `${path}.created_at`);
  return template;
}
__name(validateTemplate, "validateTemplate");
var RX_PREFIX = "rx";
var ID_SAFE_CHAR = /^[A-Za-z0-9_]$/;
var encoder2 = new TextEncoder();
var decoder2 = new TextDecoder("utf-8", { fatal: true });
function encodeComponent(value, path) {
  validateId(value, path);
  let out = "";
  for (const character of value) {
    if (ID_SAFE_CHAR.test(character)) {
      out += character;
      continue;
    }
    for (const byte of encoder2.encode(character)) {
      out += `%${byte.toString(16).toUpperCase().padStart(2, "0")}`;
    }
  }
  return out;
}
__name(encodeComponent, "encodeComponent");
function decodeComponent(value, path) {
  const bytes = [];
  for (let index = 0; index < value.length; index += 1) {
    const character = value[index];
    if (character === "%") {
      const hex = value.slice(index + 1, index + 3);
      if (!/^[0-9A-F]{2}$/.test(hex)) fail("invalid_reaction_id", "malformed percent escape", path);
      bytes.push(Number.parseInt(hex, 16));
      index += 2;
    } else if (/^[A-Za-z0-9_]$/.test(character)) {
      bytes.push(character.charCodeAt(0));
    } else {
      fail("invalid_reaction_id", `unexpected character ${JSON.stringify(character)} in reaction id`, path);
    }
  }
  let decoded;
  try {
    decoded = decoder2.decode(Uint8Array.from(bytes));
  } catch {
    fail("invalid_reaction_id", "reaction id component is not valid UTF-8", path);
  }
  try {
    validateId(decoded, path);
  } catch (error3) {
    fail("invalid_reaction_id", `reaction id component rejected: ${error3.message}`, path);
  }
  return decoded;
}
__name(decodeComponent, "decodeComponent");
function encodeReactionId(parts) {
  const keys = ["project_id", "paper_id", "run_id", "experiment_id"];
  rejectUnknownKeys(parts, keys, "$", keys, "ReactionId parts");
  const encoded = keys.map((key) => encodeComponent(parts[key], `$.${key}`));
  return [RX_PREFIX, ...encoded].join(".");
}
__name(encodeReactionId, "encodeReactionId");
function decodeReactionId(id) {
  expectString(id, "$", "reaction_id");
  const segments = id.split(".");
  if (segments.length !== 5 || segments[0] !== RX_PREFIX) {
    fail("invalid_reaction_id", "reaction id must look like rx.<project>.<paper>.<run>.<experiment>", "$");
  }
  const [projectId, paperId, runId, experimentId] = segments.slice(1).map((segment, index) => {
    if (segment.length === 0) fail("invalid_reaction_id", "reaction id component must not be empty", `$.segment[${index}]`);
    return decodeComponent(segment, `$.segment[${index}]`);
  });
  const parts = { project_id: projectId, paper_id: paperId, run_id: runId, experiment_id: experimentId };
  if (encodeReactionId(parts) !== id) fail("invalid_reaction_id", "reaction id is not in canonical form", "$");
  return parts;
}
__name(decodeReactionId, "decodeReactionId");
function validateReactionId(id, ref2, path = "$") {
  validateId(id, path);
  const parts = decodeReactionId(id);
  if (ref2) {
    if (parts.project_id !== ref2.project_id) fail("reaction_id_mismatch", "reaction id project does not match the ref", path);
    if (parts.paper_id !== ref2.paper_id) fail("reaction_id_mismatch", "reaction id paper does not match the ref", path);
    const legacy = ref2.legacy;
    if (legacy) {
      if (parts.run_id !== legacy.run_id) fail("reaction_id_mismatch", "reaction id run does not match legacy.run_id", path);
      if (parts.experiment_id !== legacy.experiment_id) {
        fail("reaction_id_mismatch", "reaction id experiment does not match legacy.experiment_id", path);
      }
    }
  }
  return parts;
}
__name(validateReactionId, "validateReactionId");
function wellFormed(text) {
  if (typeof text.isWellFormed === "function") return text.isWellFormed();
  return !/[\uD800-\uDBFF](?![\uDC00-\uDFFF])|(?<![\uD800-\uDBFF])[\uDC00-\uDFFF]/.test(text);
}
__name(wellFormed, "wellFormed");
function quoteJsonString(text) {
  let out = '"';
  for (const character of text) {
    const code = character.codePointAt(0);
    if (code === 34) out += '\\"';
    else if (code === 92) out += "\\\\";
    else if (code === 8) out += "\\b";
    else if (code === 9) out += "\\t";
    else if (code === 10) out += "\\n";
    else if (code === 12) out += "\\f";
    else if (code === 13) out += "\\r";
    else if (code < 32) out += `\\u${code.toString(16).padStart(4, "0")}`;
    else out += character;
  }
  return `${out}"`;
}
__name(quoteJsonString, "quoteJsonString");
function writeCanonical(value, path) {
  if (value === null) return "null";
  const type = typeof value;
  if (type === "boolean") return value ? "true" : "false";
  if (type === "number") {
    if (!Number.isFinite(value)) fail("invalid_json_value", "NaN and Infinity are not JSON numbers", path);
    if (Object.is(value, -0)) return "0";
    return String(value);
  }
  if (type === "string") {
    if (!wellFormed(value)) fail("invalid_json_value", "string is not well-formed UTF-16", path);
    return quoteJsonString(value);
  }
  if (type === "undefined" || type === "function" || type === "symbol" || type === "bigint") {
    fail("invalid_json_value", `${type} is not a JSON value`, path);
  }
  if (Array.isArray(value)) {
    const items = value.map((item, index) => writeCanonical(item, `${path}[${index}]`));
    return `[${items.join(",")}]`;
  }
  if (isPlainObject(value)) {
    const keys = Object.keys(value);
    keys.sort();
    const members = keys.map((key) => {
      if (!wellFormed(key)) fail("invalid_json_value", "object key is not well-formed UTF-16", path);
      const memberPath = `${path}.${key}`;
      if (value[key] === void 0) fail("invalid_json_value", "undefined is not a JSON value", memberPath);
      return `${quoteJsonString(key)}:${writeCanonical(value[key], memberPath)}`;
    });
    return `{${members.join(",")}}`;
  }
  fail("invalid_json_value", "only plain objects, arrays and JSON primitives can be canonicalised", path);
}
__name(writeCanonical, "writeCanonical");
function canonicalJson(value) {
  return writeCanonical(value, "$");
}
__name(canonicalJson, "canonicalJson");
function sha256Hex(data) {
  const hash = createHash("sha256");
  if (typeof data === "string") hash.update(data, "utf8");
  else if (data instanceof Uint8Array) hash.update(data);
  else fail("invalid_type", "sha256Hex expects a string or Uint8Array", "$");
  return hash.digest("hex");
}
__name(sha256Hex, "sha256Hex");
function journalLineHash(line) {
  expectObject(line, "$", "JournalLine");
  if (!hasOwn(line, "body")) fail("invalid_journal_line", 'JournalLine requires the field "body"', "$.body");
  if (!hasOwn(line, "previous_sha256")) fail("invalid_journal_line", 'JournalLine requires the field "previous_sha256"', "$.previous_sha256");
  if (!isPlainObject(line.body)) fail("invalid_journal_line", "JournalLine.body must be an object", "$.body");
  const payload = { ...line.body, previous_sha256: line.previous_sha256 };
  return sha256Hex(canonicalJson(payload));
}
__name(journalLineHash, "journalLineHash");
function validateCounts(counts, path = "$") {
  const keys = ["papers", "reactions", "pending", "verified", "flagged", "rejected"];
  rejectUnknownKeys(counts, keys, path, keys, "Counts");
  for (const key of keys) expectInteger(counts[key], `${path}.${key}`, `Counts.${key}`, 0);
  return counts;
}
__name(validateCounts, "validateCounts");
function validateProject(project, path = "$") {
  const keys = ["schema_version", "project_id", "title", "description", "created_at"];
  rejectUnknownKeys(project, keys, path, keys, "Project");
  if (project.schema_version !== SCHEMA_VERSION) {
    fail("invalid_schema_version", `schema_version must be "${SCHEMA_VERSION}"`, `${path}.schema_version`);
  }
  validateId(project.project_id, `${path}.project_id`);
  expectString(project.title, `${path}.title`, "Project.title");
  expectString(project.description, `${path}.description`, "Project.description");
  validateISOTime(project.created_at, `${path}.created_at`);
  return project;
}
__name(validateProject, "validateProject");
function validatePaper(paper, path = "$") {
  const keys = [
    "project_id",
    "paper_id",
    "schema_version",
    "title",
    "doi",
    "journal",
    "year",
    "corresponding_authors",
    "sources",
    "templates"
  ];
  rejectUnknownKeys(paper, keys, path, keys, "Paper");
  validateId(paper.project_id, `${path}.project_id`);
  validateId(paper.paper_id, `${path}.paper_id`);
  if (paper.schema_version !== SCHEMA_VERSION) {
    fail("invalid_schema_version", `schema_version must be "${SCHEMA_VERSION}"`, `${path}.schema_version`);
  }
  expectString(paper.title, `${path}.title`, "Paper.title");
  expectNullable(paper.doi, `${path}.doi`, expectString, "Paper.doi");
  expectNullable(paper.journal, `${path}.journal`, expectString, "Paper.journal");
  expectNullable(paper.year, `${path}.year`, (value, at) => expectInteger(value, at, "Paper.year", 1), "Paper.year");
  expectArray(paper.corresponding_authors, `${path}.corresponding_authors`, "Paper.corresponding_authors");
  paper.corresponding_authors.forEach((author, index) => expectString(author, `${path}.corresponding_authors[${index}]`, "author"));
  expectArray(paper.sources, `${path}.sources`, "Paper.sources");
  paper.sources.forEach((source, index) => validateSource(source, `${path}.sources[${index}]`));
  expectArray(paper.templates, `${path}.templates`, "Paper.templates");
  paper.templates.forEach((template, index) => validateTemplate(template, `${path}.templates[${index}]`));
  assertUnique(paper.sources.map((source) => source.source_id), "paper source_id", `${path}.sources`);
  assertUnique(paper.templates.map((template) => template.template_id), "paper template_id", `${path}.templates`);
  return paper;
}
__name(validatePaper, "validatePaper");
function assertUnique(values, what, path) {
  const seen = /* @__PURE__ */ new Set();
  for (const value of values) {
    if (seen.has(value)) fail("duplicate_id", `${what} "${value}" is not unique`, path);
    seen.add(value);
  }
}
__name(assertUnique, "assertUnique");
function validateLegacy(legacy, path) {
  const keys = ["paper_id", "run_id", "experiment_id", "package_revision", "baseline_sha256"];
  rejectUnknownKeys(legacy, keys, path, keys, "Reaction.legacy");
  validateId(legacy.paper_id, `${path}.paper_id`);
  validateId(legacy.run_id, `${path}.run_id`);
  validateId(legacy.experiment_id, `${path}.experiment_id`);
  expectInteger(legacy.package_revision, `${path}.package_revision`, "legacy.package_revision", 1);
  validateSha256(legacy.baseline_sha256, `${path}.baseline_sha256`);
}
__name(validateLegacy, "validateLegacy");
function validateLastDecision(decision2, path) {
  const keys = ["event_id", "actor_id", "at", "tag", "note"];
  rejectUnknownKeys(decision2, keys, path, keys, "Reaction.last_decision");
  validateId(decision2.event_id, `${path}.event_id`);
  validateId(decision2.actor_id, `${path}.actor_id`);
  validateISOTime(decision2.at, `${path}.at`);
  expectNullable(decision2.tag, `${path}.tag`, (value, at) => expectEnum(value, DECISION_TAGS, at, "last_decision.tag"), "tag");
  expectNullable(decision2.note, `${path}.note`, expectString, "last_decision.note");
}
__name(validateLastDecision, "validateLastDecision");
function collectFieldEvidenceIds(field, sink, path) {
  rejectUnknownKeys(field, FIELD_KEYS, path, FIELD_KEYS, "Field");
  for (const id of field.evidence_ids) sink.add(id);
}
__name(collectFieldEvidenceIds, "collectFieldEvidenceIds");
function collectReactionEvidenceIds(reaction) {
  const sink = /* @__PURE__ */ new Set();
  const walkParticipant = /* @__PURE__ */ __name((participant, path) => {
    collectFieldEvidenceIds(participant.structure, sink, `${path}.structure`);
    collectFieldEvidenceIds(participant.equivalents, sink, `${path}.equivalents`);
  }, "walkParticipant");
  collectFieldEvidenceIds(reaction.description, sink, "$.description");
  reaction.reactants.forEach((p, i) => walkParticipant(p, `$.reactants[${i}]`));
  reaction.reagents.forEach((p, i) => walkParticipant(p, `$.reagents[${i}]`));
  reaction.products.forEach((p, i) => walkParticipant(p, `$.products[${i}]`));
  for (const [key] of CONDITION_FIELDS) collectFieldEvidenceIds(reaction.conditions[key], sink, `$.conditions.${key}`);
  reaction.outcomes.forEach((outcome, index) => {
    collectFieldEvidenceIds(outcome.yield, sink, `$.outcomes[${index}].yield`);
    collectFieldEvidenceIds(outcome.selectivity, sink, `$.outcomes[${index}].selectivity`);
  });
  reaction.auto_flags.forEach((flag) => flag.evidence_ids.forEach((id) => sink.add(id)));
  for (const key of CHECK_KEYS) reaction.checks[key].evidence_ids.forEach((id) => sink.add(id));
  return sink;
}
__name(collectReactionEvidenceIds, "collectReactionEvidenceIds");
function validateReaction(reaction, path = "$") {
  const keys = [
    "project_id",
    "paper_id",
    "reaction_id",
    "schema_version",
    "version",
    "entry_label",
    "scheme_label",
    "template_ref",
    "legacy",
    "description",
    "reactants",
    "reagents",
    "products",
    "conditions",
    "outcomes",
    "evidence",
    "source_crops",
    "auto_flags",
    "checks",
    "status",
    "last_decision",
    "updated_at"
  ];
  rejectUnknownKeys(reaction, keys, path, keys, "Reaction");
  validateId(reaction.project_id, `${path}.project_id`);
  validateId(reaction.paper_id, `${path}.paper_id`);
  validateReactionId(reaction.reaction_id, reaction, `${path}.reaction_id`);
  if (reaction.schema_version !== SCHEMA_VERSION) {
    fail("invalid_schema_version", `schema_version must be "${SCHEMA_VERSION}"`, `${path}.schema_version`);
  }
  expectInteger(reaction.version, `${path}.version`, "Reaction.version", 1);
  expectString(reaction.entry_label, `${path}.entry_label`, "Reaction.entry_label");
  expectNullable(reaction.scheme_label, `${path}.scheme_label`, expectString, "Reaction.scheme_label");
  expectNullable(reaction.template_ref, `${path}.template_ref`, validateId, "Reaction.template_ref");
  if (reaction.legacy !== null) validateLegacy(reaction.legacy, `${path}.legacy`);
  validateField(reaction.description, expectString, `${path}.description`);
  for (const listName of ["reactants", "reagents", "products"]) {
    expectArray(reaction[listName], `${path}.${listName}`, `Reaction.${listName}`);
    reaction[listName].forEach((participant, index) => validateParticipant(participant, `${path}.${listName}[${index}]`));
  }
  const participants = [...reaction.reactants, ...reaction.reagents, ...reaction.products];
  assertUnique(participants.map((participant) => participant.participant_id), "participant_id", `${path}`);
  validateConditions(reaction.conditions, `${path}.conditions`);
  expectArray(reaction.outcomes, `${path}.outcomes`, "Reaction.outcomes");
  reaction.outcomes.forEach((outcome, index) => validateOutcome(outcome, `${path}.outcomes[${index}]`));
  assertUnique(reaction.outcomes.map((outcome) => outcome.outcome_id), "outcome_id", `${path}.outcomes`);
  expectArray(reaction.evidence, `${path}.evidence`, "Reaction.evidence");
  reaction.evidence.forEach((evidence, index) => validateEvidence(evidence, `${path}.evidence[${index}]`));
  const evidenceIds = new Set(reaction.evidence.map((evidence) => evidence.evidence_id));
  assertUnique([...evidenceIds], "evidence_id", `${path}.evidence`);
  expectArray(reaction.source_crops, `${path}.source_crops`, "Reaction.source_crops");
  reaction.source_crops.forEach((crop, index) => {
    validateSourceCrop(crop, `${path}.source_crops[${index}]`);
    if (!evidenceIds.has(crop.evidence_id)) {
      fail("unknown_reference", `source crop ${crop.crop_id} references unknown evidence ${crop.evidence_id}`, `${path}.source_crops[${index}].evidence_id`);
    }
  });
  assertUnique(reaction.source_crops.map((crop) => crop.crop_id), "crop_id", `${path}.source_crops`);
  expectArray(reaction.auto_flags, `${path}.auto_flags`, "Reaction.auto_flags");
  reaction.auto_flags.forEach((flag, index) => validateAutoFlag(flag, `${path}.auto_flags[${index}]`));
  validateChecks(reaction.checks, `${path}.checks`);
  expectEnum(reaction.status, STATUS, `${path}.status`, "Reaction.status");
  if (reaction.last_decision !== null) validateLastDecision(reaction.last_decision, `${path}.last_decision`);
  validateISOTime(reaction.updated_at, `${path}.updated_at`);
  const referenced = collectReactionEvidenceIds(reaction);
  for (const id of referenced) {
    if (!evidenceIds.has(id)) fail("unknown_reference", `referenced evidence ${id} is not present in reaction.evidence`, path);
  }
  const productIds = new Set(reaction.products.map((participant) => participant.participant_id));
  reaction.outcomes.forEach((outcome, index) => {
    if (outcome.product_id !== null && !productIds.has(outcome.product_id)) {
      fail("unknown_reference", `outcome ${outcome.outcome_id} references unknown product ${outcome.product_id}`, `${path}.outcomes[${index}].product_id`);
    }
  });
  return reaction;
}
__name(validateReaction, "validateReaction");
function validateProposal(proposal, path = "$") {
  const keys = ["proposal_id", "baseline_sha256", "candidate"];
  rejectUnknownKeys(proposal, keys, path, keys, "Proposal");
  validateId(proposal.proposal_id, `${path}.proposal_id`);
  validateSha256(proposal.baseline_sha256, `${path}.baseline_sha256`);
  validateReaction(proposal.candidate, `${path}.candidate`);
  return proposal;
}
__name(validateProposal, "validateProposal");
function validateReactionFile(file, path = "$") {
  const keys = ["project_id", "paper_id", "schema_version", "seq", "reactions", "proposals"];
  rejectUnknownKeys(file, keys, path, keys, "ReactionFile");
  validateId(file.project_id, `${path}.project_id`);
  validateId(file.paper_id, `${path}.paper_id`);
  if (file.schema_version !== SCHEMA_VERSION) {
    fail("invalid_schema_version", `schema_version must be "${SCHEMA_VERSION}"`, `${path}.schema_version`);
  }
  expectInteger(file.seq, `${path}.seq`, "ReactionFile.seq", 1);
  expectArray(file.reactions, `${path}.reactions`, "ReactionFile.reactions");
  file.reactions.forEach((reaction, index) => {
    validateReaction(reaction, `${path}.reactions[${index}]`);
    if (reaction.project_id !== file.project_id || reaction.paper_id !== file.paper_id) {
      fail("unknown_reference", "reaction project/paper does not match its ReactionFile", `${path}.reactions[${index}]`);
    }
  });
  assertUnique(file.reactions.map((reaction) => reaction.reaction_id), "reaction_id", `${path}.reactions`);
  expectArray(file.proposals, `${path}.proposals`, "ReactionFile.proposals");
  file.proposals.forEach((proposal, index) => {
    validateProposal(proposal, `${path}.proposals[${index}]`);
    if (proposal.candidate.project_id !== file.project_id || proposal.candidate.paper_id !== file.paper_id) {
      fail("unknown_reference", "proposal candidate does not match its ReactionFile", `${path}.proposals[${index}]`);
    }
  });
  assertUnique(file.proposals.map((proposal) => proposal.proposal_id), "proposal_id", `${path}.proposals`);
  return file;
}
__name(validateReactionFile, "validateReactionFile");
function validateActor(actor, path = "$") {
  const keys = ["actor_id", "display_name"];
  rejectUnknownKeys(actor, keys, path, keys, "Actor");
  validateId(actor.actor_id, `${path}.actor_id`);
  expectNonEmptyString(actor.display_name, `${path}.display_name`, "Actor.display_name");
  return actor;
}
__name(validateActor, "validateActor");
function validateEdit(edit, path = "$") {
  expectObject(edit, path, "Edit");
  const kind = edit.kind;
  if (!EDIT_KINDS.includes(kind)) fail("invalid_enum", `unknown Edit kind ${JSON.stringify(kind)}`, `${path}.kind`);
  switch (kind) {
    case "description":
      rejectUnknownKeys(edit, ["kind", "value"], path, ["kind", "value"], "description edit");
      validateField(edit.value, expectString, `${path}.value`);
      break;
    case "conditions":
      rejectUnknownKeys(edit, ["kind", "value"], path, ["kind", "value"], "conditions edit");
      validateConditions(edit.value, `${path}.value`);
      break;
    case "outcomes":
      rejectUnknownKeys(edit, ["kind", "value"], path, ["kind", "value"], "outcomes edit");
      expectArray(edit.value, `${path}.value`, "outcomes edit value");
      edit.value.forEach((outcome, index) => validateOutcome(outcome, `${path}.value[${index}]`));
      break;
    case "participants":
      rejectUnknownKeys(edit, ["kind", "reactants", "reagents", "products"], path, ["kind", "reactants", "reagents", "products"], "participants edit");
      for (const key of ["reactants", "reagents", "products"]) {
        expectArray(edit[key], `${path}.${key}`, `participants edit ${key}`);
        edit[key].forEach((participant, index) => validateParticipant(participant, `${path}.${key}[${index}]`));
      }
      break;
    case "structure":
      rejectUnknownKeys(edit, ["kind", "participant_id", "value"], path, ["kind", "participant_id", "value"], "structure edit");
      validateId(edit.participant_id, `${path}.participant_id`);
      validateField(edit.value, validateMol, `${path}.value`);
      break;
    case "pose":
      rejectUnknownKeys(edit, ["kind", "participant_id", "value"], path, ["kind", "participant_id", "value"], "pose edit");
      validateId(edit.participant_id, `${path}.participant_id`);
      validateDepiction(edit.value, `${path}.value`);
      break;
    case "checks":
      rejectUnknownKeys(edit, ["kind", "value"], path, ["kind", "value"], "checks edit");
      validateChecks(edit.value, `${path}.value`);
      break;
    default:
      fail("invalid_enum", "unreachable", `${path}.kind`);
  }
  return edit;
}
__name(validateEdit, "validateEdit");
function validateOperation(operation, path = "$") {
  expectObject(operation, path, "Operation");
  const kind = operation.kind;
  if (!OPERATION_KINDS.includes(kind)) {
    fail("invalid_enum", `unknown Operation kind ${JSON.stringify(kind)}`, `${path}.kind`);
  }
  switch (kind) {
    case "edit": {
      rejectUnknownKeys(operation, ["kind", "changes", "note"], path, ["kind", "changes", "note"], "edit operation");
      expectArray(operation.changes, `${path}.changes`, "edit changes");
      if (operation.changes.length === 0) {
        fail("invalid_operation", "an edit operation needs at least one change", `${path}.changes`);
      }
      operation.changes.forEach((edit, index) => validateEdit(edit, `${path}.changes[${index}]`));
      expectNullable(operation.note, `${path}.note`, expectString, "edit note");
      break;
    }
    case "verify":
      rejectUnknownKeys(operation, ["kind", "checks"], path, ["kind", "checks"], "verify operation");
      validateChecks(operation.checks, `${path}.checks`);
      for (const key of CHECK_KEYS) {
        if (operation.checks[key].result === "unchecked") {
          fail("invalid_operation", `verify requires all four checks to be addressed (${key} is unchecked)`, `${path}.checks.${key}`);
        }
      }
      break;
    case "flag":
      rejectUnknownKeys(operation, ["kind", "tag", "note"], path, ["kind", "tag", "note"], "flag operation");
      expectEnum(operation.tag, DECISION_TAGS, `${path}.tag`, "flag tag");
      expectNullable(operation.note, `${path}.note`, expectString, "flag note");
      break;
    case "reject":
      rejectUnknownKeys(operation, ["kind", "tag", "note"], path, ["kind", "tag", "note"], "reject operation");
      expectEnum(operation.tag, DECISION_TAGS, `${path}.tag`, "reject tag");
      if (typeof operation.note !== "string" || operation.note.trim().length === 0) {
        fail("invalid_operation", "a reject operation requires a non-empty note", `${path}.note`);
      }
      break;
    case "undo":
      rejectUnknownKeys(operation, ["kind", "target_event_id"], path, ["kind", "target_event_id"], "undo operation");
      validateId(operation.target_event_id, `${path}.target_event_id`);
      break;
    case "adopt_proposal":
      rejectUnknownKeys(operation, ["kind", "proposal_id"], path, ["kind", "proposal_id"], "adopt_proposal operation");
      validateId(operation.proposal_id, `${path}.proposal_id`);
      break;
    case "set_template":
      rejectUnknownKeys(
        operation,
        ["kind", "participant_id", "crop_id", "scope_label"],
        path,
        ["kind", "participant_id", "crop_id", "scope_label"],
        "set_template operation"
      );
      validateId(operation.participant_id, `${path}.participant_id`);
      validateId(operation.crop_id, `${path}.crop_id`);
      expectNonEmptyString(operation.scope_label, `${path}.scope_label`, "set_template.scope_label");
      break;
    default:
      fail("invalid_enum", "unreachable", `${path}.kind`);
  }
  return operation;
}
__name(validateOperation, "validateOperation");
function validateClaim(claim, path = "$") {
  const keys = ["project_id", "paper_id", "claim_id", "actor_id", "expires_at"];
  rejectUnknownKeys(claim, keys, path, keys, "Claim");
  validateId(claim.project_id, `${path}.project_id`);
  validateId(claim.paper_id, `${path}.paper_id`);
  validateId(claim.claim_id, `${path}.claim_id`);
  validateId(claim.actor_id, `${path}.actor_id`);
  validateISOTime(claim.expires_at, `${path}.expires_at`);
  return claim;
}
__name(validateClaim, "validateClaim");
function validateReviewCommand(command, path = "$") {
  const keys = [
    "project_id",
    "paper_id",
    "reaction_id",
    "client_op_id",
    "claim_id",
    "expected_version",
    "operation"
  ];
  rejectUnknownKeys(command, keys, path, keys, "ReviewCommand");
  validateId(command.project_id, `${path}.project_id`);
  validateId(command.paper_id, `${path}.paper_id`);
  validateReactionId(command.reaction_id, command, `${path}.reaction_id`);
  expectNonEmptyString(command.client_op_id, `${path}.client_op_id`, "ReviewCommand.client_op_id");
  validateId(command.client_op_id, `${path}.client_op_id`);
  if (typeof command.claim_id !== "string" || command.claim_id.length === 0) {
    fail("claim_required", "a ReviewCommand must carry a non-empty claim_id", `${path}.claim_id`);
  }
  validateId(command.claim_id, `${path}.claim_id`);
  expectInteger(command.expected_version, `${path}.expected_version`, "ReviewCommand.expected_version", 1);
  validateOperation(command.operation, `${path}.operation`);
  return command;
}
__name(validateReviewCommand, "validateReviewCommand");
var EXPECTED_STATUS_BY_OPERATION = Object.freeze({ verify: "verified", flag: "flagged", reject: "rejected" });
function validateReviewEvent(event, path = "$") {
  const keys = [
    "project_id",
    "paper_id",
    "reaction_id",
    "event_id",
    "client_op_id",
    "actor",
    "created_at",
    "base_version",
    "next_version",
    "baseline_sha256",
    "operation",
    "before",
    "after",
    "template_added"
  ];
  rejectUnknownKeys(event, keys, path, keys, "ReviewEvent");
  validateId(event.project_id, `${path}.project_id`);
  validateId(event.paper_id, `${path}.paper_id`);
  validateReactionId(event.reaction_id, event, `${path}.reaction_id`);
  validateId(event.event_id, `${path}.event_id`);
  expectNonEmptyString(event.client_op_id, `${path}.client_op_id`, "ReviewEvent.client_op_id");
  validateId(event.client_op_id, `${path}.client_op_id`);
  validateActor(event.actor, `${path}.actor`);
  validateISOTime(event.created_at, `${path}.created_at`);
  expectInteger(event.base_version, `${path}.base_version`, "ReviewEvent.base_version", 1);
  expectInteger(event.next_version, `${path}.next_version`, "ReviewEvent.next_version", 1);
  if (event.next_version !== event.base_version + 1) {
    fail("version_conflict", `next_version must be base_version + 1 (got ${event.base_version} -> ${event.next_version})`, `${path}.next_version`);
  }
  expectNullable(event.baseline_sha256, `${path}.baseline_sha256`, validateSha256, "ReviewEvent.baseline_sha256");
  validateOperation(event.operation, `${path}.operation`);
  validateReaction(event.before, `${path}.before`);
  validateReaction(event.after, `${path}.after`);
  expectNullable(event.template_added, `${path}.template_added`, validateTemplate, "ReviewEvent.template_added");
  for (const side of ["before", "after"]) {
    const reaction = event[side];
    if (reaction.reaction_id !== event.reaction_id) {
      fail("version_conflict", `${side}.reaction_id does not match the event`, `${path}.${side}.reaction_id`);
    }
    if (reaction.project_id !== event.project_id || reaction.paper_id !== event.paper_id) {
      fail("version_conflict", `${side} project/paper does not match the event`, `${path}.${side}`);
    }
  }
  if (event.before.version !== event.base_version) {
    fail("version_conflict", "before.version must equal base_version", `${path}.before.version`);
  }
  if (event.after.version !== event.next_version) {
    fail("version_conflict", "after.version must equal next_version", `${path}.after.version`);
  }
  const expectedStatus = EXPECTED_STATUS_BY_OPERATION[event.operation.kind];
  if (expectedStatus && event.after.status !== expectedStatus) {
    fail("invalid_event", `operation "${event.operation.kind}" must leave status "${expectedStatus}"`, `${path}.after.status`);
  }
  return event;
}
__name(validateReviewEvent, "validateReviewEvent");
function validateBaselineImport(record, path = "$") {
  const keys = ["import_id", "package_sha256", "paper", "candidates"];
  rejectUnknownKeys(record, keys, path, keys, "BaselineImport");
  validateId(record.import_id, `${path}.import_id`);
  validateSha256(record.package_sha256, `${path}.package_sha256`);
  validatePaper(record.paper, `${path}.paper`);
  expectArray(record.candidates, `${path}.candidates`, "BaselineImport.candidates");
  record.candidates.forEach((candidate, index) => {
    validateReaction(candidate, `${path}.candidates[${index}]`);
    if (candidate.project_id !== record.paper.project_id || candidate.paper_id !== record.paper.paper_id) {
      fail("unknown_reference", "candidate does not belong to the imported paper", `${path}.candidates[${index}]`);
    }
  });
  assertUnique(record.candidates.map((candidate) => candidate.reaction_id), "candidate reaction_id", `${path}.candidates`);
  return record;
}
__name(validateBaselineImport, "validateBaselineImport");
function validatePatch(patch, path = "$") {
  const keys = [
    "project_id",
    "paper_id",
    "schema_version",
    "patch_id",
    "publication_id",
    "paper_snapshot_sha256",
    "exported_at",
    "events"
  ];
  rejectUnknownKeys(patch, keys, path, keys, "Patch");
  validateId(patch.project_id, `${path}.project_id`);
  validateId(patch.paper_id, `${path}.paper_id`);
  if (patch.schema_version !== SCHEMA_VERSION) {
    fail("invalid_schema_version", `schema_version must be "${SCHEMA_VERSION}"`, `${path}.schema_version`);
  }
  validateId(patch.patch_id, `${path}.patch_id`);
  validateId(patch.publication_id, `${path}.publication_id`);
  validateSha256(patch.paper_snapshot_sha256, `${path}.paper_snapshot_sha256`);
  validateISOTime(patch.exported_at, `${path}.exported_at`);
  expectArray(patch.events, `${path}.events`, "Patch.events");
  if (patch.events.length === 0) fail("invalid_patch", "a Patch must carry at least one event", `${path}.events`);
  patch.events.forEach((event, index) => {
    validateReviewEvent(event, `${path}.events[${index}]`);
    if (event.project_id !== patch.project_id || event.paper_id !== patch.paper_id) {
      fail("version_conflict", "event project/paper does not match the patch", `${path}.events[${index}]`);
    }
  });
  assertUnique(patch.events.map((event) => event.event_id), "patch event_id", `${path}.events`);
  return patch;
}
__name(validatePatch, "validatePatch");
function validatePatchSequence(patch, snapshotVersion, path = "$") {
  validatePatch(patch, path);
  expectInteger(snapshotVersion, "$snapshotVersion", "snapshotVersion", 1);
  patch.events.forEach((event, index) => {
    const expectedBase = index === 0 ? snapshotVersion : patch.events[index - 1].next_version;
    if (event.base_version !== expectedBase) {
      fail(
        "patch_conflict",
        `event ${event.event_id} has base_version ${event.base_version} but the replay chain expects ${expectedBase}`,
        `${path}.events[${index}].base_version`
      );
    }
  });
  return patch;
}
__name(validatePatchSequence, "validatePatchSequence");
function validatePatchResult(result, path = "$") {
  const keys = ["patch_id", "committed_event_ids", "duplicate_event_ids", "seq"];
  rejectUnknownKeys(result, keys, path, keys, "PatchResult");
  validateId(result.patch_id, `${path}.patch_id`);
  for (const key of ["committed_event_ids", "duplicate_event_ids"]) {
    expectArray(result[key], `${path}.${key}`, `PatchResult.${key}`);
    result[key].forEach((id, index) => validateId(id, `${path}.${key}[${index}]`));
  }
  expectInteger(result.seq, `${path}.seq`, "PatchResult.seq", 1);
  return result;
}
__name(validatePatchResult, "validatePatchResult");
function validateJournalPayload(body, path = "$") {
  expectObject(body, path, "JournalPayload");
  const kind = body.kind;
  if (kind === "ingest") {
    rejectUnknownKeys(body, ["kind", "payload"], path, ["kind", "payload"], "ingest payload");
    validateBaselineImport(body.payload, `${path}.payload`);
  } else if (kind === "review") {
    rejectUnknownKeys(body, ["kind", "payload"], path, ["kind", "payload"], "review payload");
    validateReviewEvent(body.payload, `${path}.payload`);
  } else if (kind === "apply_patch") {
    rejectUnknownKeys(body, ["kind", "patch_id", "events"], path, ["kind", "patch_id", "events"], "apply_patch payload");
    validateId(body.patch_id, `${path}.patch_id`);
    expectArray(body.events, `${path}.events`, "apply_patch events");
    if (body.events.length === 0) fail("invalid_journal_line", "apply_patch needs at least one event", `${path}.events`);
    body.events.forEach((event, index) => validateReviewEvent(event, `${path}.events[${index}]`));
  } else {
    fail("invalid_enum", `unknown JournalPayload kind ${JSON.stringify(kind)}`, `${path}.kind`);
  }
  return body;
}
__name(validateJournalPayload, "validateJournalPayload");
function validateJournalLine(line, options = {}) {
  const { verifyHash = true } = options;
  const keys = [
    "project_id",
    "paper_id",
    "schema_version",
    "seq",
    "previous_sha256",
    "line_sha256",
    "created_at",
    "body"
  ];
  rejectUnknownKeys(line, keys, "$", keys, "JournalLine");
  validateId(line.project_id, "$.project_id");
  validateId(line.paper_id, "$.paper_id");
  if (line.schema_version !== SCHEMA_VERSION) {
    fail("invalid_schema_version", `schema_version must be "${SCHEMA_VERSION}"`, "$.schema_version");
  }
  expectInteger(line.seq, "$.seq", "JournalLine.seq", 1);
  expectNullable(line.previous_sha256, "$.previous_sha256", validateSha256, "JournalLine.previous_sha256");
  validateSha256(line.line_sha256, "$.line_sha256");
  validateISOTime(line.created_at, "$.created_at");
  validateJournalPayload(line.body, "$.body");
  if (line.seq === 1 && line.previous_sha256 !== null) {
    fail("journal_chain_broken", "the first journal line must have previous_sha256 === null", "$.previous_sha256");
  }
  if (line.seq > 1 && line.previous_sha256 === null) {
    fail("journal_chain_broken", "only the first journal line may have previous_sha256 === null", "$.previous_sha256");
  }
  if (verifyHash) {
    const expected = journalLineHash(line);
    if (expected !== line.line_sha256) {
      fail("journal_hash_mismatch", `line_sha256 is ${line.line_sha256} but the canonical digest is ${expected}`, "$.line_sha256");
    }
  }
  return line;
}
__name(validateJournalLine, "validateJournalLine");
function validateJournalChain(lines, options = {}) {
  expectArray(lines, "$", "journal chain");
  if (lines.length === 0) fail("journal_chain_broken", "journal chain must not be empty", "$");
  let previous = null;
  lines.forEach((line, index) => {
    validateJournalLine(line, options);
    if (index === 0) {
      if (line.seq === 1 && line.previous_sha256 !== null) {
        fail("journal_chain_broken", "first line of the chain must have previous_sha256 === null", `$[0].previous_sha256`);
      }
      if (line.seq !== 1 && line.previous_sha256 === null) {
        fail("journal_chain_broken", "a suffix chain after seq 1 must carry a previous hash", `$[${index}].previous_sha256`);
      }
    } else {
      if (line.seq !== lines[index - 1].seq + 1) {
        fail("journal_chain_broken", "journal seq must increase by exactly one", `$[${index}].seq`);
      }
      if (line.previous_sha256 !== previous.line_sha256) {
        fail(
          "journal_chain_broken",
          `previous_sha256 ${JSON.stringify(line.previous_sha256)} does not match the previous line_sha256 ${previous.line_sha256}`,
          `$[${index}].previous_sha256`
        );
      }
      if (line.project_id !== previous.project_id || line.paper_id !== previous.paper_id) {
        fail("journal_chain_broken", "one journal chain must stay inside a single paper", `$[${index}]`);
      }
    }
    previous = line;
  });
  return lines;
}
__name(validateJournalChain, "validateJournalChain");
function validateLiveEvent(event, path = "$") {
  const keys = ["project_id", "paper_id", "seq", "kind", "reaction_ids", "event_ids"];
  rejectUnknownKeys(event, keys, path, keys, "LiveEvent");
  validateId(event.project_id, `${path}.project_id`);
  validateId(event.paper_id, `${path}.paper_id`);
  expectInteger(event.seq, `${path}.seq`, "LiveEvent.seq", 1);
  expectEnum(event.kind, CONTRACT_ENUMS.live_event_kinds, `${path}.kind`, "LiveEvent.kind");
  for (const key of ["reaction_ids", "event_ids"]) {
    expectArray(event[key], `${path}.${key}`, `LiveEvent.${key}`);
    event[key].forEach((id, index) => validateId(id, `${path}.${key}[${index}]`));
  }
  return event;
}
__name(validateLiveEvent, "validateLiveEvent");
function validateRenderRequest(request, path = "$") {
  const keys = ["project_id", "paper_id", "structure", "alignment", "width", "height"];
  rejectUnknownKeys(request, keys, path, keys, "RenderRequest");
  validateId(request.project_id, `${path}.project_id`);
  validateId(request.paper_id, `${path}.paper_id`);
  validateMol(request.structure, `${path}.structure`);
  if (request.alignment !== null) {
    const alignmentKeys = ["template_id", "template_revision"];
    rejectUnknownKeys(request.alignment, alignmentKeys, `${path}.alignment`, alignmentKeys, "RenderRequest.alignment");
    validateId(request.alignment.template_id, `${path}.alignment.template_id`);
    expectInteger(request.alignment.template_revision, `${path}.alignment.template_revision`, "template_revision", 1);
  }
  expectInteger(request.width, `${path}.width`, "RenderRequest.width", 1);
  expectInteger(request.height, `${path}.height`, "RenderRequest.height", 1);
  return request;
}
__name(validateRenderRequest, "validateRenderRequest");
function validateRenderResult(result, path = "$") {
  const keys = ["svg", "depiction", "alignment", "matched_atoms"];
  rejectUnknownKeys(result, keys, path, keys, "RenderResult");
  expectNonEmptyString(result.svg, `${path}.svg`, "RenderResult.svg");
  validateDepiction(result.depiction, `${path}.depiction`);
  expectEnum(result.alignment, ALIGNMENT_RESULTS, `${path}.alignment`, "RenderResult.alignment");
  expectArray(result.matched_atoms, `${path}.matched_atoms`, "RenderResult.matched_atoms");
  result.matched_atoms.forEach((pair, index) => {
    if (!Array.isArray(pair) || pair.length !== 2) {
      fail("invalid_type", "matched_atoms entries must be [number, number] pairs", `${path}.matched_atoms[${index}]`);
    }
    pair.forEach((atom, atomIndex) => expectInteger(atom, `${path}.matched_atoms[${index}][${atomIndex}]`, "atom index", 0));
  });
  return result;
}
__name(validateRenderResult, "validateRenderResult");
function validateStructureCandidate(candidate, path = "$") {
  const keys = ["structure", "provider", "input_sha256", "confidence", "warnings"];
  rejectUnknownKeys(candidate, keys, path, keys, "StructureCandidate");
  validateMol(candidate.structure, `${path}.structure`);
  expectEnum(candidate.provider, MOL_PROVIDERS, `${path}.provider`, "StructureCandidate.provider");
  validateSha256(candidate.input_sha256, `${path}.input_sha256`);
  expectNullable(candidate.confidence, `${path}.confidence`, (value, at) => {
    const number = expectFiniteNumber(value, at, "StructureCandidate.confidence");
    if (number < 0 || number > 1) fail("invalid_number", "confidence must be within 0..1", at);
  }, "confidence");
  expectArray(candidate.warnings, `${path}.warnings`, "StructureCandidate.warnings");
  candidate.warnings.forEach((warning, index) => expectString(warning, `${path}.warnings[${index}]`, "warning"));
  return candidate;
}
__name(validateStructureCandidate, "validateStructureCandidate");
function validateSession(session, path = "$") {
  const keys = ["actor", "mode", "capabilities"];
  rejectUnknownKeys(session, keys, path, keys, "Session");
  validateActor(session.actor, `${path}.actor`);
  expectEnum(session.mode, SESSION_MODES, `${path}.mode`, "Session.mode");
  rejectUnknownKeys(session.capabilities, CAPABILITY_KEYS, `${path}.capabilities`, CAPABILITY_KEYS, "Session.capabilities");
  for (const key of CAPABILITY_KEYS) {
    expectBool(session.capabilities[key], `${path}.capabilities.${key}`, `capability ${key}`);
  }
  return session;
}
__name(validateSession, "validateSession");
var ERROR_KEYS = ["code", "message", "current_version", "claim_expires_at", "conflict_event_ids"];
function validateApiErrorBody(body, path = "$") {
  rejectUnknownKeys(body, ERROR_KEYS, path, ERROR_KEYS, "ApiErrorBody");
  expectEnum(body.code, Object.keys(ERROR_CODE_SET), `${path}.code`, "ApiErrorBody.code");
  expectString(body.message, `${path}.message`, "ApiErrorBody.message");
  expectNullable(body.current_version, `${path}.current_version`, (value, at) => expectInteger(value, at, "current_version", 1), "current_version");
  expectNullable(body.claim_expires_at, `${path}.claim_expires_at`, validateISOTime, "claim_expires_at");
  expectArray(body.conflict_event_ids, `${path}.conflict_event_ids`, "ApiErrorBody.conflict_event_ids");
  body.conflict_event_ids.forEach((id, index) => validateId(id, `${path}.conflict_event_ids[${index}]`));
  return body;
}
__name(validateApiErrorBody, "validateApiErrorBody");
var ERROR_CODE_SET = Object.freeze({
  version_conflict: true,
  claim_held: true,
  claim_expired: true,
  claim_required: true,
  not_found: true,
  invalid_payload: true,
  import_conflict: true,
  patch_conflict: true,
  unsupported: true,
  provider_unavailable: true
});
var API_ERROR_CODES = Object.freeze(Object.keys(ERROR_CODE_SET));
function validateApiFailure(failure, path = "$") {
  rejectUnknownKeys(failure, ["ok", "error"], path, ["ok", "error"], "ApiFailure");
  if (failure.ok !== false) fail("invalid_response", "ApiFailure.ok must be false", `${path}.ok`);
  validateApiErrorBody(failure.error, `${path}.error`);
  return failure;
}
__name(validateApiFailure, "validateApiFailure");
function validatePage(page, itemValidator = null, path = "$") {
  rejectUnknownKeys(page, ["items", "next_cursor"], path, ["items", "next_cursor"], "Page");
  expectArray(page.items, `${path}.items`, "Page.items");
  if (itemValidator) page.items.forEach((item, index) => itemValidator(item, `${path}.items[${index}]`));
  expectNullable(page.next_cursor, `${path}.next_cursor`, expectString, "Page.next_cursor");
  return page;
}
__name(validatePage, "validatePage");
function validateImportResult(result, path = "$") {
  const keys = ["import_id", "paper_id", "seq"];
  rejectUnknownKeys(result, keys, path, keys, "ImportResult");
  validateId(result.import_id, `${path}.import_id`);
  validateId(result.paper_id, `${path}.paper_id`);
  expectInteger(result.seq, `${path}.seq`, "ImportResult.seq", 1);
  return result;
}
__name(validateImportResult, "validateImportResult");
function validatePublishCommitPaper(paper, path = "$") {
  const keys = ["paper", "reactions", "seq", "paper_snapshot_sha256", "media_ids"];
  rejectUnknownKeys(paper, keys, path, keys, "PublishCommitPaper");
  validatePaper(paper.paper, `${path}.paper`);
  expectArray(paper.reactions, `${path}.reactions`, "PublishCommitPaper.reactions");
  paper.reactions.forEach((reaction, index) => validateReaction(reaction, `${path}.reactions[${index}]`));
  expectInteger(paper.seq, `${path}.seq`, "PublishCommitPaper.seq", 1);
  validateSha256(paper.paper_snapshot_sha256, `${path}.paper_snapshot_sha256`);
  expectArray(paper.media_ids, `${path}.media_ids`, "PublishCommitPaper.media_ids");
  paper.media_ids.forEach((id, index) => validateId(id, `${path}.media_ids[${index}]`));
  return paper;
}
__name(validatePublishCommitPaper, "validatePublishCommitPaper");
function validatePublishCommit(request, path = "$") {
  const keys = ["publication_id", "project", "papers"];
  rejectUnknownKeys(request, keys, path, keys, "PublishCommitRequest");
  validateId(request.publication_id, `${path}.publication_id`);
  validateProject(request.project, `${path}.project`);
  expectArray(request.papers, `${path}.papers`, "PublishCommitRequest.papers");
  request.papers.forEach((paper, index) => {
    validatePublishCommitPaper(paper, `${path}.papers[${index}]`);
    if (paper.paper.project_id !== request.project.project_id) {
      fail("unknown_reference", "published paper does not belong to the project", `${path}.papers[${index}].paper.project_id`);
    }
  });
  return request;
}
__name(validatePublishCommit, "validatePublishCommit");

// src/contracts.ts
var runtime = runtime_exports;
function isContractError(error3) {
  return typeof error3 === "object" && error3 !== null && "code" in error3 && "path" in error3 && typeof error3.code === "string";
}
__name(isContractError, "isContractError");
function digestJson(value) {
  return runtime.sha256Hex(runtime.canonicalJson(value));
}
__name(digestJson, "digestJson");
function sameJson(a, b) {
  return runtime.canonicalJson(a) === runtime.canonicalJson(b);
}
__name(sameJson, "sameJson");

// src/media.ts
var MEDIA_PREFIX = "media/";
function mediaKey(sha256) {
  return `${MEDIA_PREFIX}${sha256}`;
}
__name(mediaKey, "mediaKey");
async function putMedia(bucket, declaredSha256, body, contentType) {
  const bytes = new Uint8Array(body);
  const actual = runtime.sha256Hex(bytes);
  if (actual !== declaredSha256) {
    throw new ApiError(
      "invalid_payload",
      `uploaded bytes hash to ${actual}, not the ${declaredSha256} in the URL; upload rejected`
    );
  }
  await bucket.put(mediaKey(actual), body, {
    httpMetadata: { contentType: contentType === "" ? "application/octet-stream" : contentType },
    customMetadata: { sha256: actual }
  });
  return { sha256: actual, bytes: bytes.length };
}
__name(putMedia, "putMedia");
async function hasMedia(bucket, sha256) {
  return await bucket.head(mediaKey(sha256)) !== null;
}
__name(hasMedia, "hasMedia");
async function readMedia(bucket, sha256) {
  const object = await bucket.get(mediaKey(sha256));
  if (object === null) return null;
  return {
    bytes: await object.arrayBuffer(),
    contentType: object.httpMetadata?.contentType ?? "application/octet-stream"
  };
}
__name(readMedia, "readMedia");

// src/publications.ts
var MANIFEST_SCHEMA = "chemex-publication/1";
function manifestKey(publicationId) {
  return `publications/${publicationId}/manifest.json`;
}
__name(manifestKey, "manifestKey");
function aclKey(publicationId) {
  return `publications/${publicationId}/acl.json`;
}
__name(aclKey, "aclKey");
function projectIndexKey(projectId) {
  return `projects/${projectId}.json`;
}
__name(projectIndexKey, "projectIndexKey");
function contextPageRef(mediaId) {
  if (!mediaId.startsWith("page__")) return null;
  const match = /^page__(.+)__([1-9]\d*)$/.exec(mediaId);
  const sourceId = match?.[1];
  const page = Number(match?.[2]);
  if (match === null || sourceId === void 0 || !/^[A-Za-z0-9][A-Za-z0-9._%-]*$/.test(sourceId) || !Number.isSafeInteger(page)) {
    throw new ApiError("invalid_payload", "context page media_id must be page__<source_id>__<positive page>");
  }
  return { media_id: mediaId, source_id: sourceId, page };
}
__name(contextPageRef, "contextPageRef");
function stagedPagePrefix(publicationId, page) {
  return `publications/${publicationId}/pages/${page.source_id}/${page.page}/`;
}
__name(stagedPagePrefix, "stagedPagePrefix");
function stagedPageKey(publicationId, page, sha256) {
  return `${stagedPagePrefix(publicationId, page)}${sha256}.json`;
}
__name(stagedPageKey, "stagedPageKey");
async function stageContextPage(bucket, publicationId, page, sha256) {
  const entry = {
    ...page,
    sha256,
    content_type: "image/png"
  };
  await writeJson(bucket, stagedPageKey(publicationId, page, sha256), entry);
}
__name(stageContextPage, "stageContextPage");
async function readStagedContextPage(bucket, publicationId, page) {
  const candidates = /* @__PURE__ */ new Map();
  let cursor;
  do {
    const listing = await bucket.list({
      prefix: stagedPagePrefix(publicationId, page),
      ...cursor === void 0 ? {} : { cursor }
    });
    for (const object of listing.objects) {
      const entry = await readJson(bucket, object.key);
      if (entry !== null) candidates.set(entry.sha256, entry);
    }
    cursor = listing.truncated ? listing.cursor : void 0;
  } while (cursor !== void 0);
  if (candidates.size === 0) return null;
  if (candidates.size > 1) {
    throw new ApiError(
      "invalid_payload",
      `context page ${page.media_id} has multiple uploaded byte versions; the legacy upload protocol cannot disambiguate papers`
    );
  }
  return candidates.values().next().value;
}
__name(readStagedContextPage, "readStagedContextPage");
async function readJson(bucket, key) {
  const object = await bucket.get(key);
  if (object === null) return null;
  try {
    return JSON.parse(await object.text());
  } catch {
    return null;
  }
}
__name(readJson, "readJson");
async function writeJson(bucket, key, value) {
  await bucket.put(key, JSON.stringify(value), { httpMetadata: { contentType: "application/json" } });
}
__name(writeJson, "writeJson");
function readManifest(bucket, publicationId) {
  return readJson(bucket, manifestKey(publicationId));
}
__name(readManifest, "readManifest");
function readAcl(bucket, publicationId) {
  return readJson(bucket, aclKey(publicationId));
}
__name(readAcl, "readAcl");
async function readProjectIndex(bucket, projectId) {
  return readJson(bucket, projectIndexKey(projectId));
}
__name(readProjectIndex, "readProjectIndex");
async function listProjectIndexes(bucket) {
  const indexes = [];
  let cursor;
  do {
    const page = await bucket.list({ prefix: "projects/", ...cursor === void 0 ? {} : { cursor } });
    for (const object of page.objects) {
      if (!object.key.endsWith(".json")) continue;
      const index = await readJson(bucket, object.key);
      if (index !== null) indexes.push(index);
    }
    cursor = page.truncated ? page.cursor : void 0;
  } while (cursor !== void 0);
  return indexes.sort((left, right) => left.project_id.localeCompare(right.project_id));
}
__name(listProjectIndexes, "listProjectIndexes");
function referencedMedia(paper, reactions) {
  const referenced = /* @__PURE__ */ new Map();
  const add = /* @__PURE__ */ __name((mediaId, sha256, where) => {
    if (mediaId === null) return;
    if (sha256 === null) {
      throw new ApiError("invalid_payload", `${where} has a media_id but no sha256, so it cannot be published`);
    }
    const known = referenced.get(mediaId);
    if (known !== void 0 && known !== sha256) {
      throw new ApiError("invalid_payload", `media_id ${JSON.stringify(mediaId)} maps to two different digests`);
    }
    referenced.set(mediaId, sha256);
  }, "add");
  for (const source of paper.sources) add(source.media_id, source.sha256, `source ${source.source_id}`);
  for (const reaction of reactions) {
    for (const crop of reaction.source_crops) add(crop.media_id, crop.sha256, `source_crop ${crop.crop_id}`);
  }
  return referenced;
}
__name(referencedMedia, "referencedMedia");
function expectedContextPages(paper, reactions) {
  const wanted = /* @__PURE__ */ new Map();
  const add = /* @__PURE__ */ __name((sourceId, page) => {
    if (sourceId === null || page === null || !Number.isInteger(page) || page < 1) return;
    const mediaId = `page__${sourceId}__${page}`;
    wanted.set(`${sourceId}\0${page}`, { media_id: mediaId, source_id: sourceId, page });
  }, "add");
  for (const reaction of reactions) {
    for (const crop of reaction.source_crops) add(crop.source_id, crop.page);
    for (const evidence of reaction.evidence) {
      if (evidence.anchor?.kind === "page") add(evidence.source_id, evidence.anchor.page);
    }
  }
  const sourceIds = new Set(paper.sources.map((source) => source.source_id));
  return [...wanted.values()].filter((page) => sourceIds.has(page.source_id)).sort(
    (left, right) => left.media_id.localeCompare(right.media_id)
  );
}
__name(expectedContextPages, "expectedContextPages");
async function commitPublication(env2, body, identity, options = {}) {
  let request;
  try {
    request = runtime.validatePublishCommit(body);
  } catch (error3) {
    if (isContractError(error3)) throw new ApiError("invalid_payload", error3.message);
    throw error3;
  }
  const known = await readManifest(env2.MEDIA, request.publication_id);
  if (known !== null) {
    const samePapers = JSON.stringify(known.papers.map((paper) => [paper.paper_id, paper.paper_snapshot_sha256])) === JSON.stringify(request.papers.map((paper) => [paper.paper.paper_id, paper.paper_snapshot_sha256]));
    if (!samePapers) {
      throw new ApiError("version_conflict", "this publication id is already committed with a different snapshot");
    }
    await ensureProjectIndex(env2.MEDIA, known);
    return { publication_id: known.publication_id, committed_at: known.committed_at };
  }
  const entries = [];
  for (const committedPaper of request.papers) {
    const expected = digestJson(committedPaper.paper);
    if (committedPaper.paper_snapshot_sha256 !== expected) {
      throw new ApiError(
        "invalid_payload",
        `papers[${committedPaper.paper.paper_id}].paper_snapshot_sha256 does not match sha256(canonicalJson(paper)): ${expected}`
      );
    }
    const referenced = referencedMedia(committedPaper.paper, committedPaper.reactions);
    const declared = /* @__PURE__ */ new Set();
    for (const mediaId of committedPaper.media_ids) {
      if (declared.has(mediaId)) {
        throw new ApiError("invalid_payload", `media_id ${JSON.stringify(mediaId)} is declared twice`);
      }
      declared.add(mediaId);
      const sha256 = referenced.get(mediaId);
      if (sha256 === void 0) {
        throw new ApiError("invalid_payload", `media_id ${JSON.stringify(mediaId)} is not referenced by the paper snapshot`);
      }
      if (!await hasMedia(env2.MEDIA, sha256)) {
        throw new ApiError(
          "invalid_payload",
          `asset media/${sha256} for media_id ${JSON.stringify(mediaId)} has not been uploaded; commit refused`
        );
      }
    }
    for (const mediaId of referenced.keys()) {
      if (!declared.has(mediaId)) {
        throw new ApiError("invalid_payload", `referenced media_id ${JSON.stringify(mediaId)} is missing from media_ids`);
      }
    }
    const pages = [];
    for (const expectedPage of expectedContextPages(committedPaper.paper, committedPaper.reactions)) {
      const staged = await readStagedContextPage(env2.MEDIA, request.publication_id, expectedPage);
      if (staged === null) continue;
      if (staged.media_id !== expectedPage.media_id || !await hasMedia(env2.MEDIA, staged.sha256)) {
        throw new ApiError("invalid_payload", `context page ${expectedPage.media_id} has no verified uploaded bytes`);
      }
      pages.push(staged);
    }
    entries.push({
      paper_id: committedPaper.paper.paper_id,
      paper_snapshot_sha256: committedPaper.paper_snapshot_sha256,
      snapshot_seq: committedPaper.seq,
      media: [...referenced.entries()].map(([media_id, sha256]) => ({ media_id, sha256 })),
      pages
    });
  }
  for (const committedPaper of request.papers) {
    await seedPaper(
      env2,
      {
        publication_id: request.publication_id,
        project_id: committedPaper.paper.project_id,
        paper_id: committedPaper.paper.paper_id
      },
      {
        snapshot_sha256: committedPaper.paper_snapshot_sha256,
        snapshot_seq: committedPaper.seq,
        paper: committedPaper.paper,
        reactions: committedPaper.reactions,
        proposals: []
      }
    );
  }
  const now = options.now ?? (() => /* @__PURE__ */ new Date());
  const manifest = {
    schema: MANIFEST_SCHEMA,
    publication_id: request.publication_id,
    project: request.project,
    papers: entries,
    committed_at: now().toISOString().replace(/\.\d{3}Z$/, "Z")
  };
  const acl = options.aclFor?.(identity) ?? {
    publishers: [identity.actor_id],
    reviewers: []
  };
  await writeJson(env2.MEDIA, manifestKey(request.publication_id), manifest);
  await writeJson(env2.MEDIA, aclKey(request.publication_id), acl);
  await ensureProjectIndex(env2.MEDIA, manifest);
  return { publication_id: manifest.publication_id, committed_at: manifest.committed_at };
}
__name(commitPublication, "commitPublication");
async function ensureProjectIndex(bucket, manifest) {
  const index = {
    project_id: manifest.project.project_id,
    publication_id: manifest.publication_id,
    committed_at: manifest.committed_at,
    title: manifest.project.title,
    description: manifest.project.description,
    papers: manifest.papers.map((paper) => ({
      paper_id: paper.paper_id,
      paper_snapshot_sha256: paper.paper_snapshot_sha256
    }))
  };
  await writeJson(bucket, projectIndexKey(index.project_id), index);
}
__name(ensureProjectIndex, "ensureProjectIndex");
async function resolveProject(bucket, projectId) {
  const index = await readProjectIndex(bucket, projectId);
  if (index === null) throw new ApiError("not_found", `project ${JSON.stringify(projectId)} is not published`);
  const manifest = await readManifest(bucket, index.publication_id);
  if (manifest === null) throw new ApiError("not_found", `publication ${JSON.stringify(index.publication_id)} is not committed`);
  return { index, manifest };
}
__name(resolveProject, "resolveProject");

// src/catalog.ts
function emptyCounts() {
  return { papers: 0, reactions: 0, pending: 0, verified: 0, flagged: 0, rejected: 0 };
}
__name(emptyCounts, "emptyCounts");
function addCounts(total, counts) {
  total.papers += counts.papers;
  total.reactions += counts.reactions;
  total.pending += counts.pending;
  total.verified += counts.verified;
  total.flagged += counts.flagged;
  total.rejected += counts.rejected;
}
__name(addCounts, "addCounts");
function refOf(index, paperId) {
  return { publication_id: index.publication_id, project_id: index.project_id, paper_id: paperId };
}
__name(refOf, "refOf");
async function projectCounts(env2, index) {
  const total = emptyCounts();
  for (const paper of index.papers) {
    addCounts(total, await paperSummary(env2, refOf(index, paper.paper_id)));
  }
  return total;
}
__name(projectCounts, "projectCounts");
async function listProjects(env2, url) {
  const query = readPageQuery(url);
  const indexes = await listProjectIndexes(env2.MEDIA);
  const items = [];
  for (const index of indexes) {
    const { manifest } = await resolveProject(env2.MEDIA, index.project_id);
    items.push({
      schema_version: "2.0.0",
      project_id: index.project_id,
      title: manifest.project.title,
      description: manifest.project.description,
      created_at: manifest.project.created_at,
      counts: await projectCounts(env2, index)
    });
  }
  return paginate(items, query);
}
__name(listProjects, "listProjects");
async function getProject(env2, projectId) {
  const { index, manifest } = await resolveProject(env2.MEDIA, projectId);
  return {
    schema_version: "2.0.0",
    project_id: index.project_id,
    title: manifest.project.title,
    description: manifest.project.description,
    created_at: manifest.project.created_at,
    counts: await projectCounts(env2, index)
  };
}
__name(getProject, "getProject");
async function getCollaboration(env2, projectId, actorId, now = () => /* @__PURE__ */ new Date()) {
  const { index, manifest } = await resolveProject(env2.MEDIA, projectId);
  const total = emptyCounts();
  const reviewers = /* @__PURE__ */ new Set();
  const papers = [];
  let seq = 0;
  for (const published of index.papers) {
    const paper = await paperCollaboration(env2, refOf(index, published.paper_id));
    addCounts(total, paper.counts);
    for (const reviewer of paper.reviewers) reviewers.add(reviewer);
    seq = Math.max(seq, paper.seq);
    const claim = paper.claim;
    papers.push({
      paper_id: paper.paper_id,
      title: paper.title,
      state: claim === null ? "free" : claim.actor_id === actorId ? "held_by_me" : "held_by_other",
      holder: claim === null ? null : { actor_id: claim.actor_id, display_name: claim.actor_id },
      expires_at: claim?.expires_at ?? null,
      pending: paper.counts.pending,
      verified: paper.counts.verified,
      total: paper.counts.reactions
    });
  }
  return {
    project: { ...total, project_id: projectId, title: manifest.project.title, reviewers: reviewers.size },
    papers,
    seq,
    generated_at: now().toISOString().replace(/\.\d{3}Z$/, "Z")
  };
}
__name(getCollaboration, "getCollaboration");
function matchesPaperQuery(paper, counts, url) {
  const needle = url.searchParams.get("query");
  if (needle !== null && needle !== "") {
    const lowered = needle.toLowerCase();
    if (!(paper.title ?? "").toLowerCase().includes(lowered) && !(paper.doi ?? "").toLowerCase().includes(lowered) && !paper.paper_id.toLowerCase().includes(lowered)) {
      return false;
    }
  }
  const year = url.searchParams.get("year");
  if (year !== null && year !== "") {
    if (paper.year !== Number(year)) return false;
  }
  const journal = url.searchParams.get("journal");
  if (journal !== null && journal !== "" && (paper.journal ?? "") !== journal) return false;
  const author = url.searchParams.get("corresponding_author");
  if (author !== null && author !== "" && !paper.corresponding_authors.includes(author)) return false;
  const status = url.searchParams.get("status");
  if (status !== null && status !== "" && (counts[status] ?? 0) === 0) {
    return false;
  }
  return true;
}
__name(matchesPaperQuery, "matchesPaperQuery");
async function listPapers(env2, projectId, url) {
  const query = readPageQuery(url);
  const { index } = await resolveProject(env2.MEDIA, projectId);
  const items = [];
  for (const published of index.papers) {
    const ref2 = refOf(index, published.paper_id);
    const snapshot = await paperSnapshot(env2, ref2);
    const counts = await paperSummary(env2, ref2);
    if (!matchesPaperQuery(snapshot.paper, counts, url)) continue;
    items.push({ ...snapshot.paper, counts });
  }
  return paginate(items, query);
}
__name(listPapers, "listPapers");
async function getPublishedPaper(env2, projectId, paperId) {
  const { index } = await resolveProject(env2.MEDIA, projectId);
  if (!index.papers.some((paper) => paper.paper_id === paperId)) {
    throw new ApiError("not_found", `paper ${JSON.stringify(paperId)} is not part of this publication`);
  }
  const ref2 = refOf(index, paperId);
  const snapshot = await paperSnapshot(env2, ref2);
  return { paper: snapshot.paper, counts: await paperSummary(env2, ref2), snapshot };
}
__name(getPublishedPaper, "getPublishedPaper");
function isAbnormal(reaction) {
  if (reaction.status === "flagged" || reaction.status === "rejected") return true;
  return reaction.auto_flags.some((flag) => flag.severity === "warning" || flag.severity === "error");
}
__name(isAbnormal, "isAbnormal");
async function listReactions(env2, projectId, paperId, url) {
  const query = readPageQuery(url);
  const { snapshot } = await getPublishedPaper(env2, projectId, paperId);
  let reactions = snapshot.reactions;
  const status = url.searchParams.get("status");
  if (status !== null && status !== "") reactions = reactions.filter((reaction) => reaction.status === status);
  if (url.searchParams.get("abnormal_only") === "true") reactions = reactions.filter(isAbnormal);
  const scopeLabel = url.searchParams.get("scope_label");
  if (scopeLabel !== null && scopeLabel !== "") {
    const labels = new Map(snapshot.paper.templates.map((template) => [template.template_id, template.scope_label]));
    reactions = reactions.filter(
      (reaction) => labels.get(reaction.template_ref ?? "") === scopeLabel
    );
  }
  return paginate(reactions, query);
}
__name(listReactions, "listReactions");
async function getPublishedReaction(env2, projectId, paperId, reactionId) {
  const { index } = await resolveProject(env2.MEDIA, projectId);
  const ref2 = refOf(index, paperId);
  const snapshot = await paperSnapshot(env2, ref2);
  const reaction = snapshot.reactions.find((candidate) => candidate.reaction_id === reactionId);
  if (reaction === void 0) {
    throw new ApiError("not_found", `reaction ${JSON.stringify(reactionId)} does not exist on this paper`);
  }
  const proposals = snapshot.proposals.filter((proposal) => proposal.candidate.reaction_id === reactionId);
  return { reaction, proposals, seq: snapshot.seq };
}
__name(getPublishedReaction, "getPublishedReaction");
async function exportPaperPatch(env2, projectId, paperId) {
  const { index } = await resolveProject(env2.MEDIA, projectId);
  if (!index.papers.some((paper) => paper.paper_id === paperId)) {
    throw new ApiError("not_found", `paper ${JSON.stringify(paperId)} is not part of this publication`);
  }
  return exportPatch(env2, refOf(index, paperId));
}
__name(exportPaperPatch, "exportPaperPatch");

// src/context.ts
function param(context2, name) {
  const value = context2.params[name];
  if (value === void 0) throw new Error(`route parameter ${name} is missing`);
  return value;
}
__name(param, "param");

// src/routes/catalog-routes.ts
async function sessionRoute(context2) {
  const { identity } = context2;
  const review = identity.roles.includes("reviewer") || identity.roles.includes("publisher");
  const publish = identity.roles.includes("publisher");
  const session = {
    actor: { actor_id: identity.actor_id, display_name: identity.display_name },
    mode: "cloud",
    capabilities: {
      workspace_write: false,
      review,
      native_clipboard: false,
      ocsr: true,
      export_patch: true,
      publish
    }
  };
  return okEnvelope(session);
}
__name(sessionRoute, "sessionRoute");
async function projectsRoute(context2) {
  return okEnvelope(await listProjects(context2.deps.env, context2.url));
}
__name(projectsRoute, "projectsRoute");
async function projectRoute(context2) {
  return okEnvelope(await getProject(context2.deps.env, param(context2, "project_id")));
}
__name(projectRoute, "projectRoute");
async function collaborationRoute(context2) {
  return okEnvelope(await getCollaboration(
    context2.deps.env,
    param(context2, "project_id"),
    context2.identity.actor_id,
    context2.deps.now ?? (() => /* @__PURE__ */ new Date())
  ));
}
__name(collaborationRoute, "collaborationRoute");
async function papersRoute(context2) {
  return okEnvelope(await listPapers(context2.deps.env, param(context2, "project_id"), context2.url));
}
__name(papersRoute, "papersRoute");
async function paperRoute(context2) {
  const { paper, counts } = await getPublishedPaper(
    context2.deps.env,
    param(context2, "project_id"),
    param(context2, "paper_id")
  );
  return okEnvelope({ ...paper, counts });
}
__name(paperRoute, "paperRoute");
async function reactionsRoute(context2) {
  return okEnvelope(
    await listReactions(context2.deps.env, param(context2, "project_id"), param(context2, "paper_id"), context2.url)
  );
}
__name(reactionsRoute, "reactionsRoute");
async function reactionRoute(context2) {
  const detail = await getPublishedReaction(
    context2.deps.env,
    param(context2, "project_id"),
    param(context2, "paper_id"),
    param(context2, "reaction_id")
  );
  return okEnvelope(detail);
}
__name(reactionRoute, "reactionRoute");
async function mediaRoute(context2) {
  const projectId = param(context2, "project_id");
  const paperId = param(context2, "paper_id");
  const mediaId = param(context2, "media_id");
  const { manifest } = await resolveProject(context2.deps.env.MEDIA, projectId);
  const published = manifest.papers.find((paper) => paper.paper_id === paperId);
  if (published === void 0) {
    throw new ApiError("not_found", `paper ${JSON.stringify(paperId)} is not part of this publication`);
  }
  const entry = published.media.find((media) => media.media_id === mediaId);
  if (entry === void 0) {
    throw new ApiError("not_found", `media ${JSON.stringify(mediaId)} is not published for this paper`);
  }
  const blob = await readMedia(context2.deps.env.MEDIA, entry.sha256);
  if (blob === null) {
    throw new ApiError("not_found", `published bytes for media ${JSON.stringify(mediaId)} are missing`);
  }
  return new Response(blob.bytes, {
    status: 200,
    headers: {
      "content-type": blob.contentType,
      "cache-control": "public, max-age=31536000, immutable",
      etag: `"sha256:${entry.sha256}"`
    }
  });
}
__name(mediaRoute, "mediaRoute");
async function sourcePageRoute(context2) {
  const projectId = param(context2, "project_id");
  const paperId = param(context2, "paper_id");
  const sourceId = param(context2, "source_id");
  const page = Number(param(context2, "page"));
  if (!Number.isSafeInteger(page) || page < 1) {
    throw new ApiError("invalid_payload", "context page number must be a positive integer");
  }
  const { manifest } = await resolveProject(context2.deps.env.MEDIA, projectId);
  const published = manifest.papers.find((candidate) => candidate.paper_id === paperId);
  const entry = published?.pages?.find((candidate) => candidate.source_id === sourceId && candidate.page === page);
  if (entry === void 0) {
    throw new ApiError("not_found", `context page ${sourceId}#${page} is not published for this paper`);
  }
  const blob = await readMedia(context2.deps.env.MEDIA, entry.sha256);
  if (blob === null) throw new ApiError("not_found", `published bytes for context page ${sourceId}#${page} are missing`);
  return new Response(blob.bytes, {
    status: 200,
    headers: {
      "content-type": entry.content_type,
      "cache-control": "public, max-age=31536000, immutable",
      etag: `"sha256:${entry.sha256}"`
    }
  });
}
__name(sourcePageRoute, "sourcePageRoute");
async function patchRoute(context2) {
  const patch = await exportPaperPatch(
    context2.deps.env,
    param(context2, "project_id"),
    param(context2, "paper_id")
  );
  return okEnvelope(patch);
}
__name(patchRoute, "patchRoute");

// src/routes/review-routes.ts
async function paperRef(context2) {
  const projectId = param(context2, "project_id");
  const paperId = param(context2, "paper_id");
  const { index } = await resolveProject(context2.deps.env.MEDIA, projectId);
  if (!index.papers.some((published) => published.paper_id === paperId)) {
    throw new ApiError("not_found", `paper ${JSON.stringify(paperId)} is not part of this publication`);
  }
  const acl = await readAcl(context2.deps.env.MEDIA, index.publication_id);
  requireRole(context2.identity, "reviewer", acl);
  return { publication_id: index.publication_id, project_id: projectId, paper_id: paperId };
}
__name(paperRef, "paperRef");
async function claimCreateRoute(context2) {
  const ref2 = await paperRef(context2);
  return okEnvelope(await acquireClaim(context2.deps.env, ref2, context2.identity.actor_id));
}
__name(claimCreateRoute, "claimCreateRoute");
async function claimRenewRoute(context2) {
  const ref2 = await paperRef(context2);
  return okEnvelope(await renewClaim(context2.deps.env, ref2, param(context2, "claim_id"), context2.identity.actor_id));
}
__name(claimRenewRoute, "claimRenewRoute");
async function claimReleaseRoute(context2) {
  const ref2 = await paperRef(context2);
  const expiresAt2 = context2.url.searchParams.get("expires_at");
  await releaseClaim(context2.deps.env, ref2, param(context2, "claim_id"), context2.identity.actor_id, expiresAt2);
  return new Response(null, { status: 204 });
}
__name(claimReleaseRoute, "claimReleaseRoute");
async function reviewRoute(context2) {
  const ref2 = await paperRef(context2);
  const body = await readJsonBody(context2.request, "ReviewCommand");
  for (const key of ["project_id", "paper_id", "reaction_id"]) {
    if (body[key] !== void 0 && body[key] !== context2.params[key]) {
      throw new ApiError("invalid_payload", `ReviewCommand.${key} does not match the request path`);
    }
  }
  const command = {
    ...body,
    project_id: context2.params.project_id,
    paper_id: context2.params.paper_id,
    reaction_id: context2.params.reaction_id
  };
  const ack = await submitReview(
    context2.deps.env,
    ref2,
    { actor_id: context2.identity.actor_id, display_name: context2.identity.display_name },
    command
  );
  return okEnvelope(ack);
}
__name(reviewRoute, "reviewRoute");
async function liveRoute(context2) {
  const upgrade = context2.request.headers.get("Upgrade") ?? context2.request.headers.get("upgrade");
  if (upgrade === null || upgrade.toLowerCase() !== "websocket") {
    throw new ApiError("invalid_payload", "GET live requires a WebSocket upgrade", { status: 426 });
  }
  const ref2 = await paperRef(context2);
  return forwardWebSocket(context2.deps.env, ref2, context2.request);
}
__name(liveRoute, "liveRoute");

// src/routes/publication-routes.ts
async function assetUploadRoute(context2) {
  requireRole(context2.identity, "publisher");
  const publicationId = param(context2, "publication_id");
  const declared = param(context2, "sha256");
  if (!/^[0-9a-f]{64}$/.test(declared)) {
    throw new ApiError("invalid_payload", "asset path segment must be a lowercase hex sha256 digest");
  }
  const body = await context2.request.arrayBuffer();
  if (body.byteLength === 0) {
    throw new ApiError("invalid_payload", "an asset upload must not be empty");
  }
  const contentType = context2.request.headers.get("content-type") ?? "application/octet-stream";
  const mediaId = context2.url.searchParams.get("media_id") ?? context2.request.headers.get("x-chemex-media-id");
  const page = mediaId === null ? null : contextPageRef(mediaId);
  if (page !== null) {
    const signature = [137, 80, 78, 71, 13, 10, 26, 10];
    const bytes = new Uint8Array(body);
    if (!signature.every((byte, index) => bytes[index] === byte)) {
      throw new ApiError("invalid_payload", "a mapped context page must contain PNG bytes");
    }
  }
  const uploaded = await putMedia(context2.deps.env.MEDIA, declared, body, contentType);
  if (page !== null) await stageContextPage(context2.deps.env.MEDIA, publicationId, page, uploaded.sha256);
  return okEnvelope({
    publication_id: publicationId,
    media_key: `media/${uploaded.sha256}`,
    sha256: uploaded.sha256,
    bytes: uploaded.bytes
  });
}
__name(assetUploadRoute, "assetUploadRoute");
async function commitRoute(context2) {
  requireRole(context2.identity, "publisher");
  const publicationId = param(context2, "publication_id");
  const body = await readJsonBody(context2.request, "PublishCommitRequest");
  if (body.publication_id !== publicationId) {
    throw new ApiError("invalid_payload", "PublishCommitRequest.publication_id does not match the request path");
  }
  const result = await commitPublication(
    context2.deps.env,
    body,
    { actor_id: context2.identity.actor_id, email: context2.identity.email },
    context2.deps.now === void 0 ? {} : { now: context2.deps.now }
  );
  const checked = result;
  runtime.validateISOTime(checked.committed_at, "$.committed_at");
  return okEnvelope(checked);
}
__name(commitRoute, "commitRoute");

// src/app.ts
var P = API_PREFIX;
var ROUTES = [
  { method: "GET", pattern: `${P}/session`, handler: sessionRoute },
  { method: "GET", pattern: `${P}/projects`, handler: projectsRoute },
  { method: "GET", pattern: `${P}/projects/:project_id`, handler: projectRoute },
  { method: "GET", pattern: `${P}/projects/:project_id/collaboration`, handler: collaborationRoute },
  { method: "GET", pattern: `${P}/projects/:project_id/papers`, handler: papersRoute },
  { method: "GET", pattern: `${P}/projects/:project_id/papers/:paper_id`, handler: paperRoute },
  { method: "GET", pattern: `${P}/projects/:project_id/papers/:paper_id/patch`, handler: patchRoute },
  { method: "GET", pattern: `${P}/projects/:project_id/papers/:paper_id/reactions`, handler: reactionsRoute },
  {
    method: "GET",
    pattern: `${P}/projects/:project_id/papers/:paper_id/reactions/:reaction_id`,
    handler: reactionRoute
  },
  { method: "GET", pattern: `${P}/projects/:project_id/papers/:paper_id/media/:media_id`, handler: mediaRoute },
  {
    method: "GET",
    pattern: `${P}/projects/:project_id/papers/:paper_id/sources/:source_id/pages/:page`,
    handler: sourcePageRoute
  },
  {
    method: "GET",
    pattern: `${P}/projects/:project_id/papers/:paper_id/reactions/:reaction_id/patch`,
    handler: patchRoute
  },
  { method: "POST", pattern: `${P}/projects/:project_id/papers/:paper_id/claim`, handler: claimCreateRoute },
  {
    method: "PATCH",
    pattern: `${P}/projects/:project_id/papers/:paper_id/claim/:claim_id`,
    handler: claimRenewRoute
  },
  {
    method: "DELETE",
    pattern: `${P}/projects/:project_id/papers/:paper_id/claim/:claim_id`,
    handler: claimReleaseRoute
  },
  {
    method: "POST",
    pattern: `${P}/projects/:project_id/papers/:paper_id/reactions/:reaction_id/review`,
    handler: reviewRoute
  },
  { method: "GET", pattern: `${P}/projects/:project_id/papers/:paper_id/live`, handler: liveRoute },
  { method: "POST", pattern: `${P}/publications/:publication_id/assets/:sha256`, handler: assetUploadRoute },
  { method: "POST", pattern: `${P}/publications/:publication_id/commit`, handler: commitRoute },
  { method: "POST", pattern: `${P}/chem/render`, handler: chemRoute("render") },
  { method: "POST", pattern: `${P}/chem/parse`, handler: chemRoute("parse") },
  { method: "POST", pattern: `${P}/chem/ocsr`, handler: chemRoute("ocsr") }
];
var isApiPath = /* @__PURE__ */ __name((pathname) => pathname === "/api" || pathname.startsWith("/api/"), "isApiPath");
function createApp(deps) {
  return /* @__PURE__ */ __name(async function fetchHandler(request) {
    const url = new URL(request.url);
    if (!isApiPath(url.pathname)) {
      return deps.env.ASSETS.fetch(request);
    }
    return withJsonErrors(async () => {
      if (url.pathname !== P && !url.pathname.startsWith(`${P}/`)) {
        throw new ApiError("not_found", `no API route for ${url.pathname}`);
      }
      const identity = await deps.authenticate(request);
      return dispatch(deps, request, url, identity);
    }).then((response) => {
      const contentType = response.headers.get("content-type") ?? "";
      if (contentType.includes("text/html")) {
        return failureResponse(
          new ApiError("provider_unavailable", "API handler produced an HTML response; refusing to serve it", {
            status: 502
          })
        );
      }
      return response;
    });
  }, "fetchHandler");
}
__name(createApp, "createApp");
async function dispatch(deps, request, url, identity) {
  let methodMismatch = false;
  for (const route of ROUTES) {
    const params = matchPath(route.pattern, url.pathname);
    if (params === null) continue;
    if (route.method !== request.method) {
      methodMismatch = true;
      continue;
    }
    const context2 = { request, url, params, identity, deps };
    return route.handler(context2);
  }
  if (methodMismatch) {
    throw new ApiError("invalid_payload", `${request.method} is not allowed for ${url.pathname}`, { status: 405 });
  }
  throw new ApiError("not_found", `no API route for ${request.method} ${url.pathname}`);
}
__name(dispatch, "dispatch");
function accessAuthenticator(env2) {
  const options = {
    teamDomain: env2.ACCESS_TEAM_DOMAIN,
    audience: env2.ACCESS_AUD,
    ...env2.CHEMEX_PUBLISHER_GROUP === void 0 ? {} : { publisherGroup: env2.CHEMEX_PUBLISHER_GROUP },
    ...env2.CHEMEX_REVIEWER_GROUP === void 0 ? {} : { reviewerGroup: env2.CHEMEX_REVIEWER_GROUP },
    ...env2.ACCESS_JWKS_URL === void 0 ? {} : { jwksUrl: env2.ACCESS_JWKS_URL }
  };
  const verifier = new AccessVerifier(options);
  return async (request) => {
    const token = accessToken(request);
    if (token === null) {
      throw new ApiError("invalid_payload", "an Access identity is required for /api/v2", { status: 401 });
    }
    return identityFromClaims(options, await verifier.verify(token));
  };
}
__name(accessAuthenticator, "accessAuthenticator");

// src/paper-review-object.ts
import { DurableObject } from "cloudflare:workers";

// src/do-handler.ts
async function handleDoRequest(state, request, options = {}) {
  const url = new URL(request.url);
  const claimParams = matchPath(DO_ROUTES.claimById, url.pathname);
  const reactionParams = matchPath(DO_ROUTES.reaction, url.pathname);
  if (url.pathname === DO_ROUTES.seed && request.method === "POST") {
    return okEnvelope(state.seed(await readJsonBody(request)));
  }
  if (url.pathname === DO_ROUTES.claim && request.method === "POST") {
    const body = await readJsonBody(request);
    return okEnvelope(state.acquireClaim(body.actor_id));
  }
  if (claimParams !== null) {
    const claimId = claimParams.claim_id;
    if (request.method === "PATCH") {
      const body = await readJsonBody(request);
      return okEnvelope(state.renewClaim(claimId, body.actor_id));
    }
    if (request.method === "DELETE") {
      const body = await readJsonBody(request);
      state.releaseClaim(claimId, body.actor_id, body.expires_at ?? null);
      return new Response(null, { status: 204 });
    }
  }
  if (url.pathname === DO_ROUTES.review && request.method === "POST") {
    const body = await readJsonBody(request);
    const ack = state.submitReview(body.command, body.actor);
    if (!ack.replayed) options.onCommit?.(ack.seq, ack.event.reaction_id, ack.event.event_id);
    return okEnvelope({ event: ack.event, seq: ack.seq });
  }
  if (url.pathname === DO_ROUTES.snapshot && request.method === "GET") {
    return okEnvelope(state.snapshot());
  }
  if (reactionParams !== null && request.method === "GET") {
    return okEnvelope(state.reactionDetail(reactionParams.reaction_id));
  }
  if (url.pathname === DO_ROUTES.summary && request.method === "GET") {
    return okEnvelope(state.summary());
  }
  if (url.pathname === DO_ROUTES.collaboration && request.method === "GET") {
    return okEnvelope(state.collaboration());
  }
  if (url.pathname === DO_ROUTES.patch && request.method === "GET") {
    return okEnvelope(state.exportPatch());
  }
  if (url.pathname === DO_ROUTES.events && request.method === "GET") {
    return okEnvelope(state.backlog(Number(url.searchParams.get("after_seq") ?? "0")));
  }
  throw new ApiError("not_found", `unknown Durable Object route ${request.method} ${url.pathname}`);
}
__name(handleDoRequest, "handleDoRequest");

// src/state/rows.ts
function isoSeconds(date) {
  return date.toISOString().replace(/\.\d{3}Z$/, "Z");
}
__name(isoSeconds, "isoSeconds");
function expiresAt(clock, ttlSeconds) {
  return isoSeconds(new Date(clock().getTime() + ttlSeconds * 1e3));
}
__name(expiresAt, "expiresAt");
function isExpired(expiresAtIso, clock) {
  const parsed = Date.parse(expiresAtIso);
  if (Number.isNaN(parsed)) return true;
  return parsed <= clock().getTime();
}
__name(isExpired, "isExpired");
function one(sql, query, ...bindings) {
  const rows = sql.exec(query, ...bindings).toArray();
  return rows.length === 0 ? null : rows[0];
}
__name(one, "one");
function loadPaperRow(sql) {
  return one(
    sql,
    "SELECT publication_id, project_id, paper_id, snapshot_sha256, paper_json, seq, snapshot_seq, seeded_at FROM papers LIMIT 1"
  );
}
__name(loadPaperRow, "loadPaperRow");
function requirePaperRow(sql) {
  const row = loadPaperRow(sql);
  if (row === null) {
    throw new ApiError("not_found", "this paper has not been published to the cloud endpoint");
  }
  return row;
}
__name(requirePaperRow, "requirePaperRow");
function loadReactionRow(sql, reactionId) {
  return one(
    sql,
    `SELECT reaction_id, reaction_json, version, status, ordinal, updated_at
       FROM projection WHERE reaction_id = ?`,
    reactionId
  );
}
__name(loadReactionRow, "loadReactionRow");
function reactionRows(sql) {
  return sql.exec(
    `SELECT reaction_id, reaction_json, version, status, ordinal, updated_at
         FROM projection ORDER BY ordinal, reaction_id`
  ).toArray();
}
__name(reactionRows, "reactionRows");

// src/state/claims.ts
var CLAIM_TTL_SECONDS = 120;
function ttl(settings) {
  return settings.ttlSeconds ?? CLAIM_TTL_SECONDS;
}
__name(ttl, "ttl");
function toWire(ref2, row) {
  return {
    project_id: ref2.project_id,
    paper_id: ref2.paper_id,
    claim_id: row.claim_id,
    actor_id: row.actor_id,
    expires_at: row.expires_at
  };
}
__name(toWire, "toWire");
function readClaimRow(sql) {
  return one(sql, "SELECT claim_id, actor_id, expires_at FROM claims LIMIT 1");
}
__name(readClaimRow, "readClaimRow");
function newClaimId() {
  return `clm_${crypto.randomUUID().replace(/-/g, "").slice(0, 20)}`;
}
__name(newClaimId, "newClaimId");
function extendedExpiry(current, settings) {
  const candidate = expiresAt(settings.clock, ttl(settings));
  if (candidate <= current.expires_at) {
    return expiresAt(() => new Date(Date.parse(current.expires_at) + 1e3), 0);
  }
  return candidate;
}
__name(extendedExpiry, "extendedExpiry");
function held(row) {
  return new ApiError("claim_held", `paper is claimed by ${row.actor_id} until ${row.expires_at}`, {
    claimExpiresAt: row.expires_at
  });
}
__name(held, "held");
function claimAcquire(sql, ref2, actorId, settings) {
  if (!actorId) throw new ApiError("claim_required", "an actor identity is required to claim a paper");
  const current = readClaimRow(sql);
  if (current !== null && !isExpired(current.expires_at, settings.clock)) {
    if (current.actor_id !== actorId) throw held(current);
    const renewed = { ...current, expires_at: extendedExpiry(current, settings) };
    sql.exec("UPDATE claims SET expires_at = ?", renewed.expires_at);
    return toWire(ref2, renewed);
  }
  const row = {
    claim_id: newClaimId(),
    actor_id: actorId,
    expires_at: expiresAt(settings.clock, ttl(settings))
  };
  sql.exec("DELETE FROM claims");
  sql.exec(
    "INSERT INTO claims (publication_id, project_id, paper_id, claim_id, actor_id, expires_at) VALUES (?, ?, ?, ?, ?, ?)",
    ref2.publication_id,
    ref2.project_id,
    ref2.paper_id,
    row.claim_id,
    row.actor_id,
    row.expires_at
  );
  return toWire(ref2, row);
}
__name(claimAcquire, "claimAcquire");
function claimRenew(sql, ref2, claimId, actorId, settings) {
  const current = readClaimRow(sql);
  if (current === null) {
    throw new ApiError("claim_expired", "no claim exists for this paper; acquire a new one");
  }
  if (isExpired(current.expires_at, settings.clock)) {
    sql.exec("DELETE FROM claims");
    throw new ApiError("claim_expired", "the claim has expired; acquire a new one", {
      claimExpiresAt: current.expires_at
    });
  }
  if (current.actor_id !== actorId) throw held(current);
  if (current.claim_id !== claimId) {
    throw new ApiError("claim_expired", "this claim id is no longer the active claim for the paper", {
      claimExpiresAt: current.expires_at
    });
  }
  const renewed = { ...current, expires_at: extendedExpiry(current, settings) };
  sql.exec("UPDATE claims SET expires_at = ?", renewed.expires_at);
  return toWire(ref2, renewed);
}
__name(claimRenew, "claimRenew");
function claimRelease(sql, _ref, claimId, actorId, settings, expectedExpiresAt) {
  const current = readClaimRow(sql);
  if (current === null || isExpired(current.expires_at, settings.clock)) {
    sql.exec("DELETE FROM claims");
    return;
  }
  if (current.actor_id !== actorId) throw held(current);
  if (current.claim_id !== claimId) {
    throw new ApiError("claim_expired", "this claim id is no longer the active claim for the paper", {
      claimExpiresAt: current.expires_at
    });
  }
  if (expectedExpiresAt !== void 0 && expectedExpiresAt !== null && expectedExpiresAt !== current.expires_at) return;
  sql.exec("DELETE FROM claims");
}
__name(claimRelease, "claimRelease");
function claimRequire(sql, ref2, claimId, actorId, settings) {
  const current = readClaimRow(sql);
  if (current === null) {
    throw new ApiError("claim_required", "acquire a claim before submitting a review command");
  }
  if (isExpired(current.expires_at, settings.clock)) {
    sql.exec("DELETE FROM claims");
    throw new ApiError("claim_expired", "the claim has expired; re-acquire before submitting", {
      claimExpiresAt: current.expires_at
    });
  }
  if (current.actor_id !== actorId) throw held(current);
  if (current.claim_id !== claimId) {
    throw new ApiError("claim_expired", "the command was signed with a stale claim id", {
      claimExpiresAt: current.expires_at
    });
  }
  return toWire(ref2, current);
}
__name(claimRequire, "claimRequire");
function claimPeek(sql, ref2, settings) {
  const current = readClaimRow(sql);
  if (current === null) return null;
  if (isExpired(current.expires_at, settings.clock)) {
    sql.exec("DELETE FROM claims");
    return null;
  }
  return toWire(ref2, current);
}
__name(claimPeek, "claimPeek");

// src/state/review-ops.ts
var CHECK_KEYS2 = ["structures", "conditions", "outcomes", "provenance"];
var EDIT_CHECK_RESET = {
  description: null,
  conditions: "conditions",
  outcomes: "outcomes",
  participants: "structures",
  structure: "structures",
  pose: null,
  checks: null
};
var EMPTY_CHECK = { result: "unchecked", evidence_ids: [], reason: null };
function invalid(message) {
  return new ApiError("invalid_payload", message);
}
__name(invalid, "invalid");
function clone(value) {
  return structuredClone(value);
}
__name(clone, "clone");
function requireCompleteChecks(checks) {
  if (typeof checks !== "object" || checks === null) throw invalid("checks must be an object");
  const candidate = checks;
  for (const key of CHECK_KEYS2) {
    const check = candidate[key];
    if (check === void 0 || typeof check !== "object" || check === null) {
      throw invalid(`checks.${key} is required`);
    }
    if (check.result === "unchecked") {
      throw invalid(`verify requires checks.${key} to be resolved, not 'unchecked'`);
    }
    const evidence = Array.isArray(check.evidence_ids) ? check.evidence_ids : [];
    const reason = typeof check.reason === "string" ? check.reason.trim() : "";
    if (evidence.length === 0 && reason.length === 0) {
      throw invalid(`verify requires evidence or an explicit reason for checks.${key}`);
    }
  }
  return clone(checks);
}
__name(requireCompleteChecks, "requireCompleteChecks");
function findParticipant(reaction, participantId) {
  for (const group3 of ["reactants", "reagents", "products"]) {
    for (const participant of reaction[group3] ?? []) {
      if (participant.participant_id === participantId) {
        return participant;
      }
    }
  }
  throw invalid(`no participant ${JSON.stringify(participantId)} on this reaction`);
}
__name(findParticipant, "findParticipant");
function applyEdit(after, change, reset) {
  switch (change.kind) {
    case "description":
      after.description = clone(change.value);
      break;
    case "conditions":
      after.conditions = clone(change.value);
      break;
    case "outcomes":
      after.outcomes = clone(change.value);
      break;
    case "participants":
      for (const group3 of ["reactants", "reagents", "products"]) {
        after[group3] = clone(change[group3]);
      }
      break;
    case "structure": {
      const participant = findParticipant(after, String(change.participant_id));
      participant.structure = clone(change.value);
      break;
    }
    case "pose": {
      const participant = findParticipant(after, String(change.participant_id));
      const structure = participant.structure ?? {};
      const mol = structure.value;
      if (typeof mol !== "object" || mol === null) {
        throw invalid("a pose edit needs a reported structure to derive from");
      }
      mol.depiction = clone(change.value);
      structure.origin = "human";
      participant.structure = structure;
      break;
    }
    case "checks":
      after.checks = clone(change.value);
      break;
    default:
      throw invalid(`unknown edit kind ${JSON.stringify(change.kind)}`);
  }
  const checkKey = EDIT_CHECK_RESET[change.kind] ?? null;
  if (checkKey !== null) reset.add(checkKey);
}
__name(applyEdit, "applyEdit");
function decision(eventId, actorId, at, tag, note) {
  return { event_id: eventId, actor_id: actorId, at, tag, note: note ?? null };
}
__name(decision, "decision");
function applyOperation(reaction, operation, context2) {
  const kind = operation.kind;
  if (kind === "undo") throw invalid("undo is handled by the command layer");
  const after = clone(reaction);
  let templateAdded = null;
  if (kind === "edit") {
    const reset = /* @__PURE__ */ new Set();
    const changes = operation.changes ?? [];
    for (const change of changes) applyEdit(after, change, reset);
    const checks = after.checks ?? {};
    for (const key of reset) checks[key] = clone(EMPTY_CHECK);
    after.checks = checks;
    if (reset.size > 0 && after.status === "verified") {
      after.status = "pending";
    }
    after.last_decision = decision(context2.eventId, context2.actorId, context2.at, null, operation.note);
  } else if (kind === "verify") {
    after.checks = requireCompleteChecks(operation.checks);
    after.status = "verified";
    after.last_decision = decision(context2.eventId, context2.actorId, context2.at, null, null);
  } else if (kind === "flag" || kind === "reject") {
    after.status = kind === "flag" ? "flagged" : "rejected";
    after.last_decision = decision(
      context2.eventId,
      context2.actorId,
      context2.at,
      String(operation.tag),
      operation.note
    );
  } else if (kind === "adopt_proposal") {
    if (context2.proposal === null) {
      throw new ApiError("not_found", `proposal ${JSON.stringify(operation.proposal_id)} does not exist`);
    }
    const candidate = clone(context2.proposal.candidate);
    candidate.reaction_id = reaction.reaction_id;
    candidate.project_id = reaction.project_id;
    candidate.paper_id = reaction.paper_id;
    candidate.legacy = clone(reaction.legacy);
    candidate.checks = Object.fromEntries(CHECK_KEYS2.map((key) => [key, clone(EMPTY_CHECK)]));
    candidate.status = "pending";
    candidate.last_decision = decision(context2.eventId, context2.actorId, context2.at, null, null);
    after.reaction_id = candidate.reaction_id;
    for (const key of [
      "entry_label",
      "scheme_label",
      "template_ref",
      "description",
      "reactants",
      "reagents",
      "products",
      "conditions",
      "outcomes",
      "evidence",
      "source_crops",
      "auto_flags",
      "checks",
      "status",
      "legacy",
      "last_decision"
    ]) {
      after[key] = candidate[key];
    }
  } else if (kind === "set_template") {
    const participant = findParticipant(after, String(operation.participant_id));
    const structure = participant.structure ?? {};
    const mol = structure.value;
    const molblock = mol?.molblock_v3000;
    if (typeof molblock !== "string" || molblock.length === 0) {
      throw invalid("set_template needs a participant with a saved molblock");
    }
    const crops = new Set(
      (after.source_crops ?? []).map((crop) => crop.crop_id)
    );
    if (!crops.has(String(operation.crop_id))) {
      throw invalid(
        `crop ${JSON.stringify(operation.crop_id)} is not attached to this reaction; a template may only reference a checked crop of the same paper`
      );
    }
    templateAdded = {
      template_id: `tpl_${crypto.randomUUID().replace(/-/g, "").slice(0, 16)}`,
      revision: 1,
      scope_label: String(operation.scope_label),
      role: participant.role,
      source_reaction_id: reaction.reaction_id,
      source_participant_id: String(operation.participant_id),
      source_crop_id: String(operation.crop_id),
      molblock_v3000: molblock,
      created_by: context2.actorId,
      created_at: context2.at
    };
    after.template_ref = templateAdded.template_id;
    after.last_decision = decision(context2.eventId, context2.actorId, context2.at, null, null);
  } else {
    throw invalid(`unknown operation kind ${JSON.stringify(kind)}`);
  }
  after.version = reaction.version + 1;
  after.updated_at = context2.at;
  return { after, templateAdded };
}
__name(applyOperation, "applyOperation");
function applyUndo(reaction, targetEvent, context2) {
  const before = targetEvent.before;
  const after = clone(reaction);
  after.status = before.status ?? "pending";
  after.checks = clone(before.checks ?? {});
  after.last_decision = before.last_decision ? clone(before.last_decision) : null;
  after.version = reaction.version + 1;
  after.updated_at = context2.at;
  return after;
}
__name(applyUndo, "applyUndo");

// src/state/review-commands.ts
function invalid2(message) {
  return new ApiError("invalid_payload", message);
}
__name(invalid2, "invalid");
function loadProposal(sql, proposalId) {
  const row = one(sql, "SELECT proposal_json FROM proposals WHERE proposal_id = ?", proposalId);
  return row === null ? null : JSON.parse(row.proposal_json);
}
__name(loadProposal, "loadProposal");
function commitReviewCommand(input) {
  const { storage, command, actor } = input;
  const settings = { clock: input.clock, ttlSeconds: input.ttlSeconds };
  return storage.transactionSync(() => {
    const sql = storage.sql;
    const paper = loadPaperRow(sql);
    if (paper === null) {
      throw new ApiError("not_found", "this paper has not been published to the cloud endpoint");
    }
    if (command.project_id !== paper.project_id || command.paper_id !== paper.paper_id) {
      throw invalid2("ReviewCommand does not belong to this paper");
    }
    const ref2 = { publication_id: paper.publication_id, project_id: paper.project_id, paper_id: paper.paper_id };
    const currentRow = loadReactionRow(sql, command.reaction_id);
    if (currentRow === null) {
      throw new ApiError("not_found", `reaction ${JSON.stringify(command.reaction_id)} does not exist on this paper`);
    }
    const current = JSON.parse(currentRow.reaction_json);
    const committed = one(
      sql,
      "SELECT event_id, seq FROM ops WHERE actor_id = ? AND client_op_id = ?",
      actor.actor_id,
      command.client_op_id
    );
    if (committed !== null) {
      const row = one(sql, "SELECT event_json FROM events WHERE event_id = ?", committed.event_id);
      if (row !== null) {
        const prior = JSON.parse(row.event_json);
        if (sameJson(prior.operation, command.operation) && prior.base_version === command.expected_version) {
          return { event: prior, seq: committed.seq, replayed: true };
        }
        throw new ApiError("version_conflict", "client_op_id was already used with a different payload", {
          currentVersion: current.version
        });
      }
    }
    claimRequire(sql, ref2, command.claim_id, actor.actor_id, settings);
    if (command.expected_version !== current.version) {
      throw new ApiError(
        "version_conflict",
        `expected version ${command.expected_version} but the reaction is at ${current.version}`,
        { currentVersion: current.version }
      );
    }
    const eventId = `evt_${crypto.randomUUID().replace(/-/g, "").slice(0, 20)}`;
    const at = input.now();
    const context2 = { actorId: actor.actor_id, eventId, at };
    let after;
    let templateAdded = null;
    const operation = command.operation;
    if (operation.kind === "undo") {
      const targetRow = one(
        sql,
        "SELECT event_json FROM events WHERE event_id = ?",
        operation.target_event_id
      );
      if (targetRow === null) {
        throw new ApiError("not_found", `event ${JSON.stringify(operation.target_event_id)} does not exist`);
      }
      const target = JSON.parse(targetRow.event_json);
      if (target.reaction_id !== command.reaction_id) {
        throw invalid2("undo can only target a decision on the same reaction");
      }
      if (target.actor.actor_id !== actor.actor_id) {
        throw invalid2("undo can only retract your own decision");
      }
      const latest = (current.last_decision ?? null)?.event_id ?? null;
      if (latest !== operation.target_event_id) {
        throw new ApiError("version_conflict", "only the latest decision of this reaction can be undone", {
          currentVersion: current.version
        });
      }
      after = applyUndo(current, target, context2);
    } else {
      const proposal = operation.kind === "adopt_proposal" ? loadProposal(sql, operation.proposal_id) : null;
      if (operation.kind === "adopt_proposal" && proposal === null) {
        throw new ApiError("not_found", `proposal ${JSON.stringify(operation.proposal_id)} does not exist`);
      }
      const applied = applyOperation(current, operation, { ...context2, proposal });
      after = applied.after;
      templateAdded = applied.templateAdded;
    }
    const event = {
      project_id: paper.project_id,
      paper_id: paper.paper_id,
      reaction_id: command.reaction_id,
      event_id: eventId,
      client_op_id: command.client_op_id,
      actor: { actor_id: actor.actor_id, display_name: actor.display_name || actor.actor_id },
      created_at: at,
      base_version: current.version,
      next_version: after.version,
      baseline_sha256: current.legacy?.baseline_sha256 ?? null,
      operation,
      before: current,
      after,
      template_added: templateAdded
    };
    try {
      runtime.validateReviewEvent(event);
    } catch (error3) {
      if (isContractError(error3)) throw invalid2(error3.message);
      throw error3;
    }
    const seq = paper.seq + 1;
    sql.exec(
      `INSERT INTO events (publication_id, project_id, paper_id, seq, event_id, reaction_id, actor_id,
                           client_op_id, base_version, next_version, created_at, event_json)
       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)`,
      ref2.publication_id,
      ref2.project_id,
      ref2.paper_id,
      seq,
      eventId,
      command.reaction_id,
      actor.actor_id,
      command.client_op_id,
      event.base_version,
      event.next_version,
      at,
      JSON.stringify(event)
    );
    sql.exec(
      `INSERT INTO ops (publication_id, project_id, paper_id, actor_id, client_op_id, event_id, seq, created_at)
       VALUES (?, ?, ?, ?, ?, ?, ?, ?)`,
      ref2.publication_id,
      ref2.project_id,
      ref2.paper_id,
      actor.actor_id,
      command.client_op_id,
      eventId,
      seq,
      at
    );
    sql.exec(
      `UPDATE projection SET reaction_json = ?, version = ?, status = ?, updated_at = ?
        WHERE reaction_id = ?`,
      JSON.stringify(after),
      after.version,
      after.status,
      after.updated_at,
      command.reaction_id
    );
    sql.exec("UPDATE papers SET seq = ?", seq);
    sql.exec(
      `INSERT INTO live (publication_id, project_id, paper_id, seq, kind, reaction_ids_json, event_ids_json, created_at)
       VALUES (?, ?, ?, ?, 'review_committed', ?, ?, ?)`,
      ref2.publication_id,
      ref2.project_id,
      ref2.paper_id,
      seq,
      JSON.stringify([command.reaction_id]),
      JSON.stringify([eventId]),
      at
    );
    return { event, seq, replayed: false };
  });
}
__name(commitReviewCommand, "commitReviewCommand");

// migrations/0001_initial.ts
var initial_exports = {};
__export(initial_exports, {
  statements: () => statements,
  version: () => version2
});
var version2 = 1;
var statements = [
  // Applied-migration bookkeeping.
  "CREATE TABLE IF NOT EXISTS schema_migrations (version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL)",
  // One row per published paper: the immutable baseline snapshot.
  // `seq` is the cloud event cursor (0 after publication), `snapshot_seq` keeps
  // the local journal seq the snapshot was taken at.
  `CREATE TABLE IF NOT EXISTS papers (
    publication_id TEXT NOT NULL,
    project_id TEXT NOT NULL,
    paper_id TEXT NOT NULL,
    snapshot_sha256 TEXT NOT NULL,
    paper_json TEXT NOT NULL,
    seq INTEGER NOT NULL DEFAULT 0,
    snapshot_seq INTEGER NOT NULL,
    seeded_at TEXT NOT NULL,
    PRIMARY KEY (publication_id, project_id, paper_id)
  )`,
  // Current reaction rows (the projection the client reads). `ordinal` keeps the
  // publication's reaction order because a primary key does not.
  `CREATE TABLE IF NOT EXISTS projection (
    publication_id TEXT NOT NULL,
    project_id TEXT NOT NULL,
    paper_id TEXT NOT NULL,
    reaction_id TEXT NOT NULL,
    reaction_json TEXT NOT NULL,
    version INTEGER NOT NULL,
    status TEXT NOT NULL,
    ordinal INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (publication_id, project_id, paper_id, reaction_id)
  )`,
  // Extraction proposals attached to the published baseline (read-only).
  `CREATE TABLE IF NOT EXISTS proposals (
    publication_id TEXT NOT NULL,
    project_id TEXT NOT NULL,
    paper_id TEXT NOT NULL,
    proposal_id TEXT NOT NULL,
    proposal_json TEXT NOT NULL,
    PRIMARY KEY (publication_id, project_id, paper_id, proposal_id)
  )`,
  // Append-only committed review events. `seq` is paper-level and contiguous.
  `CREATE TABLE IF NOT EXISTS events (
    publication_id TEXT NOT NULL,
    project_id TEXT NOT NULL,
    paper_id TEXT NOT NULL,
    seq INTEGER NOT NULL,
    event_id TEXT NOT NULL,
    reaction_id TEXT NOT NULL,
    actor_id TEXT NOT NULL,
    client_op_id TEXT NOT NULL,
    base_version INTEGER NOT NULL,
    next_version INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    event_json TEXT NOT NULL,
    PRIMARY KEY (publication_id, project_id, paper_id, seq),
    UNIQUE (publication_id, project_id, paper_id, event_id)
  )`,
  // Idempotency index: (actor, client_op_id) -> committed event.
  `CREATE TABLE IF NOT EXISTS ops (
    publication_id TEXT NOT NULL,
    project_id TEXT NOT NULL,
    paper_id TEXT NOT NULL,
    actor_id TEXT NOT NULL,
    client_op_id TEXT NOT NULL,
    event_id TEXT NOT NULL,
    seq INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (publication_id, project_id, paper_id, actor_id, client_op_id)
  )`,
  // One lease per paper. `expires_at` is RFC 3339 UTC; the column name is
  // intentionally `expires_at` to match the wire `Claim`.
  `CREATE TABLE IF NOT EXISTS claims (
    publication_id TEXT NOT NULL,
    project_id TEXT NOT NULL,
    paper_id TEXT NOT NULL,
    claim_id TEXT NOT NULL,
    actor_id TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    PRIMARY KEY (publication_id, project_id, paper_id)
  )`,
  // Committed live events, replayed to a reconnecting WebSocket by `after_seq`.
  `CREATE TABLE IF NOT EXISTS live (
    publication_id TEXT NOT NULL,
    project_id TEXT NOT NULL,
    paper_id TEXT NOT NULL,
    seq INTEGER NOT NULL,
    kind TEXT NOT NULL,
    reaction_ids_json TEXT NOT NULL,
    event_ids_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (publication_id, project_id, paper_id, seq)
  )`,
  "CREATE INDEX IF NOT EXISTS events_reaction ON events (publication_id, project_id, paper_id, reaction_id, seq)"
];

// src/state/sql.ts
var MIGRATIONS = [initial_exports];
function migrate(storage, now) {
  return storage.transactionSync(() => {
    storage.sql.exec(
      "CREATE TABLE IF NOT EXISTS schema_migrations (version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL)"
    );
    const applied = new Set(
      storage.sql.exec("SELECT version FROM schema_migrations").toArray().map((row) => row.version)
    );
    const newlyApplied = [];
    for (const migration of MIGRATIONS) {
      if (applied.has(migration.version)) continue;
      for (const statement of migration.statements) storage.sql.exec(statement);
      storage.sql.exec("INSERT INTO schema_migrations (version, applied_at) VALUES (?, ?)", migration.version, now());
      newlyApplied.push(migration.version);
    }
    return newlyApplied;
  });
}
__name(migrate, "migrate");

// src/state/engine.ts
function asContractInvalid(fn) {
  try {
    return fn();
  } catch (error3) {
    if (isContractError(error3)) throw new ApiError("invalid_payload", error3.message);
    throw error3;
  }
}
__name(asContractInvalid, "asContractInvalid");
var ReviewState = class {
  static {
    __name(this, "ReviewState");
  }
  storage;
  clock;
  ttlSeconds;
  appliedMigrations;
  constructor(storage, options = {}) {
    this.storage = storage;
    this.clock = options.clock ?? (() => /* @__PURE__ */ new Date());
    this.ttlSeconds = options.ttlSeconds ?? CLAIM_TTL_SECONDS;
    this.appliedMigrations = migrate(storage, () => this.now());
  }
  now() {
    return isoSeconds(this.clock());
  }
  ref() {
    const row = requirePaperRow(this.storage.sql);
    return { publication_id: row.publication_id, project_id: row.project_id, paper_id: row.paper_id };
  }
  /* ------------------------------- baseline ------------------------------- */
  /**
   * Install the published snapshot. Idempotent for the identical snapshot
   * (replaying the same commit is safe); a different snapshot for the same object
   * is refused because a publication is immutable.
   */
  seed(input) {
    const paper = asContractInvalid(() => runtime.validatePaper(input.paper));
    const reactions = input.reactions.map((reaction) => asContractInvalid(() => runtime.validateReaction(reaction)));
    const proposals = input.proposals.map((proposal) => {
      const candidate = asContractInvalid(() => runtime.validateReaction(proposal.candidate));
      return { ...proposal, candidate };
    });
    const computed = digestJson(paper);
    if (computed !== input.snapshot_sha256) {
      throw new ApiError(
        "invalid_payload",
        `paper_snapshot_sha256 does not match sha256(canonicalJson(paper)): expected ${computed}`
      );
    }
    if (paper.project_id !== input.project_id || paper.paper_id !== input.paper_id) {
      throw new ApiError("invalid_payload", "paper snapshot does not belong to this publication route");
    }
    for (const reaction of reactions) {
      if (reaction.project_id !== input.project_id || reaction.paper_id !== input.paper_id) {
        throw new ApiError("invalid_payload", "reaction does not belong to the published paper");
      }
    }
    return this.storage.transactionSync(() => {
      const existing = loadPaperRow(this.storage.sql);
      if (existing !== null) {
        if (existing.snapshot_sha256 === input.snapshot_sha256) {
          return { seeded: false, seq: existing.seq, snapshot_sha256: existing.snapshot_sha256 };
        }
        throw new ApiError("version_conflict", "this publication already has a different immutable snapshot");
      }
      this.storage.sql.exec(
        `INSERT INTO papers (publication_id, project_id, paper_id, snapshot_sha256, paper_json, seq, snapshot_seq, seeded_at)
         VALUES (?, ?, ?, ?, ?, 0, ?, ?)`,
        input.publication_id,
        input.project_id,
        input.paper_id,
        input.snapshot_sha256,
        JSON.stringify(paper),
        input.snapshot_seq,
        this.now()
      );
      reactions.forEach((reaction, ordinal) => {
        this.storage.sql.exec(
          `INSERT INTO projection (publication_id, project_id, paper_id, reaction_id, reaction_json, version, status, ordinal, updated_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)`,
          input.publication_id,
          input.project_id,
          input.paper_id,
          reaction.reaction_id,
          JSON.stringify(reaction),
          reaction.version,
          reaction.status,
          ordinal,
          reaction.updated_at
        );
      });
      for (const proposal of proposals) {
        this.storage.sql.exec(
          `INSERT INTO proposals (publication_id, project_id, paper_id, proposal_id, proposal_json)
           VALUES (?, ?, ?, ?, ?)`,
          input.publication_id,
          input.project_id,
          input.paper_id,
          proposal.proposal_id,
          JSON.stringify(proposal)
        );
      }
      return { seeded: true, seq: 0, snapshot_sha256: input.snapshot_sha256 };
    });
  }
  /* --------------------------------- reads -------------------------------- */
  snapshot() {
    return this.storage.transactionSync(() => {
      const row = requirePaperRow(this.storage.sql);
      return {
        publication_id: row.publication_id,
        project_id: row.project_id,
        paper_id: row.paper_id,
        snapshot_sha256: row.snapshot_sha256,
        snapshot_seq: row.snapshot_seq,
        seq: row.seq,
        paper: JSON.parse(row.paper_json),
        reactions: reactionRows(this.storage.sql).map((reaction) => JSON.parse(reaction.reaction_json)),
        proposals: this.storage.sql.exec("SELECT proposal_json FROM proposals ORDER BY proposal_id").toArray().map((proposal) => JSON.parse(proposal.proposal_json))
      };
    });
  }
  reactionDetail(reactionId) {
    return this.storage.transactionSync(() => {
      const row = requirePaperRow(this.storage.sql);
      const reaction = loadReactionRow(this.storage.sql, reactionId);
      if (reaction === null) {
        throw new ApiError("not_found", `reaction ${JSON.stringify(reactionId)} does not exist on this paper`);
      }
      return {
        reaction: JSON.parse(reaction.reaction_json),
        proposals: this.proposalsFor(reactionId),
        seq: row.seq
      };
    });
  }
  proposalsFor(reactionId) {
    return this.storage.sql.exec("SELECT proposal_json FROM proposals ORDER BY proposal_id").toArray().map((proposal) => JSON.parse(proposal.proposal_json)).filter((proposal) => proposal.candidate.reaction_id === reactionId);
  }
  summary() {
    return this.storage.transactionSync(() => {
      requirePaperRow(this.storage.sql);
      const counts = { papers: 1, reactions: 0, pending: 0, verified: 0, flagged: 0, rejected: 0 };
      for (const row of this.storage.sql.exec(
        "SELECT status, COUNT(*) AS n FROM projection GROUP BY status"
      ).toArray()) {
        counts.reactions += row.n;
        if (row.status === "pending" || row.status === "verified" || row.status === "flagged" || row.status === "rejected") {
          counts[row.status] += row.n;
        }
      }
      return counts;
    });
  }
  /** One transactional view for the project-level collaboration aggregate. */
  collaboration() {
    return this.storage.transactionSync(() => {
      const row = requirePaperRow(this.storage.sql);
      const counts = { papers: 1, reactions: 0, pending: 0, verified: 0, flagged: 0, rejected: 0 };
      for (const status of this.storage.sql.exec(
        "SELECT status, COUNT(*) AS n FROM projection GROUP BY status"
      ).toArray()) {
        counts.reactions += status.n;
        if (status.status === "pending" || status.status === "verified" || status.status === "flagged" || status.status === "rejected") {
          counts[status.status] += status.n;
        }
      }
      const reviewers = /* @__PURE__ */ new Set();
      for (const event of this.eventRows()) {
        reviewers.add(JSON.parse(event.event_json).actor.actor_id);
      }
      const paper = JSON.parse(row.paper_json);
      return {
        paper_id: row.paper_id,
        title: paper.title ?? row.paper_id,
        counts,
        claim: claimPeek(this.storage.sql, row, this.claimSettings()),
        seq: row.seq,
        reviewers: [...reviewers].sort()
      };
    });
  }
  /** Committed events above `afterSeq`, or a single `resync` request. */
  backlog(afterSeq) {
    if (!Number.isInteger(afterSeq) || afterSeq < 0) {
      throw new ApiError("invalid_payload", "after_seq must be an integer >= 0");
    }
    return this.storage.transactionSync(() => {
      const row = requirePaperRow(this.storage.sql);
      if (afterSeq > row.seq) return { events: [], resync: true, seq: row.seq };
      const rows = this.storage.sql.exec(
        `SELECT seq, kind, reaction_ids_json, event_ids_json FROM live
            WHERE seq > ? ORDER BY seq`,
        afterSeq
      ).toArray();
      const events = [];
      let expected = afterSeq + 1;
      for (const live of rows) {
        if (live.seq !== expected) return { events: [], resync: true, seq: row.seq };
        events.push({
          project_id: row.project_id,
          paper_id: row.paper_id,
          seq: live.seq,
          kind: live.kind,
          reaction_ids: JSON.parse(live.reaction_ids_json),
          event_ids: JSON.parse(live.event_ids_json)
        });
        expected += 1;
      }
      return { events, resync: false, seq: row.seq };
    });
  }
  /** Paper-level patch: every committed event, in commit order. */
  exportPatch() {
    return this.storage.transactionSync(() => {
      const row = requirePaperRow(this.storage.sql);
      const events = this.eventRows().map((event) => JSON.parse(event.event_json));
      if (events.length === 0) {
        throw new ApiError("not_found", "no review events have been committed for this paper");
      }
      const patch = {
        project_id: row.project_id,
        paper_id: row.paper_id,
        schema_version: "2.0.0",
        patch_id: `pat_${runtime.sha256Hex(runtime.canonicalJson(events.map((event) => event.event_id))).slice(0, 20)}`,
        publication_id: row.publication_id,
        paper_snapshot_sha256: row.snapshot_sha256,
        exported_at: this.now(),
        events
      };
      return asContractInvalid(() => runtime.validatePatch(patch));
    });
  }
  /** Raw event rows in seq order (also used by the WebSocket replay). */
  eventRows() {
    return this.storage.sql.exec("SELECT seq, event_json FROM events ORDER BY seq").toArray();
  }
  /* --------------------------------- claims ------------------------------- */
  acquireClaim(actorId) {
    return this.storage.transactionSync(() => {
      const ref2 = this.ref();
      return claimAcquire(this.storage.sql, ref2, actorId, this.claimSettings());
    });
  }
  renewClaim(claimId, actorId) {
    return this.storage.transactionSync(() => {
      const ref2 = this.ref();
      return claimRenew(this.storage.sql, ref2, claimId, actorId, this.claimSettings());
    });
  }
  releaseClaim(claimId, actorId, expectedExpiresAt) {
    this.storage.transactionSync(() => {
      const ref2 = this.ref();
      claimRelease(this.storage.sql, ref2, claimId, actorId, this.claimSettings(), expectedExpiresAt);
    });
  }
  activeClaim() {
    return this.storage.transactionSync(() => {
      const ref2 = this.ref();
      return claimPeek(this.storage.sql, ref2, this.claimSettings());
    });
  }
  claimSettings() {
    return { clock: this.clock, ttlSeconds: this.ttlSeconds };
  }
  /* -------------------------------- review -------------------------------- */
  /** Claim + CAS + idempotency + event + projection + seq, in one transaction. */
  submitReview(rawCommand, actor) {
    const command = asContractInvalid(() => runtime.validateReviewCommand(rawCommand));
    return commitReviewCommand({
      storage: this.storage,
      clock: this.clock,
      ttlSeconds: this.ttlSeconds,
      command,
      actor,
      now: this.now
    });
  }
  /* ------------------------------- internals ------------------------------ */
  paperRow() {
    return requirePaperRow(this.storage.sql);
  }
  reactionRow(reactionId) {
    return loadReactionRow(this.storage.sql, reactionId);
  }
};

// src/paper-review-object.ts
var PaperReviewObject = class extends DurableObject {
  static {
    __name(this, "PaperReviewObject");
  }
  state;
  socketContext;
  constructor(ctx, env2) {
    super(ctx, env2);
    const storage = ctx.storage;
    this.socketContext = ctx;
    this.state = new ReviewState({
      sql: storage.sql,
      transactionSync: /* @__PURE__ */ __name((fn) => storage.transactionSync(fn), "transactionSync")
    });
  }
  async fetch(request) {
    try {
      const url = new URL(request.url);
      if (url.pathname === DO_ROUTES.live && request.method === "GET") {
        return this.upgradeWebSocket(url);
      }
      return await handleDoRequest(this.state, request, {
        onCommit: /* @__PURE__ */ __name((seq, reactionId, eventId) => this.broadcast(seq, reactionId, eventId), "onCommit")
      });
    } catch (error3) {
      return failureResponse(error3);
    }
  }
  /**
   * Replay from `after_seq` (or a single `resync` when the cursor cannot be
   * continued), then stream new commits. TASKBOOK §3.3 protocol 5.
   */
  upgradeWebSocket(url) {
    const ref2 = this.state.ref();
    const afterSeq = Number(url.searchParams.get("after_seq") ?? "0");
    const backlog = this.state.backlog(afterSeq);
    const pair = new WebSocketPair();
    const client = pair[0];
    const server = pair[1];
    this.socketContext.acceptWebSocket(server);
    if (backlog.resync) {
      const resync = {
        project_id: ref2.project_id,
        paper_id: ref2.paper_id,
        seq: backlog.seq,
        kind: "resync",
        reaction_ids: [],
        event_ids: []
      };
      server.send(JSON.stringify(resync));
    } else {
      for (const event of backlog.events) server.send(JSON.stringify(event));
    }
    return new Response(null, { status: 101, webSocket: client });
  }
  /** Push a freshly committed event to every open socket of this paper. */
  broadcast(seq, reactionId, eventId) {
    const ref2 = this.state.ref();
    const event = {
      project_id: ref2.project_id,
      paper_id: ref2.paper_id,
      seq,
      kind: "review_committed",
      reaction_ids: [reactionId],
      event_ids: [eventId]
    };
    for (const socket of this.socketContext.getWebSockets()) {
      try {
        socket.send(JSON.stringify(event));
      } catch {
      }
    }
  }
  /* Hibernation hooks: the stream is server-push only, client frames are ignored. */
  webSocketMessage() {
  }
  webSocketClose(ws, code, reason) {
    try {
      ws.close(code, reason);
    } catch {
    }
  }
  webSocketError(ws) {
    try {
      ws.close(1011, "websocket error");
    } catch {
    }
  }
};

// src/worker.ts
var worker_default = {
  fetch(request, env2) {
    const handler = createApp({
      env: env2,
      authenticate: accessAuthenticator(env2)
    });
    return handler(request);
  }
};
export {
  PaperReviewObject,
  worker_default as default
};
//# sourceMappingURL=worker.js.map
