/**
 * W2-B · Ketcher editor contracts.
 *
 * Everything here is a *seam*: the dialog never imports Ketcher directly, so the
 * heavy editor can be lazy-loaded in production and replaced by a fake in jsdom.
 * The concrete Ketcher binding lives in `ketcherCanvas.tsx` (dynamic import) and
 * the network side is injected as plain functions, which keeps the dialog
 * testable without a browser or a chemistry engine.
 */
import type {
  ClipboardPayload, Edit, Mol, StructureCandidate,
} from '../../../../contracts/v2/model'

/** The only edit kind this editor produces: `{kind:"structure", participant_id, value}`. */
export type StructureEdit = Extract<Edit, { kind: 'structure' }>

/** Subset of the `ketcher-core` `Ketcher` API the dialog actually uses. */
export interface KetcherApi {
  setMolecule(structure: string): Promise<unknown>
  getMolfile(version: 'v3000'): Promise<string>
  getSmiles(): Promise<string>
}

export interface KetcherHandle {
  destroy(): void
}

export interface KetcherMountOptions {
  /** Starting molblock, handed to `setMolecule` inside `onInit`. */
  block: string
  /** Base URL of the staged static resources (`/ketcher/` by default). */
  staticResourcesUrl: string
  onReady(api: KetcherApi): void
  onError(error: unknown): void
}

/**
 * Mounts the real editor into `host`. Resolves once React has rendered; the
 * `onReady` callback reports when Indigo is up and `setMolecule` has been called.
 */
export type KetcherLoader = (host: HTMLElement, options: KetcherMountOptions) => Promise<KetcherHandle>

/** `POST /api/v2/chem/parse` — injected as `adapter.parseStructure` in production. */
export type ParseStructureFn = (input: ClipboardPayload) => Promise<StructureCandidate>

/** What the dialog asks the deck to write; the deck owns the `ReviewCommand`. */
export interface StructureEditSubmission {
  edit: StructureEdit
  candidate: StructureCandidate
  /** Exact molblock the reviewer saved (V3000), kept for the draft. */
  sourceBlock: string
  /** Version the reviewer saw when the dialog opened, for optimistic concurrency. */
  expectedVersion: number
}

/**
 * W1-B's submit channel. Injected as a prop: the deck keeps ownership of the
 * claim, `client_op_id`, `expected_version` and the single write entry point.
 * Rejecting with a `ChemexApiError` (or any `Error`) keeps the draft.
 */
export type SubmitStructureEdit = (submission: StructureEditSubmission) => Promise<void>

/** Server-side depiction of the *current* mol, rendered on the left pane. */
export type RenderStructureFn = (structure: Mol) => Promise<string>

/** A structure handed to `loadCandidate` — paste, native clipboard, or OCSR. */
export type CandidateSource = 'paste' | 'native' | 'ocsr' | 'manual'
