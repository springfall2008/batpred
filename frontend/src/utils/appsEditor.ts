import { type EditorState } from '@codemirror/state'
import { type EditorView } from '@codemirror/view'
import { type Diagnostic } from '@codemirror/lint'
import { type CompletionContext, type Completion } from '@codemirror/autocomplete'
import { getJSONSchema, getJsonPointers, jsonPointerForPosition, type FoundCursorData } from '@invopop/codemirror-json-schema'
import { yamlCompletion, yamlSchemaLinter } from '@invopop/codemirror-json-schema/yaml'
import { ensureSyntaxTree, syntaxTree } from '@codemirror/language'
import { parseDocument, stringify } from 'yaml'

/** Keep setting descriptions in hovers without exposing JSON Schema internals. */
export const appsYamlHoverOptions = {
  getHoverTexts: ({ schema }: FoundCursorData) => ({ message: schema.description ?? '', typeInfo: '' }),
}

/** Parse Home Assistant's secret references without resolving or exposing secrets. YAML 1.1, as Predbat's
 * PyYAML loader reads apps.yaml: on/off/yes/no are booleans there, but strings to the default YAML 1.2. */
function parseAppsYaml(text: string) {
  return parseDocument(text, { version: '1.1', customTags: [{ tag: '!secret', resolve: (value: string) => value }] })
}

/** The schema package finds settings in syntaxTree(state), which holds only what has been parsed so far:
 * the first 3000 characters of a new editor. Errors in unparsed settings would be placed at the start of
 * the file, so finish the parse and return a state that carries the whole tree. */
function fullyParsed(state: EditorState) {
  if (syntaxTree(state).length >= state.doc.length) return state
  ensureSyntaxTree(state, state.doc.length, 1000)
  return state.update({}).state
}

/** Supply parsed values and editor positions to schema completion and validation. */
export function parseAppsYamlState(state: EditorState) {
  state = fullyParsed(state)
  const document = parseAppsYaml(state.doc.toString())
  const pointers = getJsonPointers(state, 'yaml')
  for (const [path, pointer] of pointers) {
    if (!('valueFrom' in pointer)) pointers.set(path, { ...pointer, valueFrom: pointer.keyFrom, valueTo: pointer.keyTo })
  }
  // The schema package records mapping keys only, so an error in a list item (such as a string in a list
  // of booleans) had no position and was shown at the start of the file. Record each item too.
  syntaxTree(state).iterate({
    enter: node => {
      if (node.name !== 'Item') return
      const path = jsonPointerForPosition(state, node.from, 1, 'yaml')
      if (path && !pointers.has(path)) pointers.set(path, { keyFrom: node.from, keyTo: node.to, valueFrom: node.from, valueTo: node.to })
    },
  })
  return {
    data: document.errors.length ? null : document.toJS(),
    pointers: new LocatingPointers(pointers),
  }
}

type Pointers = ReturnType<typeof getJsonPointers>

/** The schema linter puts an error whose path is not written in the file at position 0, where it
 * names no setting: a setting brought in by a YAML merge key (`<<: *anchor`) is one. Answer such a
 * lookup with where that setting's name is written, closest to the path, else its nearest parent. */
class LocatingPointers extends Map<string, Pointers extends Map<string, infer V> ? V : never> {
  get(path: string) {
    const found = super.get(path)
    if (found || !path) return found
    const name = path.slice(path.lastIndexOf('/') + 1)
    const shared = (other: string) => {
      const a = path.split('/'), b = other.split('/')
      let count = 0
      while (count < a.length && a[count] === b[count]) count++
      return count
    }
    const written = [...this.keys()].filter(other => other.endsWith(`/${name}`)).sort((a, b) => shared(b) - shared(a))[0]
    if (written) return super.get(written)
    for (let parent = path.slice(0, path.lastIndexOf('/')); parent; parent = parent.slice(0, parent.lastIndexOf('/'))) {
      if (super.has(parent)) return super.get(parent)
    }
    return undefined
  }
}

