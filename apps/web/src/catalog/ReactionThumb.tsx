/**
 * One reaction thumbnail for L3 (grid mode).
 *
 * The picture is a real `/chem/render` result, not a decorative glyph: when the
 * migrated entry has no molblock (`structure.state === 'unresolved'`, true for
 * every p05 entry) the card says so instead of drawing something plausible.
 */
import type { DataAdapter } from '../../../../contracts/v2/api'
import type { Participant, Reaction } from '../../../../contracts/v2/model'
import { svgDataUri } from '../evidence/svgData'
import { t, useLang } from '../i18n'
import { useAsyncData } from '../shell/useAsyncData'

/** First participant with a resolved `Mol`, preferring the product. */
export function pickStructure(reaction: Reaction): { participant: Participant; smiles: string | null } | null {
  const buckets = [reaction.products, reaction.reactants, reaction.reagents]
  for (const bucket of buckets) {
    for (const participant of bucket) {
      const value = participant.structure.value
      if (participant.structure.state === 'reported' && value && (value.canonical_smiles || value.molblock_v3000)) {
        return { participant, smiles: value.canonical_smiles }
      }
    }
  }
  return null
}

export function ReactionThumb({
  adapter, reaction, width = 240, height = 120,
}: {
  adapter: DataAdapter
  reaction: Reaction
  width?: number
  height?: number
}) {
  useLang() // re-render on language change
  const picked = pickStructure(reaction)
  const state = useAsyncData(
    `thumb:${reaction.reaction_id}:${reaction.version}:${width}x${height}`,
    async () => {
      // The hook runs before the early return below, so the loader has to tolerate
      // "no resolved structure" instead of dereferencing a null participant.
      if (!picked) return null
      const rendered = await adapter.render({
        project_id: reaction.project_id,
        paper_id: reaction.paper_id,
        structure: picked.participant.structure.value!,
        alignment: null,
        width,
        height,
      })
      return rendered.svg
    },
  )

  if (!picked) {
    return (
      <span className="cx-thumb cx-thumb-empty" data-testid="thumb-unresolved">
        {t('structure unresolved')}
        <span className="cx-thumb-note">{t('no molblock in the migrated entry')}</span>
      </span>
    )
  }
  if (state.status === 'error') {
    return (
      <span className="cx-thumb cx-thumb-empty" data-testid="thumb-error">
        {t('render failed')}
        <span className="cx-thumb-note">{state.error}</span>
      </span>
    )
  }
  if (state.status === 'loading' || !state.data) {
    return <span className="cx-thumb cx-thumb-loading" data-testid="thumb-loading" aria-busy="true" />
  }
  return (
    <img
      className="cx-thumb" data-testid="thumb-image"
      alt={picked.smiles
        ? t('Scheme for entry {label}: {smiles}', { label: reaction.entry_label, smiles: picked.smiles })
        : t('Scheme for entry {label}', { label: reaction.entry_label })}
      width={width} height={height}
      src={svgDataUri(state.data)}
    />
  )
}
