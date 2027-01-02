import { CONFIG_GROUPS, configGroup } from './configGroups'

/** One apps.yaml value as /api/apps describes it. */
export type AppsNode = {
  path: string
  type: 'dict' | 'list' | 'boolean' | 'number' | 'string' | 'other'
  /** The setting's name; list items have none. */
  key?: string
  value?: string | number | boolean
  children?: AppsNode[]
  /** A credential, sent masked. */
  secret?: boolean
  /** What a {template} stands for. */
  resolved?: string
  entity_id?: string
  /** The entity's name holds a credential, so it is masked and can't be linked to. */
  hidden?: boolean
  state?: string
  unit?: string
  missing?: boolean
}

export type AppsData = {
  settings: AppsNode[]
  unmatched: AppsNode[]
  errors: Record<string, string>
  plain_text_secrets: string[]
}

/** One pending change, in the form POST /apps takes. */
export type AppsChange = {
  path: string
  newValue: string
  type: 'boolean' | 'numerical' | 'string' | 'entity' | 'add' | 'delete'
  isNested: boolean
  originalValue: string
}

export type AppsChanges = Record<string, AppsChange>

export type AppsSection = { id: string, title: string, settings: AppsNode[] }

export const COMPARE_LIST = 'compare_list'

/** The value a setting holds, as text to edit. */
export const nodeText = (node: AppsNode) => String(node.value ?? '')

function without(changes: AppsChanges, key: string): AppsChanges {
  return Object.fromEntries(Object.entries(changes).filter(([name]) => name !== key))
}

/** Whether a path is inside a group or list: `a.b` and `a[0]` are inside `a`, but the point `a.14.5` is not inside the point `a.14`. */
function isInside(path: string, { path: container, type }: AppsNode) {
  return (type === 'dict' || type === 'list') && (path.startsWith(`${container}.`) || path.startsWith(`${container}[`))
}

/** Say why a new value can't be used, or return '' when it can. */
export function valueProblem(node: AppsNode, text: string) {
  if (!text.trim()) return 'Enter a value.'
  if (node.type === 'number' && !/^-?(\d+\.?\d*|\.\d+)$/.test(text.trim())) return 'Enter a number.'
  if (node.secret && text === node.value) return 'Enter the real value, not the mask.'
  return ''
}

/** Stage a new value. Going back to the saved value drops the change. */
export function stageEdit(changes: AppsChanges, node: AppsNode, text: string, original = nodeText(node)): AppsChanges {
  const newValue = node.type === 'number' ? text.trim() : text
  if (newValue === original) return without(changes, node.path)
  const type = node.type === 'boolean' ? 'boolean' : node.type === 'number' ? 'numerical' : node.entity_id ? 'entity' : 'string'
  // A credential's old value is not kept, so it can't be shown or sent back.
  return { ...changes, [node.path]: { path: node.path, newValue, type, isNested: node.path !== node.key, originalValue: node.secret ? '' : original } }
}

/** Stage a deletion, dropping any change waiting inside the deleted item. */
export function stageDelete(changes: AppsChanges, node: AppsNode): AppsChanges {
  const kept = Object.fromEntries(Object.entries(changes).filter(([, change]) => change.path !== node.path && !isInside(change.path, node)))
  return { ...kept, [`${node.path}#delete`]: { path: node.path, newValue: '', type: 'delete', isNested: true, originalValue: '' } }
}

/** Stage a new list item, or a new setting when a name is given. */
export function stageAdd(changes: AppsChanges, node: AppsNode, text: string, id: number, key = ''): AppsChanges {
  const path = node.type === 'list' ? `${node.path}[]` : `${node.path}.${key}`
  return { ...changes, [`${path}#${id}`]: { path, newValue: text, type: 'add', isNested: true, originalValue: '' } }
}

export const unstage = without

/** The additions waiting on a list or a group of settings, with their change keys. */
export function pendingAdds(changes: AppsChanges, node: AppsNode) {
  return Object.entries(changes)
    .filter(([, change]) => change.type === 'add' && change.path.startsWith(node.path) && (
      node.type === 'list' ? change.path === `${node.path}[]` : /^\.([A-Za-z0-9_-]+|-?\d+\.\d+)$/.test(change.path.slice(node.path.length))
    ))
    .map(([key, change]) => ({ key, name: node.type === 'list' ? '' : change.path.slice(node.path.length + 1), value: change.newValue }))
}

/** Say why a new setting name can't be used, or return '' when it can. */
export function keyProblem(node: AppsNode, changes: AppsChanges, key: string) {
  // Only the heating curve takes points between whole numbers, such as 14.5
  const isPoint = node.path === 'predheat.weather_compensation' && /^-?\d+\.\d+$/.test(key)
  if (!isPoint && !/^[A-Za-z0-9_-]+$/.test(key)) return 'Use only letters, numbers, dashes and underscores in the name.'
  if (node.children?.some((child) => child.key === key) || pendingAdds(changes, node).some(({ name }) => name === key)) return `${key} is already set.`
  return ''
}

/** What to call a nested value: its name, its place in a list, or which rates it holds. */
export function nodeLabel(node: AppsNode) {
  if (/^compare_list\[\d+\]\.rates_import$/.test(node.path)) return 'Import rate periods'
  if (/^compare_list\[\d+\]\.rates_export$/.test(node.path)) return 'Export rate periods'
  if (node.key !== undefined) return node.key
  const index = Number(node.path.match(/\[(\d+)\]$/)?.[1] ?? 0) + 1
  if (/^compare_list\[\d+\]$/.test(node.path)) {
    const name = node.children?.find((child) => child.key === 'name')?.value
    return name ? `Tariff ${index}: ${name}` : `Tariff ${index}`
  }
  return /^compare_list\[\d+\]\.rates_(import|export)\[\d+\]$/.test(node.path) ? `Period ${index}` : `Item ${index}`
}

function nodeMatches(node: AppsNode, query: string): boolean {
  return `${node.key ?? ''} ${node.secret ? '' : nodeText(node)} ${node.resolved ?? ''}`.toLowerCase().includes(query) || Boolean(node.children?.some((child) => nodeMatches(child, query)))
}

/** Group the settings a filter leaves. Tariffs to compare get their own section at the end. */
export function appsSections(data: AppsData, descriptions: Record<string, string>, search: string): AppsSection[] {
  const query = search.trim().toLowerCase()
  const matches = (node: AppsNode) => !query || nodeMatches(node, query) || (descriptions[node.key ?? ''] ?? '').toLowerCase().includes(query)
  const settings = data.settings.filter(matches)
  return [
    ...CONFIG_GROUPS.map((group) => ({ id: group.toLowerCase(), title: group as string, settings: settings.filter(({ key = '' }) => key !== COMPARE_LIST && configGroup(key) === group) })),
    { id: 'tariff-comparison', title: 'Tariff comparison', settings: settings.filter(({ key }) => key === COMPARE_LIST) },
    { id: 'unmatched', title: 'Not recognised', settings: data.unmatched.filter(matches) }
  ].filter((section) => section.settings.length)
}
