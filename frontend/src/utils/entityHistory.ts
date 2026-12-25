/** An entity to show, by its state (attribute null) or by one of its attributes. */
export type EntitySelection = { entity_id: string, attribute: string | null }

/** How an entity can be changed. min, max and step are for a number, options for a select. */
export type EntityControlInfo = {
  type: 'toggle' | 'number' | 'select'
  min: number | null
  max: number | null
  step: number | null
  options: string[]
}

export type HistoryEntity = {
  entity_id: string
  name: string
  unit: string
  state: string | null
  last_updated: string | null
  attributes: Record<string, string>
  /** null when the entity can't be changed, or Predbat would not act on the change */
  control: EntityControlInfo | null
}

/** A run of time spent in one state: start and end in ms, and the state. */
export type StateRange = [start: number, end: number, state: string]
export type HistoryLine = { name: string, points: Array<[time: number, value: number]> }
export type HistoryTimeline = { name: string, ranges: StateRange[], colours: Record<string, string> }
export type HistoryChart = { unit: string, lines: HistoryLine[], timelines: HistoryTimeline[] }

/** A value, and whether it changed in the time up to it, or changed and changed back. */
export type HistoryCell = [value: string, kind: 'changed' | 'reverted' | null]
export type HistorySlot = { time: string, cells: HistoryCell[] }
/** A half hour of the table, with its 5-minute slots and the number of unchanged rows left out above it. */
export type HistoryRow = HistorySlot & { hidden: number, details: HistorySlot[] }

/** The response of /api/entity_history. */
export type EntityHistoryData = {
  days: number
  start: number
  end: number
  timezone: string
  entities: HistoryEntity[]
  columns: EntitySelection[]
  charts: HistoryChart[]
  rows: HistoryRow[]
}

export const HISTORY_DAYS = [1, 2, 3, 4, 5, 7, 10, 14, 21, 30, 60, 90]
const DEFAULT_DAYS = 7

/** Read the chosen entities, attributes and days from a page address, which has the same form as the classic page's. */
export function parseHistoryQuery(search: string): { selections: EntitySelection[], days: number } {
  const query = new URLSearchParams(search)
  const attributes = query.getAll('entity_attribute')
  const selections = query.getAll('entity_id').flatMap((entity_id, index) => (
    entity_id ? (attributes[index] ?? '').split(',').map((attribute) => ({ entity_id, attribute: attribute.trim() || null })) : []
  ))
  const days = Number(query.get('days'))
  return { selections, days: HISTORY_DAYS.includes(days) ? days : DEFAULT_DAYS }
}

/** The query string for the chosen entities, attributes and days, used for both the page address and its API request. */
export function historyQuery(selections: EntitySelection[], days: number) {
  const attributes = new Map<string, string[]>()
  for (const { entity_id, attribute } of selections) attributes.set(entity_id, [...attributes.get(entity_id) ?? [], attribute ?? ''])
  const query = new URLSearchParams()
  for (const [entity_id, names] of attributes) {
    query.append('entity_id', entity_id)
    query.append('entity_attribute', names.join(','))
  }
  query.set('days', String(days))
  return query.toString()
}

/** The heading of a table column, such as "Battery (kWh)" or "Battery - soc_max (kWh)". */
export function columnName({ entity_id, attribute }: EntitySelection, entities: HistoryEntity[]) {
  const entity = entities.find((item) => item.entity_id === entity_id)
  return `${entity?.name ?? entity_id}${attribute ? ` - ${attribute}` : ''}${entity?.unit ? ` (${entity.unit})` : ''}`
}

/** A length of time in ms as days, hours and minutes, such as "1d 2h 5m". */
export function formatDuration(duration: number) {
  const minutes = Math.round(duration / 60_000)
  const parts = [[Math.floor(minutes / 1440), 'd'], [Math.floor(minutes / 60) % 24, 'h'], [minutes % 60, 'm']] as const
  return parts.filter(([amount]) => amount).map(([amount, unit]) => `${amount}${unit}`).join(' ') || 'less than a minute'
}
