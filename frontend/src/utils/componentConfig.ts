/** One setting of a component, as /component_config returns it. */
export type ComponentConfigArg = {
  config_key: string
  required: boolean
  required_or: boolean
  /** The registry marks this setting a credential: the editor masks it, and its default is never sent. */
  secret: boolean
  current_value: unknown
  default: unknown
  type: 'text' | 'boolean' | 'integer' | 'float' | 'string_list' | 'integer_list' | 'dict'
  /** The only values the setting takes, shown as a dropdown; null when any value will do. */
  options: string[] | null
}

/** What the editor holds for one setting: whether it is in apps.yaml, and its value in the form the input edits. */
export type ConfigFieldState = {
  present: boolean
  text: string
  checked: boolean
  items: string[]
}

/** The request body /component_config_save takes, plus the required settings the save would remove. */
export type ConfigSave = {
  changes: Record<string, unknown>
  deletions: string[]
  missingRequired: string[]
}

/** Whether a value counts as set in apps.yaml. */
function isSet(value: unknown) {
  return value !== null && value !== undefined && value !== ''
}

/** Whether a boolean setting's stored value reads as on, with the same words as get_arg_bool() in Predbat. */
function isOn(value: unknown) {
  if (typeof value === 'string') return ['on', 'true', 'yes', 'enabled', 'enable', 'connected'].includes(value.toLowerCase())
  return Boolean(value)
}

/** Whether a setting holds a list, edited as one input per entry. */
export function isListType(type: ComponentConfigArg['type']) {
  return type === 'string_list' || type === 'integer_list'
}

/** The text a dict setting is edited as: pretty JSON, which the save endpoint reads back as JSON or YAML. */
function dictText(value: unknown) {
  if (value && typeof value === 'object') return JSON.stringify(value, null, 2)
  return isSet(value) ? String(value) : ''
}

/** The stored list a list setting starts from. */
function listItems(value: unknown) {
  if (Array.isArray(value)) return value.map(String)
  return isSet(value) ? [String(value)] : []
}

/** The editor's starting state for one setting, from its current value. */
export function initialFieldState(arg: ComponentConfigArg): ConfigFieldState {
  const value = arg.current_value
  // Not set yet: the toggle starts at the default, so adding it changes nothing until it is switched
  if (arg.type === 'boolean') return { present: value !== null && value !== undefined, text: '', checked: isOn(value ?? arg.default), items: [] }
  if (isListType(arg.type)) {
    const items = listItems(value)
    return { present: true, text: '', checked: false, items: items.length ? items : [''] }
  }
  if (arg.type === 'dict') return { present: value !== null && value !== undefined, text: dictText(value), checked: false, items: [] }
  return { present: isSet(value), text: isSet(value) ? String(value) : '', checked: false, items: [] }
}

/** Why a typed value is invalid, or '' when it is valid. An empty value is valid: it removes the setting. */
export function validateFieldValue(type: ComponentConfigArg['type'], value: string) {
  const text = value.trim()
  if (!text) return ''
  if ((type === 'integer' || type === 'integer_list') && !/^-?\d+$/.test(text)) return 'Must be a valid integer'
  if (type === 'float' && (text === '' || !isFinite(Number(text)))) return 'Must be a valid number'
  return ''
}

/**
 * Compare the edited form against the stored values and return what to write and what to remove.
 *
 * Only settings that differ are sent, so saving an untouched form changes nothing. A setting is
 * removed when its field is taken away or emptied, and only if apps.yaml holds it now.
 */
export function buildConfigSave(args: ComponentConfigArg[], states: Record<string, ConfigFieldState>): ConfigSave {
  const changes: Record<string, unknown> = {}
  const deletions: string[] = []
  const missingRequired: string[] = []

  function remove(arg: ComponentConfigArg, wasSet: boolean) {
    if (!wasSet) return
    deletions.push(arg.config_key)
    if (arg.required) missingRequired.push(arg.config_key)
  }

  for (const arg of args) {
    const state = states[arg.config_key]
    if (!state) continue
    const value = arg.current_value

    if (arg.type === 'boolean') {
      const wasSet = value !== null && value !== undefined
      if (!state.present) remove(arg, wasSet)
      else if (!wasSet || state.checked !== isOn(value)) changes[arg.config_key] = state.checked
    } else if (isListType(arg.type)) {
      const items = state.items.map((item) => item.trim()).filter(Boolean)
      const before = listItems(value)
      if (!items.length) remove(arg, before.length > 0)
      else if (JSON.stringify(items) !== JSON.stringify(before)) changes[arg.config_key] = arg.type === 'integer_list' ? items.map(Number) : items
    } else if (arg.type === 'dict') {
      const wasSet = value !== null && value !== undefined
      const text = state.present ? state.text.trim() : ''
      if (!text) remove(arg, wasSet)
      else if (text !== dictText(value).trim()) changes[arg.config_key] = text
    } else {
      const text = state.present ? state.text.trim() : ''
      if (!text) remove(arg, isSet(value))
      else if (text !== (isSet(value) ? String(value) : '')) changes[arg.config_key] = text
    }
  }

  return { changes, deletions, missingRequired }
}
