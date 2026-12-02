/**
 * Playwright harness for the W1-B deck.
 *
 * The e2e run needs the *real* components, real CSS and a real layout engine, but
 * not the W1-A service: the workbench is rendered against the contract fake, the
 * same one the vitest suite uses. Playwright serves this page through a Vite dev
 * server started from the spec, so the TSX and the frozen JSON fixtures are
 * transformed exactly like in production.
 *
 * The adapter's `submit` is wrapped so the spec can assert how many commands a
 * gesture produced and which `client_op_id` each one carried.
 */
import { flushSync } from 'react-dom'
import { createRoot } from 'react-dom/client'
import type { ReviewCommand } from '../../../../contracts/v2/model'
import { ChemexWorkbench } from '../../src/shell/ChemexWorkbench'
import { FakeAdapter } from '../w1_ui/fakeAdapter'

export interface HarnessBridge {
  adapter: FakeAdapter
  submits: ReviewCommand[]
  /** Decisions acknowledged so far, read from the fake's projector. */
  statuses: () => Record<string, string>
}

declare global {
  interface Window {
    __W1_B__: HarnessBridge
  }
}

const adapter = new FakeAdapter()
const submits: ReviewCommand[] = []
const originalSubmit = adapter.submit.bind(adapter)
adapter.submit = async (command: ReviewCommand) => {
  submits.push(command)
  return originalSubmit(command)
}

window.__W1_B__ = {
  adapter,
  submits,
  statuses: () => Object.fromEntries(
    Object.entries(adapter.state.reactions).map(([id, reaction]) => [id, reaction.status]),
  ),
}

const container = document.getElementById('root')
if (!container) throw new Error('harness.html is missing #root')
const root = createRoot(container)
flushSync(() => {
  root.render(<ChemexWorkbench adapter={adapter} />)
})
