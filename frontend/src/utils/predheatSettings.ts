export type PredheatKind = 'entity' | 'entity_list' | 'number' | 'integer' | 'boolean' | 'choice' | 'integer_list' | 'number_list' | 'table'

/** One Predheat setting as /api/predheat describes it. */
export type PredheatSetting = {
  name: string
  section: string
  type: PredheatKind
  label: string
  description: string
  value: string | boolean | string[] | [string, string][] | null
  default?: string | number | boolean
  unit?: string
  /** A number that a sensor can also supply. */
  sensor?: boolean
  domain?: string
  required?: boolean
  allowed?: string[]
  /** What to call each allowed value. */
  choices?: Record<string, string>
  columns?: [string, string]
}

export type PredheatData = {
  configured: boolean
  enabled: boolean
  sections: { id: string, title: string }[]
  settings: PredheatSetting[]
}

/** What the page holds for a setting while it is edited. A list of numbers is one text box: "7, 14". */
export type DraftValue = string | boolean | string[] | [string, string][]
export type Draft = Record<string, DraftValue>

const isNumberList = (type: PredheatKind) => type === 'integer_list' || type === 'number_list'

export function draftValue({ type, value }: PredheatSetting): DraftValue {
  if (isNumberList(type)) return Array.isArray(value) ? value.join(', ') : ''
  if (type === 'entity_list' || type === 'table') return (value ?? []) as string[]
  if (type === 'boolean') return value === true
  return String(value ?? '')
}

export const draftOf = (settings: PredheatSetting[]): Draft => Object.fromEntries(settings.map((setting) => [setting.name, draftValue(setting)]))

/** A value as Predbat saves it, with blank rows left out. Null removes the setting, so its default applies. */
function savedValue(type: PredheatKind, value: DraftValue) {
  if (typeof value === 'boolean') return value
  if (typeof value === 'string') {
    const text = value.trim()
    if (!text) return null
    return isNumberList(type) ? text.split(',').map((entry) => entry.trim()) : text
  }
  const rows = value.filter((row) => (Array.isArray(row) ? row : [row]).some((entry) => entry.trim()))
  return rows.length ? rows : null
}

/** The settings that differ from the saved ones, ready to post together. */
export function predheatChanges(settings: PredheatSetting[], saved: Draft, draft: Draft) {
  return Object.fromEntries(settings.flatMap(({ name, type }) => {
    const value = savedValue(type, draft[name])
    return JSON.stringify(value) === JSON.stringify(savedValue(type, saved[name])) ? [] : [[name, value]]
  }))
}

/** One thing Predheat has worked out, for the top of the page. */
export type PredheatCard = { label: string, value: string, detail: string }

/** A setting worked out from history, or why it could not be. */
export type PredheatSuggestion = { name: string, value?: string | [string, string][], basis?: string, problem?: string }

/** A value on one line, a heating curve as "45° at -5°C, 28° at 15°C". */
export function draftText(value: DraftValue | undefined, unit = '') {
  if (Array.isArray(value)) return (value as [string, string][]).map(([outside, flow]) => `${flow}° at ${outside}°C`).join(', ')
  return value ? `${value}${unit && ` ${unit}`}` : ''
}
