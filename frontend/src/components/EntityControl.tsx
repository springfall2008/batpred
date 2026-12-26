import { useState, type FormEvent } from 'react'

import type { HistoryEntity } from '../utils/entityHistory'
import { parseNumberInput } from '../utils/numberInput'

import '../pages/ConfigPage.css'

/** Change a switch, number or select. onSaved is called once Predbat has accepted the new value. */
export default function EntityControl({ entity, onSaved }: { entity: HistoryEntity, onSaved: () => void }) {
  // The value last sent, shown until the entity is next loaded
  const [sent, setSent] = useState<{ entity: HistoryEntity, value: string } | null>(null)
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState('')
  const { control } = entity
  if (!control) return null

  const value = sent?.entity === entity ? sent.value : entity.state ?? ''
  const { type, min, max, step, options } = control

  async function save(next: string) {
    setSaving(true)
    setError('')
    setSent({ entity, value: next })
    try {
      const response = await fetch('../api/entity', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ entity_id: entity.entity_id, value: next })
      })
      if (!response.ok) throw new Error((await response.json().catch(() => ({})) as { error?: string }).error ?? `HTTP ${response.status}`)
      onSaved()
    } catch (reason) {
      setSent(null)
      setError(reason instanceof Error ? reason.message : 'Unknown error')
    } finally {
      setSaving(false)
    }
  }

  function submitNumber(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const next = parseNumberInput(String(new FormData(event.currentTarget).get('value')))
    if (next === null || (min !== null && next < min) || (max !== null && next > max)) {
      const limits = [min !== null && `at least ${min}`, max !== null && `at most ${max}`].filter(Boolean).join(' and ')
      setError(`Enter a number${limits && ` of ${limits}`}.`)
      return
    }
    save(String(next))
  }

  const isOn = ['on', 'true', '1'].includes(value.toLowerCase())
  return (
    <div className="entity-control">
      {type === 'toggle' && (
        <label className="switch-label">
          <input type="checkbox" className="switch" aria-label={entity.name} checked={isOn} disabled={saving} onChange={(event) => save(event.target.checked ? 'on' : 'off')} />
          <span>{isOn ? 'On' : 'Off'}</span>
        </label>
      )}
      {type === 'select' && (
        <select aria-label={entity.name} value={value} disabled={saving} onChange={(event) => save(event.target.value)}>
          {/* A state that is not one of the options is still shown, rather than the first option in its place */}
          {[...options.includes(value) ? [] : [value], ...options].map((option) => <option key={option} value={option}>{option || 'None'}</option>)}
        </select>
      )}
      {type === 'number' && (
        // The browser's own check is off: it refuses a value between steps, which Predbat accepts
        <form noValidate onSubmit={submitNumber}>
          <input type="number" name="value" aria-label={entity.name} autoComplete="off" key={value} defaultValue={value} min={min ?? undefined} max={max ?? undefined} step={step ?? undefined} disabled={saving} />
          {entity.unit && <span>{entity.unit}</span>}
          <button type="submit" className="button" disabled={saving}>Update</button>
        </form>
      )}
      {error && <span className="entity-control-error" role="alert">Not saved. {error}</span>}
    </div>
  )
}
