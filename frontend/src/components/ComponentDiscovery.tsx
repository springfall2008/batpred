import { useEffect, useState } from 'react'

import Modal from './Modal'
import DiscoveryFields, { discoveryText, type JsonValue } from './DiscoveryFields'

import './ComponentDiscovery.css'

type GlanceRow = { label: string, value: JsonValue, off: string[] | null }
type DiscoveryRecord = { device_id: string, section: string, glance: GlanceRow[], record: JsonValue }
type ComponentDiscoveryResponse = { name: string, display_name: string, meta: string, records: DiscoveryRecord[], error?: string }

/** Whether every item of a list is a plain value, so the list reads as chips. */
function isChipList(value: JsonValue): value is (string | number | boolean | null)[] {
  return Array.isArray(value) && value.every((item) => item === null || typeof item !== 'object')
}

/** One glance value: a list of plain values as chips (struck through when off), anything else as fields or text. */
function GlanceValue({ row }: { row: GlanceRow }) {
  if (isChipList(row.value)) {
    const off = new Set(row.off ?? [])
    return (
      <span className="discovery-chips">
        {row.value.map((item, index) => (
          <span className={`discovery-chip${off.has(String(item)) ? ' is-off' : ''}`} key={index} title={off.has(String(item)) ? 'Not supported' : undefined}>{discoveryText(item)}</span>
        ))}
      </span>
    )
  }
  if (row.value !== null && typeof row.value === 'object') return <DiscoveryFields value={row.value} />
  return <span>{discoveryText(row.value)}</span>
}

type ComponentDiscoveryProps = {
  componentId: string
  componentName: string
  onClose: () => void
}

/** Show what one component discovered: its status line, then each record's summary with the full record folded below. */
export default function ComponentDiscovery({ componentId, componentName, onClose }: ComponentDiscoveryProps) {
  const [data, setData] = useState<ComponentDiscoveryResponse | null>(null)
  const [error, setError] = useState('')

  useEffect(() => {
    let cancelled = false
    async function load() {
      try {
        const response = await fetch(`../api/components/discovery?name=${encodeURIComponent(componentId)}`, { cache: 'no-store' })
        const result = await response.json() as ComponentDiscoveryResponse
        if (!response.ok) throw new Error(result.error ?? `HTTP ${response.status}`)
        if (!cancelled) setData(result)
      } catch (reason) {
        if (!cancelled) setError(reason instanceof Error ? reason.message : 'Unable to load discovery info')
      }
    }
    // oxlint-disable-next-line react/set-state-in-effect -- initial API load
    load()
    return () => { cancelled = true }
  }, [componentId])

  return (
    <Modal title={`${data?.display_name ?? componentName} · discovery`} onClose={onClose} wide>
      {error && <div className="component-discovery-message is-error" role="alert">{error}</div>}
      {!data && !error && <p className="component-discovery-message">Loading…</p>}
      {data && (
        <div className="component-discovery">
          <p className="component-discovery-meta">{data.meta}</p>
          {data.records.map((record, index) => (
            <article className="component-discovery-record" key={`${record.device_id}-${index}`}>
              <h3>{record.device_id}<span>{record.section}</span></h3>
              <table>
                <tbody>
                  {record.glance.map((row, position) => (
                    <tr key={`${row.label}-${position}`}><th scope="row">{row.label}</th><td><GlanceValue row={row} /></td></tr>
                  ))}
                </tbody>
              </table>
              <details>
                <summary>Full record</summary>
                <DiscoveryFields value={record.record} />
              </details>
            </article>
          ))}
          <a className="component-discovery-link" href="./discovery">Open the full discovery page →</a>
        </div>
      )}
    </Modal>
  )
}
