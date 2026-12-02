/**
 * The *only* module that imports Ketcher.
 *
 * It is reached exclusively through `await import('./ketcherCanvas')`, so Vite
 * emits it (plus `ketcher-react`, `ketcher-core` and the Indigo worker/WASM) as
 * a separate chunk that the workbench downloads only when the reviewer opens the
 * editor. Nothing here may be imported statically by first-screen code, and the
 * `tests/w2_editor/build_assets.test.ts` gate asserts that the main entry chunk
 * contains no Indigo reference.
 */
import { createRoot } from 'react-dom/client'
import type { Root } from 'react-dom/client'
// Must be evaluated before `ketcher-react`: it installs the one CommonJS bridge
// (`require('raphael')`) that Ketcher's ESM build still assumes. See the file.
import './ketcherRequireShim'
import { Editor } from 'ketcher-react'
import { StandaloneStructServiceProvider } from 'ketcher-standalone/dist/binaryWasm'
import 'ketcher-react/dist/index.css'

import type { KetcherApi, KetcherHandle, KetcherLoader } from './types'

/**
 * Mounts `<Editor>` and resolves once React committed.
 *
 * `onInit` is the earliest hook where `setMolecule` is legal, so the requested
 * molblock is applied there — this is what makes "open the dialog on the
 * participant's current structure" deterministic instead of racing the editor's
 * own bootstrap.
 */
export const mountKetcher: KetcherLoader = async (
  host: HTMLElement,
  options,
): Promise<KetcherHandle> => {
  const provider = new StandaloneStructServiceProvider()
  const root: Root = createRoot(host)
  let api: KetcherApi | null = null

  const onInit = (ketcher: unknown): void => {
    const instance = ketcher as {
      setMolecule(structure: string): Promise<unknown>
      getMolfile(version: 'v3000'): Promise<string>
      getSmiles(): Promise<string>
    }
    api = {
      setMolecule: (structure) => instance.setMolecule(structure),
      getMolfile: (version) => instance.getMolfile(version),
      getSmiles: () => instance.getSmiles(),
    }
    void Promise.resolve(api.setMolecule(options.block))
      .then(() => options.onReady(api as KetcherApi))
      .catch((error: unknown) => options.onError(error))
  }

  try {
    root.render(
      <Editor
        staticResourcesUrl={options.staticResourcesUrl}
        structServiceProvider={provider}
        onInit={onInit}
        errorHandler={(message: string) => options.onError(new Error(message))}
        disableMacromoleculesEditor
        // Ketcher renders its own modals; the ChemEx dialog owns the title bar so
        // the reviewer never sees two competing "close" affordances.
        buttons={{}}
      />,
    )
  } catch (error) {
    root.unmount()
    throw error
  }

  return {
    destroy: () => {
      root.unmount()
    },
  }
}

export default mountKetcher
