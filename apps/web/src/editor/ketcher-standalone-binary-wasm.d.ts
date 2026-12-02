/**
 * Ambient types for the WASM-backed Ketcher build.
 *
 * `ketcher-standalone` publishes `dist/binaryWasm` as an export subpath without a
 * `types` condition, so TypeScript cannot resolve declarations for it even though
 * the runtime entry and its `.d.ts` files exist. We point at the same declaration
 * the package itself uses rather than falling back to the 21 MB base64 entry.
 */
declare module 'ketcher-standalone/dist/binaryWasm' {
  import type {
    ServiceMode, StructService, StructServiceOptions, StructServiceProvider,
  } from 'ketcher-core'

  export class StandaloneStructServiceProvider implements StructServiceProvider {
    mode: ServiceMode
    createStructService(options: StructServiceOptions): StructService
  }
}