/** Report YAML syntax errors as well as schema errors, including before saving. */
export function createAppsYamlLinter() {
  const validate = yamlSchemaLinter({ jsonParser: parseAppsYamlState })
  return (editor: EditorView): Diagnostic[] => {
    const view = { state: fullyParsed(editor.state) } as EditorView
    const document = parseAppsYaml(view.state.doc.toString())
    const errors = document.errors.map(error => ({
      from: Math.min(error.pos[0], view.state.doc.length),
      to: Math.min(error.pos[1], view.state.doc.length),
      severity: 'error' as const,
      message: error.message,
    }))
    if (errors.length) return errors
    try {
      const pointers = getJsonPointers(view.state, 'yaml')
      const prefix = pointers.get('/pred_bat/prefix')
      // An error about a whole block (such as a missing required key) arrives spanning the block's value,
      // which underlines every line of apps.yaml under pred_bat. Mark the block's key instead. The schema
      // package gives a block value no separate key range, so find the key on the line the value starts.
      const blockKeys = new Map<string, { from: number, to: number }>()
      for (const [path, pointer] of pointers) {
        // Like parseAppsYamlState, treat a pointer without a value range as spanning its key range.
        const [valueFrom, valueTo] = 'valueFrom' in pointer ? [pointer.valueFrom, pointer.valueTo] : [pointer.keyFrom, pointer.keyTo]
        if (!path) continue
        const line = view.state.doc.lineAt(valueFrom)
        if (line.number === view.state.doc.lineAt(valueTo).number) continue
        const name = path.slice(path.lastIndexOf('/') + 1).replaceAll('~1', '/').replaceAll('~0', '~')
        const column = /^\d+$/.test(name) ? -1 : line.text.lastIndexOf(name, valueFrom - line.from)
        const from = column < 0 ? line.from + line.text.search(/\S|$/) : line.from + column
        blockKeys.set(`${valueFrom}:${valueTo}`, { from, to: column < 0 ? line.to : from + name.length })
      }
      return validate(view).map(diagnostic => {
        const key = blockKeys.get(`${diagnostic.from}:${diagnostic.to}`)
        if (key) diagnostic = { ...diagnostic, ...key }
        // A boolean setting's text pattern (APPS_SCHEMA_BOOLEAN_TEXT or, for a config switch, the narrower
        // APPS_SCHEMA_SWITCH_TEXT in web.py) is unreadable in a message.
        const text = /should match `(\^\(\?:\[oO\]\[nN\].*)`, but received `(.*)`$/s.exec(diagnostic.message)
        if (text) {
          const forms = text[1].includes('[yY][eE][sS]') ? 'on/off, yes/no, enabled/disabled, or an entity id' : 'on/off or enable/disable'
          return {
            ...diagnostic,
            message: `Expected true or false (or ${forms}), but received \`${text[2]}\`.`,
            renderMessage: undefined,
          }
        }
        if (prefix && 'valueFrom' in prefix && diagnostic.from === prefix.valueFrom && diagnostic.message.includes('^[a-z][a-z0-9_]*$')) {
          return {
            ...diagnostic,
            message: 'Prefix must start with a lowercase letter and contain only lowercase letters, numbers or underscores. Use predbat_dev instead of predbat-dev.',
            renderMessage: undefined,
            source: undefined,
          }
        }
        return diagnostic
      })
    } catch (error) {
      return [{ from: 0, to: 0, severity: 'error', message: error instanceof Error ? error.message : 'Unable to validate YAML' }]
    }
  }
}

/** Fill gaps in the schema package's partial-key and list-item completion. */
export function createAppsYamlCompletion() {
  const complete = yamlCompletion({ jsonParser: parseAppsYamlState })
  return (context: CompletionContext) => {
    if (syntaxTree(context.state).resolveInner(context.pos, -1).name === 'Comment') return null
    const result = complete(context)
    if (!Array.isArray(result) && result.options.length) return result
    const word = context.matchBefore(/[\w.-]*/)
    if (!word || (!word.text && !context.explicit)) return null
    const root = getJSONSchema(context.state)
    if (!root) return null
    const expand = (schema: typeof root): (typeof root)[] => {
      if (schema.$ref?.startsWith('#/')) {
        const referenced = schema.$ref.slice(2).split('/').reduce<unknown>((value, key) => (value as Record<string, unknown>)?.[key.replaceAll('~1', '/').replaceAll('~0', '~')], root)
        if (referenced && typeof referenced === 'object') return expand(referenced as typeof root)
      }
      return [schema, ...(schema.anyOf ?? schema.oneOf ?? []).flatMap(child => typeof child === 'object' ? expand(child) : [])]
    }
    const pointer = jsonPointerForPosition(context.state, context.pos, -1, 'yaml')
    let schemas = expand(root)
    for (const key of pointer.split('/').slice(1)) {
      schemas = schemas.flatMap(schema => {
        const child = /^\d+$/.test(key) ? schema.items : schema.properties?.[key.replaceAll('~1', '/').replaceAll('~0', '~')]
        return child && typeof child === 'object' && !Array.isArray(child) ? expand(child) : []
      })
    }
    const options: Completion[] = schemas.flatMap(schema => [
      ...Object.entries(schema.properties ?? {}).map(([label, value]) => ({
        label, type: 'property', apply: `${label}: `,
        info: typeof value === 'object' ? value.description : undefined,
      })),
      ...(schema.enum ?? []).map(value => ({ label: String(value), type: 'constant', apply: stringify(value).trimEnd() })),
    ])
    return { from: word.from, options: [...new Map(options.map(option => [option.label, option])).values()], validFor: /[\w.-]*/ }
  }
}
