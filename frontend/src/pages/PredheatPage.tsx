import { useCallback, useEffect, useState, type MouseEvent } from 'react'

import { FontAwesomeIcon } from '@fortawesome/react-fontawesome'
import { faMagnifyingGlass, faPlus, faXmark } from '@fortawesome/free-solid-svg-icons'

import ConfirmDialog from '../components/ConfirmDialog'
import EntityPicker from '../components/EntityPicker'
import PredheatSuggestions from '../components/PredheatSuggestions'
import { draftOf, predheatChanges, type Draft, type DraftValue, type PredheatCard, type PredheatData, type PredheatSetting } from '../utils/predheatSettings'
import { pollWhileVisible } from '../utils/polling'

import './ConfigPage.css'
import './AppsPage.css'
import './PredheatPage.css'

type SaveResult = { success: boolean, message?: string, errors?: Record<string, string>, restarting?: boolean }

const plural = (count: number, word: string) => `${count} ${word}${count === 1 ? '' : 's'}`

/** Entity names and numbers, which a phone must not capitalise or correct. */
const plainText = { type: 'text', autoComplete: 'off', autoCapitalize: 'none', autoCorrect: 'off', spellCheck: false } as const

/** Keep keyboard focus in the list when the row holding it is about to go. */
const focusAdd = (event: MouseEvent<HTMLElement>) => event.currentTarget.closest('.predheat-rows')?.querySelector<HTMLElement>('.predheat-add')?.focus()

type InputProps = { setting: PredheatSetting, value: DraftValue, invalid: boolean, onChange: (value: DraftValue) => void }

/** The control for one setting, named by its label and described by the text under it. */
function SettingInput({ setting, value, invalid, onChange }: InputProps) {
  // Which row is choosing an entity; a setting that holds only one uses row 0
  const [picking, setPicking] = useState<number | null>(null)
  const { name, type, label } = setting
  const describedBy = `predheat-${name}-help${invalid ? ` predheat-${name}-error` : ''}`
  const field = { id: `predheat-${name}`, 'aria-invalid': invalid, 'aria-describedby': describedBy }

  if (type === 'boolean') {
    return (
      <label className="switch-label">
        <input {...field} type="checkbox" role="switch" className="switch" aria-label={label} checked={value === true} onChange={(event) => onChange(event.target.checked)} />
        <span>{value ? 'On' : 'Off'}</span>
      </label>
    )
  }

  if (type === 'choice') {
    const text = String(value)
    const options = text && !setting.allowed?.includes(text) ? [text, ...setting.allowed ?? []] : setting.allowed ?? []
    return (
      <select {...field} value={text} onChange={(event) => onChange(event.target.value)}>
        <option value="">Default ({setting.choices?.[String(setting.default)] ?? String(setting.default)})</option>
        {options.map((option) => <option key={option} value={option}>{setting.choices?.[option] ?? option}</option>)}
      </select>
    )
  }

  if (type === 'table') {
    const points = value as [string, string][]
    const [from, to] = setting.columns ?? ['From', 'To']
    const change = (row: number, column: number, text: string) => onChange(points.map((point, index) => index === row ? (column ? [point[0], text] : [text, point[1]]) : point) as [string, string][])
    return (
      <div className="predheat-table predheat-rows" role="group" aria-label={label} aria-describedby={describedBy}>
        {points.length > 0 && <div className="predheat-point is-heading" aria-hidden="true"><span>{from}</span><span>{to}</span></div>}
        {points.map((point, row) => (
          <div className="predheat-point" key={row}>
            {[from, to].map((column, index) => <input key={column} {...plainText} aria-label={`${label} point ${row + 1}, ${column}`} aria-invalid={invalid} value={point[index]} onChange={(event) => change(row, index, event.target.value)} />)}
            <button type="button" className="button" aria-label={`Remove ${label} point ${row + 1}`} title="Remove" onClick={(event) => { if (row === points.length - 1) focusAdd(event); onChange(points.filter((_, index) => index !== row)) }}><FontAwesomeIcon icon={faXmark} /></button>
          </div>
        ))}
        <button type="button" className="button predheat-add" aria-label={`Add point to ${label}`} onClick={() => onChange([...points, ['', '']])}><FontAwesomeIcon icon={faPlus} /> Add point</button>
      </div>
    )
  }

  if (type === 'entity' || type === 'entity_list' || setting.sensor) {
    const isList = type === 'entity_list'
    const rows = isList ? (value as string[]).length ? value as string[] : [''] : [String(value)]
    const change = (row: number, text: string) => onChange(isList ? rows.map((entry, index) => index === row ? text : entry) : text)
    return (
      <div className="predheat-entities predheat-rows">
        {rows.map((entry, row) => {
          const rowLabel = isList && rows.length > 1 ? `${label} ${row + 1}` : label
          return (
            <div className="predheat-entity" key={row}>
              <input {...field} id={row ? undefined : field.id} {...plainText} required={setting.required && !row} aria-label={rowLabel === label ? undefined : rowLabel} value={entry} onChange={(event) => change(row, event.target.value)} />
              {setting.unit && <span>{setting.unit}</span>}
              <button type="button" className="button" aria-label={`Find an entity for ${rowLabel}`} title="Find an entity" onClick={() => setPicking(row)}><FontAwesomeIcon icon={faMagnifyingGlass} /></button>
              {isList && rows.length > 1 && <button type="button" className="button" aria-label={`Remove ${rowLabel}`} title="Remove" onClick={(event) => { if (row === rows.length - 1 || rows.length === 2) focusAdd(event); onChange(rows.filter((_, index) => index !== row)) }}><FontAwesomeIcon icon={faXmark} /></button>}
            </div>
          )
        })}
        {isList && <button type="button" className="button predheat-add" onClick={() => onChange([...rows, ''])}><FontAwesomeIcon icon={faPlus} /> Add sensor</button>}
        {picking !== null && <EntityPicker title={`Choose ${label.toLowerCase()}`} homeAssistant domain={setting.domain} chosen={rows} onClose={() => setPicking(null)} onChoose={(entity) => { change(picking, entity); setPicking(null) }} />}
      </div>
    )
  }

  return (
    <div className="predheat-number">
      <input {...field} {...plainText} value={String(value)} onChange={(event) => onChange(event.target.value)} />
      {setting.unit && <span>{setting.unit}</span>}
    </div>
  )
}

