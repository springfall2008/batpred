import { useEffect, useState } from 'react'

import Modal from './Modal'
import { draftText, type Draft, type PredheatSetting, type PredheatSuggestion } from '../utils/predheatSettings'

type Props = {
  settings: PredheatSetting[]
  draft: Draft
  unsaved: boolean
  onUse: (values: Draft) => void
  onClose: () => void
}

/** Settings worked out from the history in Home Assistant, to fill in on the page. Nothing is saved from here. */
export default function PredheatSuggestions({ settings, draft, unsaved, onUse, onClose }: Props) {
  const [suggestions, setSuggestions] = useState<PredheatSuggestion[] | null>(null)
  const [error, setError] = useState('')
  const [chosen, setChosen] = useState<string[]>([])

  useEffect(() => {
    let closed = false
    async function load() {
      try {
        const response = await fetch('../api/predheat/suggestions', { cache: 'no-store' })
        const result = await response.json() as { suggestions?: PredheatSuggestion[], message?: string }
        if (!result.suggestions) throw new Error(result.message ?? `HTTP ${response.status}`)
        if (!closed) setSuggestions(result.suggestions)
      } catch (reason) {
        if (!closed) setError(reason instanceof Error ? reason.message : 'Unable to work out the settings')
      }
    }
    load()
    return () => { closed = true }
  }, [])

  function use() {
    onUse(Object.fromEntries((suggestions ?? []).flatMap(({ name, value }) => value !== undefined && chosen.includes(name) ? [[name, value]] : [])))
    onClose()
  }

  return (
    <Modal
      title="Work out from my data"
      onClose={onClose}
      footer={
        <>
          <button type="button" onClick={onClose}>Cancel</button>
          <button type="button" className="is-primary" disabled={!chosen.length} onClick={use}>Use selected</button>
        </>
      }
    >
      <p>Choose which values to fill in on the page. Nothing changes until you save.{unsaved && ' These use your saved settings, not the changes you haven’t saved yet.'}</p>
      {error && <p role="alert">{error}</p>}
      {!error && !suggestions && <p role="status">Reading your history…</p>}
      {suggestions && (
        <ul className="predheat-suggestions">
          {suggestions.map(({ name, value, basis, problem }) => {
            const setting = settings.find((entry) => entry.name === name)
            const label = setting?.label ?? name
            return (
              <li key={name}>
                {value === undefined ? <><strong>{label}</strong><small>{problem}</small></> : (
                  <label>
                    <input type="checkbox" checked={chosen.includes(name)} onChange={(event) => setChosen(event.target.checked ? [...chosen, name] : chosen.filter((entry) => entry !== name))} />
                    <span>
                      <strong>{label}</strong>
                      <span>{draftText(value, setting?.unit)} <small>(now {draftText(draft[name], setting?.unit) || (setting?.default === undefined ? 'not set' : `default, ${setting.default}`)})</small></span>
                      <small>{basis}</small>
                    </span>
                  </label>
                )}
              </li>
            )
          })}
        </ul>
      )}
    </Modal>
  )
}
