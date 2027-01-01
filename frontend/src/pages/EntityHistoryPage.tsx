import { useCallback, useEffect, useState } from 'react'

import { FontAwesomeIcon } from '@fortawesome/react-fontawesome'
import { faArrowLeft, faPlus, faRotate } from '@fortawesome/free-solid-svg-icons'

import { HistoryLineChart, HistoryTimelineChart } from '../components/EntityHistoryCharts'
import EntityHistoryCard from '../components/EntityHistoryCard'
import EntityHistoryTable from '../components/EntityHistoryTable'
import EntityPicker from '../components/EntityPicker'
import { HISTORY_DAYS, historyCsv, historyQuery, parseHistoryQuery, type EntityHistoryData, type EntitySelection } from '../utils/entityHistory'

import './EntityHistoryPage.css'

/** Save text as a file from the browser. */
function download(text: string, type: string, name: string) {
  const link = document.createElement('a')
  link.href = URL.createObjectURL(new Blob([text], { type }))
  link.download = name
  link.click()
  URL.revokeObjectURL(link.href)
}

/** Chart and list the history of the entities and attributes in the page address, with controls to change them. */
export default function EntityHistoryPage() {
  const [{ selections, days }, setChoice] = useState(() => parseHistoryQuery(window.location.search))
  const [data, setData] = useState<EntityHistoryData | null>(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [revision, setRevision] = useState(0)
  const [picking, setPicking] = useState(false)
  const query = historyQuery(selections, days)

  useEffect(() => {
    // Keep the choice in the address, so that a reload or a shared link shows the same page
    window.history.replaceState(null, '', `?${query}`)
    let cancelled = false
    async function load() {
      setLoading(true)
      try {
        const response = await fetch(`../api/entity_history?${query}`, { cache: 'no-store' })
        const result = await response.json().catch(() => ({})) as EntityHistoryData & { error?: string }
        if (!response.ok) throw new Error(result.error ?? `HTTP ${response.status}`)
        if (cancelled) return
        setData(result)
        setError('')
      } catch (reason) {
        if (!cancelled) setError(reason instanceof Error ? reason.message : 'Unknown error')
      } finally {
        if (!cancelled) setLoading(false)
      }
    }
    load()
    return () => { cancelled = true }
  }, [query, revision])

  const refresh = useCallback(() => setRevision((current) => current + 1), [])
  const select = (next: EntitySelection[]) => setChoice((current) => ({ ...current, selections: next }))
  const chosen = [...new Set(selections.map(({ entity_id }) => entity_id))]
  const single = chosen.length === 1 ? chosen[0] : null
  const name = single && data?.entities.find(({ entity_id }) => entity_id === single)?.name
  const hasHistory = Boolean(data && (data.charts.length || data.rows.length))

  return (
    <section className="entity-history-page" aria-busy={loading}>
      <header className="entity-history-header">
        <div>
          <a href="./entity"><FontAwesomeIcon icon={faArrowLeft} /> Entities</a>
          <h1>{single ? name ?? single : `${chosen.length} entities`}</h1>
          {name && name !== single && <code>{single}</code>}
        </div>
        <div className="entity-history-actions">
          <label>History <select value={days} onChange={(event) => { const next = Number(event.target.value); setChoice((current) => ({ ...current, days: next })) }}>
            {HISTORY_DAYS.map((option) => <option key={option} value={option}>{option} {option === 1 ? 'day' : 'days'}</option>)}
          </select></label>
          <button type="button" className="button" onClick={() => setPicking(true)}><FontAwesomeIcon icon={faPlus} /> Add entity</button>
          <button type="button" className="button" onClick={refresh} disabled={loading}><FontAwesomeIcon icon={faRotate} /> Refresh</button>
        </div>
      </header>

      {error && <div className="entity-history-error" role="alert">Unable to load the history: {error}</div>}
      {!data && !error && <p className="entity-history-message" role="status">Loading history…</p>}

      {data?.entities.map((entity) => <EntityHistoryCard key={entity.entity_id} entity={entity} selections={selections} onSelect={select} onSaved={refresh} timezone={data.timezone} />)}

      {data?.charts.map((chart) => (
        <section className="entity-history-card" key={chart.unit} aria-label={`History chart${chart.unit ? `, ${chart.unit}` : ''}`}>
          <h2>{data.charts.length > 1 && chart.unit ? `History (${chart.unit})` : 'History'}</h2>
          {chart.lines.length > 0 && <HistoryLineChart lines={chart.lines} unit={chart.unit} range={data} />}
          {chart.timelines.length > 0 && <HistoryTimelineChart timelines={chart.timelines} range={data} />}
        </section>
      ))}

      {data && data.rows.length > 0 && <EntityHistoryTable data={data} onDownload={() => download(historyCsv(data), 'text/csv', 'entity_history.csv')} key={query} />}
      {data && !hasHistory && <p className="entity-history-message">No history was found. Home Assistant may not record this entity.</p>}
      {picking && <EntityPicker chosen={chosen} onClose={() => setPicking(false)} onChoose={(entity_id) => { select([...selections, { entity_id, attribute: null }]); setPicking(false) }} />}
    </section>
  )
}
