import { formatPlanTime } from '../utils/planTime'

import './DiscoveryFields.css'

export type JsonValue = null | boolean | number | string | JsonValue[] | { [key: string]: JsonValue }

const WORDS: Record<string, string> = { ok: 'OK', no_report: 'Not reported yet', not_started: 'Not started', load_error: 'Failed to load' }

/** A plain value in words, with times on the local clock. */
export function discoveryText(value: string | number | boolean | null | undefined) {
  if (value === null || value === undefined || value === '') return '—'
  if (typeof value === 'boolean') return value ? 'Yes' : 'No'
  const text = String(value)
  if (/^\d{4}-\d\d-\d\dT\d\d:\d\d/.test(text) && !Number.isNaN(Date.parse(text))) return formatPlanTime(text, undefined, { dateStyle: 'medium', timeStyle: 'short' })
  return Object.hasOwn(WORDS, text) ? WORDS[text] : text
}

/** A field name as a label: underscores as spaces, first letter capitalised. */
function fieldLabel(value: string) {
  return value.replaceAll('_', ' ').replace(/^./, (letter) => letter.toUpperCase())
}

/** Render a discovery value of any shape: mappings as labelled rows, lists as tokens, scalars as text. */
export default function DiscoveryFields({ value }: { value: JsonValue }) {
  if (value === null || typeof value !== 'object') return <span>{discoveryText(value)}</span>
  if (Array.isArray(value)) {
    if (!value.length) return <span>None</span>
    return <div className="discovery-values">{value.map((item, index) => <DiscoveryFields value={item} key={index} />)}</div>
  }
  return (
    <dl className="discovery-fields">
      {Object.entries(value).map(([key, item]) => (
        <div key={key}><dt>{fieldLabel(key)}</dt><dd><DiscoveryFields value={item} /></dd></div>
      ))}
    </dl>
  )
}
