import { useState } from 'react'
import type { Conditions } from '../../../../contracts/v2/model'

const REQUIRED: (keyof Conditions)[] = [
  'temperature', 'time', 'concentration', 'atmosphere', 'scale', 'solvents',
  'equivalents', 'catalysts', 'additives', 'other',
]

/** Explicit JSON editing preserves the frozen Field<T> evidence/origin wrappers. */
export function ConditionsEditor({
  value,
  pending = false,
  onCancel,
  onSave,
}: {
  value: Conditions
  pending?: boolean
  onCancel: () => void
  onSave: (value: Conditions) => Promise<void>
}) {
  const [text, setText] = useState(() => JSON.stringify(value, null, 2))
  const [error, setError] = useState<string | null>(null)
  const save = async () => {
    try {
      const parsed = JSON.parse(text) as Partial<Conditions>
      if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) throw new Error('Conditions must be a JSON object.')
      const missing = REQUIRED.filter((key) => !(key in parsed))
      if (missing.length) throw new Error(`Missing condition fields: ${missing.join(', ')}`)
      setError(null)
      await onSave(parsed as Conditions)
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : String(caught))
    }
  }
  return (
    <section data-testid="conditions-editor" aria-label="Edit conditions">
      <p className="cx-muted">Edit the complete Conditions object; evidence ids and field origins are preserved in JSON.</p>
      <textarea
        data-testid="conditions-json" aria-label="Conditions JSON" rows={18} cols={64}
        value={text} disabled={pending}
        onChange={(event) => setText(event.target.value)}
      />
      {error ? <p role="alert" className="deck-failure" data-testid="conditions-error">{error}</p> : null}
      <div>
        <button type="button" className="cx-btn cx-btn-primary" data-testid="conditions-save" disabled={pending} onClick={() => void save()}>
          {pending ? 'Saving…' : 'Save conditions'}
        </button>
        <button type="button" className="cx-btn" data-testid="conditions-cancel" disabled={pending} onClick={onCancel}>Cancel</button>
      </div>
    </section>
  )
}
