import Popup from '../components/Popup'
import { useCallback, useEffect, useMemo, useState } from 'react'

import { FontAwesomeIcon } from '@fortawesome/react-fontawesome'
import { faCircleInfo, faRotate } from '@fortawesome/free-solid-svg-icons'

import { CONFIG_GROUPS, configGroup } from '../utils/configGroups'
import { parseNumberInput } from '../utils/numberInput'
import { analyseTariff, type TariffAnalysis } from '../utils/tariffHelper'
import type { RatesChartData } from '../types/charts'

import './ConfigPage.css'

type ConfigItem = {
  name: string
  friendly_name: string
  description: string
  entity: string
  type: string
  value: string | number | boolean
  default: string | number | boolean
  unit: string
  min: number | null
  max: number | null
  step: number | null
  options: Array<string | number>
}

/** A setting's value in words: On and Off as the switches show, and a dash for nothing. */
function settingText(value: string | number | boolean | null | undefined, unit = '') {
  if (value === null || value === undefined || value === '') return '—'
  if (typeof value === 'boolean') return value ? 'On' : 'Off'
  return `${value} ${unit}`.trim()
}

/** Edit the live Home Assistant controls generated from Predbat configuration. */
export default function ConfigPage({ onUpdatePendingChange }: { onUpdatePendingChange: (pending: boolean) => void }) {
  const [items, setItems] = useState<ConfigItem[]>([])
  const [search, setSearch] = useState('')
  const [loading, setLoading] = useState(true)
  const [saving, setSaving] = useState<ReadonlySet<string>>(new Set())
  const [error, setError] = useState('')
  const [numberError, setNumberError] = useState({ entity: '', message: '' })
  const [validationErrors, setValidationErrors] = useState<Record<string, string>>({})
  const [tariff, setTariff] = useState<TariffAnalysis | null>(null)
  const [tariffError, setTariffError] = useState('')
  const [tariffSelection, setTariffSelection] = useState<Set<string>>(new Set())
  const [tariffMessage, setTariffMessage] = useState('')

  const load = useCallback(async () => {
    setLoading(true)
    setError('')
    setTariff(null)
    setTariffError('')
    try {
      const response = await fetch('../api/config', { cache: 'no-store' })
      if (!response.ok) throw new Error(`HTTP ${response.status}`)
      const data = await response.json() as { items: ConfigItem[], errors?: Record<string, string> }
      setItems(data.items)
      setValidationErrors(data.errors ?? {})
      setError('')

      try {
        const ratesResponse = await fetch('../api/chart_data?chart=rates', { cache: 'no-store' })
        if (!ratesResponse.ok) throw new Error(`HTTP ${ratesResponse.status}`)
        const rates = await ratesResponse.json() as RatesChartData
        const analysis = analyseTariff(data.items, rates)
        setTariff(analysis)
        setTariffSelection(new Set(analysis?.suggestions.map(({ name }) => name) ?? []))
        setTariffError(analysis ? '' : 'Predbat has not published enough future import-rate data to identify the tariff.')
      } catch (reason) {
        setTariff(null)
        setTariffError(reason instanceof Error ? reason.message : 'Unable to analyse tariff rates')
      }
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : 'Unable to load configuration')
      setTariffError('Tariff analysis is unavailable because configuration could not be loaded. Use Refresh to try again.')
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => {
    // oxlint-disable-next-line react/set-state-in-effect -- initial API load
    load()
  }, [load])

  async function postChanges(changes: Array<{ item: ConfigItem, value: string | number | boolean }>) {
    const body = new URLSearchParams()
    changes.forEach(({ item, value }) => body.set(item.entity.replace('.', '__'), item.type === 'switch' ? (value ? 'on' : 'off') : String(value)))
    const response = await fetch('../api/config', { method: 'POST', body })
    if (!response.ok) throw new Error(`HTTP ${response.status}`)
  }

  function markSaving(key: string, busy: boolean) {
    setSaving((current) => {
      const next = new Set(current)
      if (busy) next.add(key)
      else next.delete(key)
      return next
    })
  }

  /** Save one setting; false means Predbat refused it or could not be reached. */
  async function save(item: ConfigItem, value: string | number | boolean): Promise<boolean> {
    markSaving(item.entity, true)
    setError('')
    if (item.name === 'update') onUpdatePendingChange(true)
    try {
      await postChanges([{ item, value }])
      setItems((current) => current.map((entry) => entry.entity === item.entity ? { ...entry, value } : entry))
      return true
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : 'Unable to save configuration')
      return false
    } finally {
      markSaving(item.entity, false)
      if (item.name === 'update') onUpdatePendingChange(false)
    }
  }

  async function saveNumber(item: ConfigItem, input: HTMLInputElement) {
    const value = parseNumberInput(input.value)
    setNumberError({ entity: '', message: '' })
    if (value === Number(item.value)) return
    if (value === null || (item.min !== null && value < item.min) || (item.max !== null && value > item.max)) {
      input.value = String(Number(item.value))
      const limits = [item.min !== null && `at least ${item.min}`, item.max !== null && `at most ${item.max}`].filter(Boolean).join(' and ')
      setNumberError({ entity: item.entity, message: `Not saved. Enter a number${limits && ` of ${limits}`}.` })
      return
    }
    if (!await save(item, value)) input.value = String(Number(item.value))
  }

  async function applyTariffSuggestions() {
    if (!tariff) return
    const changes = tariff.suggestions
      .filter(({ name }) => tariffSelection.has(name))
      .flatMap((suggestion) => {
        const item = items.find(({ name }) => name === suggestion.name)
        return item ? [{ item, value: suggestion.value }] : []
      })
    if (!changes.length) return

    markSaving('tariff-helper', true)
    setError('')
    setTariffMessage('')
    try {
      await postChanges(changes)
      setTariffMessage(`Applied ${changes.length} reviewed ${changes.length === 1 ? 'change' : 'changes'}.`)
      await load()
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : 'Unable to apply tariff suggestions')
    } finally {
      markSaving('tariff-helper', false)
    }
  }

  function toggleTariffSuggestion(name: string) {
    setTariffSelection((current) => {
      const next = new Set(current)
      if (next.has(name)) next.delete(name)
      else next.add(name)
      return next
    })
  }

  const visibleItems = useMemo(() => {
    const query = search.trim().toLowerCase()
    if (!query) return items
    return items.filter((item) => `${item.friendly_name} ${item.entity} ${item.type}`.toLowerCase().includes(query))
  }, [items, search])
  const groupedItems = CONFIG_GROUPS.map((group) => ({
    group,
    items: visibleItems.filter((item) => configGroup(item.name) === group)
  })).filter(({ items: groupItems }) => groupItems.length)

  return (
    <section className="config-page">
      <header className="config-page-header">
        <div><h1>Config</h1><p>Live Predbat controls exposed through Home Assistant.</p></div>
        <button type="button" className="button" onClick={load}><FontAwesomeIcon icon={faRotate} /> Refresh</button>
      </header>

      <div className="config-toolbar">
        <input type="search" name="search" autoComplete="off" value={search} placeholder="Filter settings…" aria-label="Filter settings" onChange={(event) => setSearch(event.target.value)} />
        <span>{visibleItems.length} of {items.length} settings</span>
      </div>

      <section className="tariff-helper" aria-labelledby="tariff-helper-heading">
        <header><div><h2 id="tariff-helper-heading">Tariff helper</h2><p>Predbat reviews your current controls and the next 48 hours of import and export prices. Nothing changes until you apply the selected suggestions.</p></div>{tariff && <strong>{tariff.profile}</strong>}</header>
        {tariff ? <>
          <div className="tariff-helper-rates">
            <span>Import range <b>{tariff.importMin.toFixed(1)}–{tariff.importMax.toFixed(1)} {tariff.unit}</b></span>
            <span>Export range <b>{tariff.exportMin === null ? 'Unavailable' : `${tariff.exportMin.toFixed(1)}–${tariff.exportMax?.toFixed(1)} ${tariff.unit}`}</b></span>
          </div>
          {tariff.suggestions.length ? <div className="tariff-helper-review">
            {tariff.suggestions.map((suggestion) => {
              const item = items.find(({ name }) => name === suggestion.name)
              return <label key={suggestion.name}>
                <input type="checkbox" checked={tariffSelection.has(suggestion.name)} disabled={saving.has('tariff-helper')} onChange={() => toggleTariffSuggestion(suggestion.name)} />
                <span><strong>{item?.friendly_name ?? suggestion.name}</strong><small>{settingText(suggestion.current)} → {settingText(suggestion.value)} · {suggestion.reason}</small></span>
              </label>
            })}
            <button type="button" className="button is-primary" disabled={saving.has('tariff-helper') || !tariffSelection.size} onClick={applyTariffSuggestions}>{saving.has('tariff-helper') ? 'Applying…' : `Apply ${tariffSelection.size} selected`}</button>
          </div> : <p className="tariff-helper-result">Your available controls already match the suggested settings for this tariff.</p>}
          {tariffMessage && <p className="tariff-helper-result" role="status">{tariffMessage}</p>}
        </> : <p className="tariff-helper-result">{tariffError || 'Analysing tariff…'}</p>}
      </section>

      {error && <div className="config-error" role="alert">Unable to update configuration: {error}</div>}
      {Object.keys(validationErrors).length > 0 && (
        <div className="config-validation-errors" role="alert">
          <strong>Predbat found {Object.keys(validationErrors).length} {Object.keys(validationErrors).length === 1 ? 'error' : 'errors'} in apps.yaml</strong>
          <ul>
            {Object.entries(validationErrors).map(([name, message]) => <li key={name}><b>{name}</b>: {message}</li>)}
          </ul>
          <a href="./apps">Open apps.yaml settings</a>
        </div>
      )}
      {loading ? <div className="config-empty">Loading configuration…</div> : (
        <div className="config-groups">
          {groupedItems.map(({ group, items: groupItems }) => <section className="config-group" key={group}>
            <header><h2>{group}</h2><span>{groupItems.length} settings</span></header>
            <div className="config-table-wrap"><table className="config-table">
              <thead><tr><th>Setting</th><th>Current</th><th>Default</th><th>Control</th></tr></thead>
              <tbody>
              {groupItems.map((item) => {
                const changed = String(item.value) !== String(item.default)
                const disabled = saving.has(item.entity) || saving.has('tariff-helper')
                return (
                  <tr key={item.entity} className={validationErrors[item.name] ? 'has-error' : ''}>
                    <td><div className="config-setting-name"><strong>{item.friendly_name}</strong>{item.description && <button type="button" className="config-help" aria-label={`Help for ${item.friendly_name}`} aria-describedby={`config-help-${item.name}`}><FontAwesomeIcon icon={faCircleInfo} /><Popup id={`config-help-${item.name}`} className="config-help-popup">{item.description}</Popup></button>}</div><small><a href={`./entity?entity_id=${encodeURIComponent(item.entity)}`} title="History">{item.entity}</a></small>{validationErrors[item.name] && <span id={`config-error-${item.name}`} className="config-item-error">{validationErrors[item.name]}</span>}</td>
                    <td className={changed ? 'is-changed' : ''}><span className="config-mobile-label">Current: </span>{settingText(item.value, item.unit)}</td>
                    <td><span className="config-mobile-label">Default: </span>{settingText(item.default, item.unit)}</td>
                    <td>
                      {item.type === 'switch' ? (
                        <label className="switch-label">
                          <input type="checkbox" className="switch" aria-label={item.friendly_name} aria-invalid={Boolean(validationErrors[item.name])} aria-describedby={validationErrors[item.name] ? `config-error-${item.name}` : undefined} checked={Boolean(item.value)} disabled={disabled} onChange={(event) => save(item, event.target.checked)} />
                          <span>{settingText(Boolean(item.value))}</span>
                        </label>
                      ) : item.type === 'select' ? (
                        <select name={item.name} aria-label={item.friendly_name} aria-invalid={Boolean(validationErrors[item.name])} aria-describedby={validationErrors[item.name] ? `config-error-${item.name}` : undefined} autoComplete="off" value={String(item.value)} disabled={disabled} onChange={(event) => save(item, event.target.value)}>
                          {item.options.map((option) => <option key={String(option)} value={String(option)}>{String(option) || 'None'}</option>)}
                        </select>
                      ) : item.type === 'input_number' || item.type === 'number' ? (
                        <input type="number" name={item.name} aria-label={item.friendly_name} aria-invalid={Boolean(validationErrors[item.name])} aria-describedby={validationErrors[item.name] ? `config-error-${item.name}` : undefined} autoComplete="off" defaultValue={Number(item.value)} min={item.min ?? undefined} max={item.max ?? undefined} step={item.step ?? undefined} disabled={disabled} onBlur={(event) => void saveNumber(item, event.target)} />
                      ) : <span>{settingText(item.value)}</span>}
                      {numberError.entity === item.entity && <span className="config-item-error" role="alert">{numberError.message}</span>}
                    </td>
                  </tr>
                )
              })}
              </tbody>
            </table></div>
          </section>)}
          {!visibleItems.length && !error && <div className="config-empty">{items.length ? 'No settings match that filter.' : 'No configuration settings are available.'}</div>}
        </div>
      )}
    </section>
  )
}
