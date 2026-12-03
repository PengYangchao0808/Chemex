/**
 * mount.tsx — host embedding entry for the ChemEx workbench.
 *
 * The DSH desktop panel (W1-C) and any other host mount the workbench into a
 * container element instead of loading index.html. The real UI is code-split:
 * `mountChemex` dynamically imports `./main` (and therefore React, the deck and
 * later Ketcher) only when a host actually mounts the panel.
 *
 * Contract agreed with W1-B / W1-C:
 *   const handle = await mountChemex(element, { sessionEndpoint?: string })
 *   unmountChemex()                      // tears the single active mount down
 */
import type { ChemexRootProps } from './main'

/** Options accepted by `mountChemex`; forwarded to the root component. */
export interface MountChemexOptions extends ChemexRootProps {
  /** Tear down an existing mount before rendering (default: true). */
  replace?: boolean
}

/** Handle returned by `mountChemex`. */
export interface ChemexMountHandle {
  /** Container the workbench was rendered into. */
  readonly container: HTMLElement
  /** Unmount this mount; safe to call more than once. */
  unmount(): void
}

let active: ChemexMountHandle | null = null

/**
 * Dynamically load the workbench and render it into `element`.
 * Rejects only when the container is invalid or the module fails to load;
 * a missing local service is NOT an error (the shell degrades to `offline`).
 */
export async function mountChemex(
  element: HTMLElement,
  options: MountChemexOptions = {},
): Promise<ChemexMountHandle> {
  if (!(element instanceof HTMLElement)) {
    throw new TypeError('mountChemex(element) requires an HTMLElement container')
  }
  if (options.replace !== false && active) active.unmount()

  const { renderChemex, unmountChemexFrom } = await import('./main')

  // Embedded hosts own the available height; standalone uses 100dvh.
  element.dataset.chemexHost = 'true'
  const props: ChemexRootProps = {}
  if (options.sessionEndpoint !== undefined) props.sessionEndpoint = options.sessionEndpoint
  renderChemex(element, props)

  const handle: ChemexMountHandle = {
    container: element,
    unmount(): void {
      unmountChemexFrom(element)
      if (active === handle) active = null
    },
  }
  active = handle
  return handle
}

/** Unmount the single active host mount, if one exists. */
export function unmountChemex(): void {
  if (active) active.unmount()
}

/** Whether a host mount is currently active. */
export function isChemexMounted(): boolean {
  return active !== null
}
