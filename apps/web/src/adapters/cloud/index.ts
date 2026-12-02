/** Public surface of the cloud adapter for the collaboration shell and tests. */
export { CloudAdapter, type CloudAdapterOptions } from './CloudAdapter'
export {
  CHEMISTRY_OUTAGE_CODES, ChemistryGate, isChemistryOutage, type ChemistryOperation,
} from './chemistry'
export {
  describeProgress, fetchCollabSnapshot, heldByOthers, parseCollabSnapshot, projectProgress,
  type ClaimHolder, type CollabSnapshot, type PaperLeaseView, type ProjectProgress,
} from './collab'
export {
  DEFAULT_BACKOFF, LiveStream, backoffDelay, liveSocketUrl, parseLiveFrame,
  type LiveBackoff, type LivePhase, type LiveSocketFactory, type LiveSocketLike,
  type LiveStreamOptions,
} from './live'
export {
  createPatchDownload, describePatch, patchFilename, summarizePatch,
  type DownloadEnvironment, type PatchDownload, type PatchSummary,
} from './patch'
export {
  CloudSignalHub,
  type ChemistryHealth, type CloudSignal, type CloudState, type ConflictState,
  type LeaseState, type LiveStatus,
} from './signals'