/** Change Predheat's settings as a group. One Save writes them all to apps.yaml and restarts Predbat once. */
export default function PredheatPage() {
  const [data, setData] = useState<PredheatData | null>(null)
  const [saved, setSaved] = useState<Draft>({})
  const [draft, setDraft] = useState<Draft>({})
  const [enabled, setEnabled] = useState(false)
  const [errors, setErrors] = useState<Record<string, string>>({})
  const [error, setError] = useState('')
  const [message, setMessage] = useState('')
  const [saving, setSaving] = useState(false)
  const [cards, setCards] = useState<PredheatCard[] | null>(null)
  const [suggesting, setSuggesting] = useState(false)
  const [confirming, setConfirming] = useState<'save' | 'discard' | null>(null)

  const load = useCallback(async () => {
    try {
      const response = await fetch('../api/predheat', { cache: 'no-store' })
      if (!response.ok) throw new Error(`HTTP ${response.status}`)
      const result = await response.json() as PredheatData
      const values = draftOf(result.settings)
      setData(result)
      setSaved(values)
      setDraft(values)
      setEnabled(result.enabled)
      setError('')
    } catch (reason) {
      setError(`Unable to load the Predheat settings: ${reason instanceof Error ? reason.message : 'unknown error'}`)
    }
  }, [])

  // oxlint-disable-next-line react/set-state-in-effect -- initial API load
  useEffect(() => { load() }, [load])

  // An extra on this page, so it is left out rather than reported when it can't be read
  useEffect(() => {
    const refresh = () => fetch('../api/predheat/summary', { cache: 'no-store' }).then((response) => response.json()).then((result) => setCards(result.cards ?? [])).catch(() => setCards((current) => current ?? []))
    refresh()
    // Predbat works them out again every 5 minutes
    return pollWhileVisible(refresh, 5 * 60 * 1000)
  }, [])

  // A refused save goes to the first setting to correct. Any other result shows at the top, out of sight of anyone who saved from further down
  useEffect(() => {
    const field = error && document.querySelector<HTMLElement>('.predheat-page [aria-invalid="true"]')
    if (field) {
      field.focus()
      field.scrollIntoView({ block: 'center' })
    } else if (error || message) window.scrollTo({ top: 0 })
  }, [error, message])

  const changes = data ? predheatChanges(data.settings, saved, draft) : {}
  const settingCount = Object.keys(changes).length
  const enabledChanged = data !== null && enabled !== data.enabled
  const changeCount = settingCount + (enabledChanged ? 1 : 0)

  // Until the cards arrive, blank ones for these settings hold their space, so that the page doesn't jump
  const has = (name: string) => String(saved[name] ?? '') !== ''
  const expected = !data?.enabled || !data.configured ? 0 : 3 + (has('heating_energy') ? 2 : 0) + (has('heat_delivered') && saved.mode !== 'gas' ? 2 : 0) + (has('hot_water_temperature') ? 1 : 0)
  const shown = !data ? [] : cards ?? Array<PredheatCard>(expected).fill({ label: '\u00a0', value: '\u00a0', detail: '\u00a0' })

  useEffect(() => {
    if (!changeCount) return
    const warn = (event: BeforeUnloadEvent) => event.preventDefault()
    window.addEventListener('beforeunload', warn)
    return () => window.removeEventListener('beforeunload', warn)
  }, [changeCount])

  function change(name: string, value: DraftValue) {
    setDraft((current) => ({ ...current, [name]: value }))
    setErrors((current) => Object.fromEntries(Object.entries(current).filter(([key]) => key !== name)))
    setMessage('')
  }

  function discard() {
    setDraft(saved)
    setEnabled(data?.enabled ?? false)
    setErrors({})
    setError('')
  }

  async function save() {
    setSaving(true)
    setError('')
    setMessage('')
    try {
      const response = await fetch('../api/predheat', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ changes, ...(enabledChanged ? { enabled } : {}) })
      })
      const result = await response.json() as SaveResult
      setErrors(result.errors ?? {})
      if (!result.success) throw new Error(result.message ?? `HTTP ${response.status}`)
      // Predbat holds the old settings until it restarts, so what was just saved is kept rather than loaded again
      setSaved(draft)
      setData((current) => current && { ...current, enabled, configured: true })
      setMessage(result.restarting ? 'Saved. Predbat is restarting to use the new settings.' : 'Saved.')
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : 'Unable to save the settings')
    } finally {
      setSaving(false)
    }
  }

  return (
    <section className="config-page apps-page predheat-page">
      <header className="config-page-header">
        <div><h1>Predheat</h1><p>Predicts how much energy your heating will use. It doesn’t control the heating.</p></div>
      </header>

      <div className="config-toolbar apps-toolbar">
        <label className="switch-label">
          <input type="checkbox" role="switch" className="switch" checked={enabled} disabled={!data || saving} onChange={(event) => { setEnabled(event.target.checked); setMessage('') }} />
          <strong>Predheat is {enabled ? 'on' : 'off'}</strong>
        </label>
        <button type="button" className="button" disabled={!data?.configured || saving} onClick={() => setSuggesting(true)}>Work out from my data</button>
        <div className="apps-save" role="group" aria-label="Pending changes">
          <span role="status">{saving ? 'Saving…' : changeCount ? plural(changeCount, 'unsaved change') : 'No unsaved changes'}</span>
          <button type="button" className="button" disabled={!changeCount || saving} onClick={() => setConfirming('discard')}>Discard</button>
          <button type="button" className="button is-primary" disabled={!changeCount || saving} onClick={() => settingCount ? setConfirming('save') : save()}>Save</button>
        </div>
      </div>

      {error && <div className="config-error" role="alert">{error} {!data && <button type="button" className="button" onClick={load}>Retry</button>}</div>}
      {message && <div className="config-empty" role="status">{message}</div>}
      {data && !data.configured && <div className="config-empty">Predheat isn’t set up yet. Choose the weather forecast, outdoor and indoor temperature sensors, describe your heating, then turn Predheat on and save.</div>}
      {shown.length > 0 && (
        <dl className="predheat-summary" aria-hidden={!cards} aria-label="What Predheat has worked out">
          {shown.map(({ label, value, detail }, index) => <div key={index}><dt>{label}</dt><dd><strong>{value}</strong>{detail && <small>{detail}</small>}</dd></div>)}
        </dl>
      )}
      {data && <p className="apps-guide">Change as many settings as required, then save them together. They are written to the <code>predheat</code> section of apps.yaml and Predbat restarts once. Leave a setting empty to use its default. Most number settings can also take a Home Assistant entity.</p>}

      {!data ? !error && <div className="config-empty">Loading settings…</div> : (
        <div className="config-groups" key="settings">
          {data.sections.map((section) => (
            <section className="config-group" key={section.id} aria-labelledby={`predheat-section-${section.id}`}>
              <header><h2 id={`predheat-section-${section.id}`}>{section.title}</h2></header>
              {data.settings.filter((setting) => setting.section === section.id).map((setting) => {
                const problem = errors[setting.name]
                const hasDefault = setting.default !== undefined && setting.type !== 'choice' && setting.type !== 'boolean'
                return (
                  <div className={`apps-setting ${problem ? 'has-error' : ''} ${setting.name in changes ? 'is-changed' : ''}`} key={setting.name}>
                    <div className="apps-setting-name">
                      <strong>{setting.type === 'table' ? setting.label : <label htmlFor={`predheat-${setting.name}`}>{setting.label}</label>}{setting.required && <em> (required)</em>}</strong>
                      <small id={`predheat-${setting.name}-help`}>{setting.description}{hasDefault && ` Default: ${setting.default}.`}</small>
                      {problem && <span className="config-item-error" id={`predheat-${setting.name}-error`}>{problem}</span>}
                    </div>
                    <SettingInput setting={setting} value={draft[setting.name]} invalid={Boolean(problem)} onChange={(value) => change(setting.name, value)} />
                  </div>
                )
              })}
            </section>
          ))}
        </div>
      )}

      {suggesting && data && <PredheatSuggestions settings={data.settings} draft={draft} unsaved={changeCount > 0} onClose={() => setSuggesting(false)} onUse={(values) => Object.entries(values).forEach(([name, value]) => change(name, value))} />}
      {confirming === 'save' && <ConfirmDialog title="Save changes" confirmLabel="Save" onConfirm={save} onClose={() => setConfirming(null)}><p>Save {plural(changeCount, 'change')}? Predbat will restart.</p></ConfirmDialog>}
      {confirming === 'discard' && <ConfirmDialog title="Discard changes" confirmLabel="Discard" onConfirm={discard} onClose={() => setConfirming(null)}><p>Discard {plural(changeCount, 'unsaved change')}?</p></ConfirmDialog>}
    </section>
  )
}
