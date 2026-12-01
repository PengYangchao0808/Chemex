/**
 * Bundle entry (`exports["."]`).
 *
 * Cordis loads this module namespace as the plugin when the namespace has no
 * `__esModule` interop marker: `apply`/`inject`/`Config` are read from the
 * namespace itself. The default export carries the same members so either
 * interop form resolves to the same plugin.
 */

export { inject, Config, apply, resolvePaths, PACKAGE_DIR, DEFAULT_PYTHON_PATH } from './src/index.js'
export { default } from './src/index.js'
