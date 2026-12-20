import './DiscoveryFields.css'

export type JsonValue = null | boolean | number | string | JsonValue[] | { [key: string]: JsonValue }

/** A field name as a label: underscores as spaces, first letter capitalised. */
function fieldLabel(value: string) {
  return value.replaceAll('_', ' ').replace(/^./, (letter) => letter.toUpperCase())
}

/** Render a discovery value of any shape: mappings as labelled rows, lists as tokens, scalars as text. */
export default function DiscoveryFields({ value }: { value: JsonValue }) {
  if (value === null || typeof value !== 'object') return <span>{String(value ?? 'None')}</span>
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
