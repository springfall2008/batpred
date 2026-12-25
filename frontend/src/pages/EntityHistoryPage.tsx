import { useCallback, useEffect, useState } from 'react'

import { FontAwesomeIcon } from '@fortawesome/react-fontawesome'
import { faArrowLeft, faRotate } from '@fortawesome/free-solid-svg-icons'

import EntityControl from '../components/EntityControl'
import { HistoryLineChart, HistoryTimelineChart } from '../components/EntityHistoryCharts'
import EntityHistoryTable from '../components/EntityHistoryTable'
import { HISTORY_DAYS, historyQuery, parseHistoryQuery, type EntityHistoryData } from '../utils/entityHistory'

import './EntityHistoryPage.css'

/** Chart and list the history of the entity in the page address, with a control to change it. */
export default function EntityHistoryPage() {
  const [{ selections, days }, setChoice] = useState(() => parseHistoryQuery(window.location.search))
  const [data, setData] = useState<EntityHistoryData | null>(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [revision, setRevision] = useState(0)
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
  const single = data?.entities.length === 1 ? data.entities[0] : null
  const hasHistory = Boolean(data && (data.charts.length || data.rows.length))

  return (
    <section className="entity-history-page" aria-busy={loading}>
      <header className="entity-history-header">
        <div>
          <a href="./entity"><FontAwesomeIcon icon={faArrowLeft} /> Entities</a>
          <h1>{single?.name ?? selections[0]?.entity_id}</h1>
          {single && <code>{single.entity_id}</code>}
        </div>
        <div className="entity-history-actions">
          <label>History <select value={days} onChange={(event) => { const next = Number(event.target.value); setChoice((current) => ({ ...current, days: next })) }}>
            {HISTORY_DAYS.map((option) => <option key={option} value={option}>{option} {option === 1 ? 'day' : 'days'}</option>)}
          </select></label>
          <button type="button" onClick={refresh} disabled={loading}><FontAwesomeIcon icon={faRotate} /> Refresh</button>
        </div>
      </header>

      {error && <div className="entity-history-error" role="alert">Unable to load the history: {error}</div>}
      {!data && !error && <p className="entity-history-message" role="status">Loading history…</p>}

      {single && (
        <div className="entity-history-card entity-history-current">
          <strong>{single.state === null ? 'Unavailable' : `${single.state}${single.unit ? ` ${single.unit}` : ''}`}</strong>
          {single.last_updated && <span>Updated {new Date(single.last_updated).toLocaleString()}</span>}
          <EntityControl entity={single} onSaved={refresh} />
          {Object.keys(single.attributes).length > 0 && (
            <details>
              <summary>Attributes</summary>
              <dl>{Object.entries(single.attributes).map(([name, value]) => <div key={name}><dt>{name}</dt><dd>{value}</dd></div>)}</dl>
            </details>
          )}
        </div>
      )}

      {data?.charts.map((chart) => (
        <section className="entity-history-card" key={chart.unit} aria-label={`History chart${chart.unit ? `, ${chart.unit}` : ''}`}>
          <h2>{data.charts.length > 1 && chart.unit ? `History (${chart.unit})` : 'History'}</h2>
          {chart.lines.length > 0 && <HistoryLineChart lines={chart.lines} unit={chart.unit} range={data} />}
          {chart.timelines.length > 0 && <HistoryTimelineChart timelines={chart.timelines} range={data} />}
        </section>
      ))}

      {data && data.rows.length > 0 && <EntityHistoryTable data={data} key={query} />}
      {data && !hasHistory && <p className="entity-history-message">No history was found. Home Assistant may not record this entity.</p>}
    </section>
  )
}
