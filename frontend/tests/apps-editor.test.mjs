import assert from 'node:assert/strict'
import { execFileSync } from 'node:child_process'
import { mkdtemp, readFile, rm, writeFile } from 'node:fs/promises'
import { fileURLToPath, pathToFileURL } from 'node:url'
import { test } from 'node:test'
import { build } from 'vite'
import { EditorState } from '@codemirror/state'
import { yaml } from '@codemirror/lang-yaml'
import { CompletionContext } from '@codemirror/autocomplete'

// Bundle the browser-only schema package, whose ESM imports omit file extensions.
const directory = await mkdtemp(fileURLToPath(new URL('../node_modules/.tmp-apps-editor-', import.meta.url)))
let support
try {
  const entry = `${directory}/entry.mjs`
  await writeFile(entry, `
    export * from ${JSON.stringify(fileURLToPath(new URL('../src/utils/appsEditor.ts', import.meta.url)))};
    export * from ${JSON.stringify(fileURLToPath(new URL('../src/utils/appsSchema.ts', import.meta.url)))};
    export { stateExtensions } from '@invopop/codemirror-json-schema';
    export * from ${JSON.stringify(fileURLToPath(new URL('../src/utils/editorMarkdown.ts', import.meta.url)))};
    export { yamlSchemaHover } from '@invopop/codemirror-json-schema/yaml';
  `)
  const result = await build({
    configFile: fileURLToPath(new URL('../vite.config.ts', import.meta.url)),
    logLevel: 'silent',
    build: {
      write: false,
      lib: { entry, formats: ['es'] },
      rolldownOptions: {
        external: [/^@codemirror\//],
        output: { codeSplitting: false },
      },
    },
  })
  assert.ok(!result[0].output.some(item => item.type === 'chunk' && Object.keys(item.modules).some(id => /[\\/]node_modules[\\/](?:shiki|@shikijs)[\\/]/.test(id))), 'schema help must not bundle Shiki')
  const output = `${directory}/support.mjs`
  await writeFile(output, result[0].output.find(item => item.type === 'chunk').code)
  support = await import(pathToFileURL(output).href)
} finally {
  await rm(directory, { recursive: true, force: true })
}

// Exercise the actual backend mapping without importing the Home Assistant runtime.
const backendDefinitions = JSON.parse(execFileSync('python3', ['-c', `
import ast, copy, json
from pathlib import Path
root = Path(${JSON.stringify(fileURLToPath(new URL('../../', import.meta.url)))})
namespace = {'copy': copy, 'THIS_VERSION': 'test'}
exec(compile(ast.parse((root / 'apps/predbat/const.py').read_text()), 'const.py', 'exec'), namespace)
config = ast.parse((root / 'apps/predbat/config.py').read_text())
config.body = [node for node in config.body if not isinstance(node, (ast.Import, ast.ImportFrom))]
exec(compile(config, 'config.py', 'exec'), namespace)
web = ast.parse((root / 'apps/predbat/web.py').read_text())
names = {'_apps_schema_value', 'predheat_json_schema', '_apps_schema_case_insensitive', 'APPS_SCHEMA_BOOLEAN_TEXT', 'APPS_SCHEMA_SWITCH_TEXT', '_apps_schema_description', 'build_apps_json_schema', 'APPS_SCHEMA_DESCRIPTIONS', 'INTEGRATION_NAMES', 'INTEGRATION_SETTING_DESCRIPTIONS'}
selected = [node for node in web.body if isinstance(node, ast.FunctionDef) and node.name in names or isinstance(node, ast.Assign) and any(isinstance(target, ast.Name) and target.id in names for target in node.targets)]
exec(compile(ast.Module(body=selected, type_ignores=[]), 'web.py', 'exec'), namespace)
print(json.dumps({'schema': namespace['build_apps_json_schema'](), 'specs': namespace['APPS_SCHEMA'], 'config_items': namespace['CONFIG_ITEMS']}))
`], { encoding: 'utf8' }))
const backendSchema = backendDefinitions.schema.$defs.predbatApp.properties

const schema = support.addEntitySuggestions({
  $schema: 'https://json-schema.org/draft/2020-12/schema',
  type: 'object',
  properties: { pred_bat: { $ref: '#/$defs/predbatApp' } },
  $defs: {
    predbatApp: {
      type: 'object',
      properties: {
        threads: { type: 'integer', minimum: 0 },
        prefix: { type: 'string', pattern: '^[a-z][a-z0-9_]*$', description: 'Prefix added to every Home Assistant entity Predbat creates.' },
        ...backendSchema,
        module: { type: 'string', const: 'predbat' },
        ha_key: { type: 'string' },
        mode: { type: 'string', enum: ['auto', 'manual'] },
        grid_power: { type: 'string', 'x-ha-entity': true, description: 'Grid power sensor' },
        sensors: { type: 'array', items: { type: 'string', 'x-ha-entity': true } },
      },
    },
  },
}, [{ id: 'sensor.grid_power', name: 'Grid power' }])
const stateFor = doc => EditorState.create({ doc, extensions: [yaml(), support.stateExtensions(schema)] })
const diagnostics = doc => support.createAppsYamlLinter()({ state: stateFor(doc) })

test('YAML syntax, duplicate keys and schema errors block saving; corrected values pass', () => {
  assert.ok(diagnostics('pred_bat:\n  threads: [').length)
  assert.ok(diagnostics('pred_bat:\n  threads: 1\n  threads: 2').length)
  assert.ok(diagnostics('pred_bat:\n  threads: invalid').length)
  assert.ok(diagnostics('pred_bat:\n  mode: invalid').length)
  assert.ok(diagnostics('pred_bat:\n  module: wrong').length)
  assert.ok(diagnostics('pred_bat:\n  threads: -1').length)
  assert.deepEqual(diagnostics('pred_bat:\n  threads: 2\n  mode: auto'), [])
})

test('secret tags, anchors and arbitrary entity values remain valid and unchanged', () => {
  const doc = 'pred_bat:\n  ha_key: !secret ha_token\n  grid_power: sensor.custom_grid\n  sensors: &sensors [sensor.grid_power]\n  other: *sensors\n'
  const state = stateFor(doc)
  assert.deepEqual(diagnostics(doc), [])
  assert.equal(support.parseAppsYamlState(state).data.pred_bat.ha_key, 'ha_token')
  assert.equal(state.doc.toString(), doc)
})

test('schema keys, enums and entity values have contextual completion', () => {
  for (const [doc, expected] of [
    ['pred_bat:\n  th', 'threads'],
    ['pred_bat:\n  mode: a', 'auto'],
    ['pred_bat:\n  grid_power: sensor.', 'sensor.grid_power'],
    ['pred_bat:\n  sensors:\n    - sensor.', 'sensor.grid_power'],
  ]) {
    const state = stateFor(doc)
    const result = support.createAppsYamlCompletion()(new CompletionContext(state, doc.length, true))
    assert.ok(result.options.some(option => option.label.replaceAll('"', '') === expected), `${expected}: ${JSON.stringify(result)}`)
  }
})

test('schema hover describes the selected field', async () => {
  const doc = 'pred_bat:\n  grid_power: sensor.grid_power'
  const state = stateFor(doc)
  let description
  const tooltip = await support.yamlSchemaHover({ ...support.appsYamlHoverOptions, formatHover: texts => {
    description = texts.message
    return {}
  } })({ state }, doc.indexOf('grid_power') + 2, 0)
  assert.ok(tooltip)
  assert.equal(description, 'Grid power sensor')
})

test('save still sends the source checksum and validates current text before confirmation', async () => {
  const source = await readFile(new URL('../src/pages/AppsEditorPage.tsx', import.meta.url), 'utf8')
  assert.match(source, /JSON.stringify\(\{ content, checksum: checksumRef.current \}\)/)
  assert.ok(source.indexOf('const errors = createAppsYamlLinter()(editor)') < source.indexOf("setConfirming('save')"))
  assert.match(source, /editor.destroy\(\)/)
  assert.doesNotMatch(source, /monaco|\?worker/i)
})

test('comments do not receive schema suggestions', () => {
  const doc = 'pred_bat:\n  # th'
  const state = stateFor(doc)
  assert.equal(support.createAppsYamlCompletion()(new CompletionContext(state, doc.length, true)), null)
})

test('backend string-list schemas accept scalar and list values without overlapping union errors', () => {
  for (const value of ['GE', '[GE]', '[GE, GS]']) {
    assert.deepEqual(diagnostics(`pred_bat:\n  inverter_type: ${value}`), [])
  }
  for (const value of ['GBP', '[GBP, p]']) {
    assert.deepEqual(diagnostics(`pred_bat:\n  currency_symbols: ${value}`), [])
  }
  for (const value of ['123', '[GE, 123]', '{type: GE}']) {
    assert.ok(diagnostics(`pred_bat:\n  inverter_type: ${value}`).length, value)
  }
})

test('schema help preserves Markdown and escapes HTML without syntax-highlighter assets', () => {
  assert.equal(support.renderMarkdown('Use `sensor.grid` and **power**.'), 'Use <code>sensor.grid</code> and <strong>power</strong>.')
  const rendered = support.renderMarkdown('<img src=x onerror=alert(1)> [bad](javascript:alert(1))')
  assert.ok(rendered.includes('&lt;img'))
  assert.doesNotMatch(rendered, /<img|href="javascript:/)
  assert.match(support.renderMarkdown('```yaml\ngrid_power: sensor.grid\n```', false), /<pre><code class="language-yaml">grid_power: sensor.grid/)
})

test('prefix validation gives a concise correction without technical schema details', () => {
  const errors = diagnostics('pred_bat:\n  prefix: predbat-dev')
  assert.equal(errors.length, 1)
  assert.equal(errors[0].message, 'Prefix must start with a lowercase letter and contain only lowercase letters, numbers or underscores. Use predbat_dev instead of predbat-dev.')
  assert.equal(errors[0].renderMessage, undefined)
  assert.equal(errors[0].source, undefined)
  assert.deepEqual(diagnostics('pred_bat:\n  prefix: predbat_dev'), [])
  const hover = support.appsYamlHoverOptions.getHoverTexts({ schema: { description: 'Prefix help', type: 'string', pattern: '^[a-z][a-z0-9_]*$' }, pointer: '/pred_bat/prefix' })
  assert.deepEqual(hover, { message: 'Prefix help', typeInfo: '' })
  assert.ok(diagnostics('pred_bat:\n  threads: invalid').length)
})


test('backend list settings accept single values and lists while rejecting wrong shapes', () => {
  for (const [name, valid, invalid] of [
    ['inverter_limit', ['5000', '5000.5', 'sensor.grid_power', '[5000, sensor.grid_power]'], ['{limit: 5000}', '[[5000]]']],
    ['inverter_limit_charge', ['3000', '[3000]'], ['{limit: 3000}', '[[3000]]']],
    ['battery_rate_max', ['2600', '[2600, 3000]'], ['{rate: 2600}', '[[2600]]']],
    ['car_charging_exclusive', ['true', 'false', '[true, false]'], ['123', '[true, 123]', '{value: true}']],
    ['days_previous', ['7', '[7, 14]'], ['7.5', '[7, invalid]', '{days: 7}']],
    ['days_previous_weight', ['1', '0.5', '[1, 0.5]'], ['invalid', '[1, invalid]', '{weight: 1}']],
    ['rates_import_override', ['{start: "00:00", end: "06:00", rate: 10}', '[{rate: 10}]'], ['10', '[10]']],
  ]) {
    for (const value of valid) assert.deepEqual(diagnostics(`pred_bat:\n  ${name}: ${value}`), [], `${name}: ${value}`)
    for (const value of invalid) assert.ok(diagnostics(`pred_bat:\n  ${name}: ${value}`).length, `${name}: ${value}`)
  }
})

test('single-value sensor list settings retain entity completion', () => {
  for (const doc of ['pred_bat:\n  inverter_limit: sensor.', 'pred_bat:\n  inverter_limit:\n    - sensor.']) {
    const state = stateFor(doc)
    const result = support.createAppsYamlCompletion()(new CompletionContext(state, doc.length, true))
    assert.ok(result.options.some(option => option.label.replaceAll('"', '') === 'sensor.grid_power'))
  }
})


function fieldDiagnostics(name, value) {
  const fieldSchema = backendSchema[name]
  assert.ok(fieldSchema, `Missing editor schema for ${name}`)
  const state = EditorState.create({
    doc: `value: ${JSON.stringify(value)}`,
    extensions: [yaml(), support.stateExtensions({
      type: 'object', properties: { value: fieldSchema }, $defs: backendDefinitions.schema.$defs,
    })],
  })
  return support.createAppsYamlLinter()({ state })
}

test('every declared apps setting accepts its supported single and list forms', () => {
  const failures = []
  const samples = { string: 'example', integer: 1, float: 1.5, boolean: true, dict: {}, sensor: 'sensor.schema_audit', int_float_dict: { 50: 0.85 } }
  for (const [name, spec] of Object.entries(backendDefinitions.specs)) {
    for (const declared of spec.type.split('|')) {
      const kind = declared.replace(/_list$/, '')
      assert.ok(Object.hasOwn(samples, kind), `Unhandled backend type ${declared}`)
      let value = samples[kind]
      const property = backendSchema[name]
      if (property.enum) {
        value = property.enum.find(option => typeof option === typeof value)
        if (value === undefined) continue
      }
      if (typeof value === 'number') value = Math.max(value, property.minimum ?? spec.min ?? value)
      const forms = declared.endsWith('_list') || kind === 'sensor' || spec.entries ? [value, [value]] : [value]
      for (const form of forms) {
        const errors = fieldDiagnostics(name, form)
        if (errors.length) failures.push({ name, declared, value: form, errors: errors.map(error => error.message) })
      }
    }
    if (spec.or_auto && fieldDiagnostics(name, 'auto').length) failures.push({ name, value: 'auto' })
  }
  assert.deepEqual(failures, [])
})

test('every published editor default has a matching schema type and constraints', () => {
  const failures = []
  for (const [name, property] of Object.entries(backendSchema)) {
    if (!Object.hasOwn(property, 'default')) continue
    const errors = fieldDiagnostics(name, property.default)
    if (errors.length) failures.push({ name, value: property.default, errors: errors.map(error => error.message) })
  }
  assert.deepEqual(failures, [])
})


test('per-device integer arrays and sensor arrays keep their item validation', () => {
  for (const name of ['inverter_battery_rate_min', 'inverter_reserve_max']) {
    assert.deepEqual(fieldDiagnostics(name, [1, 2]), [])
    assert.ok(fieldDiagnostics(name, [1, 'invalid']).length)
    assert.ok(fieldDiagnostics(name, [1.5]).length)
  }
  assert.deepEqual(fieldDiagnostics('car_charging_limit', ['sensor.car_one', 'sensor.car_two']), [])
  assert.ok(fieldDiagnostics('car_charging_limit', [{ invalid: true }]).length)
})

test('every declared numeric range rejects values outside its bounds', () => {
  for (const [name, spec] of Object.entries(backendDefinitions.specs)) {
    if (Object.hasOwn(spec, 'min')) assert.ok(fieldDiagnostics(name, spec.min - 1).length, name)
    if (Object.hasOwn(spec, 'max')) assert.ok(fieldDiagnostics(name, spec.max + 1).length, name)
  }
})

// Cloud integrations (GE Cloud, Fox, Solis, Teslemetry...) bind load_today at runtime, so their apps.yaml omits it.
const backendDiagnostics = doc => support.createAppsYamlLinter()({ state: EditorState.create({ doc, extensions: [yaml(), support.stateExtensions(backendDefinitions.schema)] }) })

test('cloud templates that leave load_today to their integration have no editor errors', async () => {
  for (const name of ['ge_cloud_octopus_standalone', 'fox_cloud', 'solis_cloud', 'teslemetry']) {
    const doc = await readFile(new URL(`../../templates/${name}.yaml`, import.meta.url), 'utf8')
    assert.doesNotMatch(doc, /^\s*load_today:/m, `${name} template should omit load_today`)
    assert.deepEqual(backendDiagnostics(doc).map(error => error.message), [], name)
  }
})

test('a missing required setting marks its parent key, not the whole block', () => {
  const doc = 'pred_bat:\n  class: PredBat\n  prefix: predbat\n  timezone: Europe/London\n'
  const errors = backendDiagnostics(doc)
  assert.equal(errors.length, 1)
  assert.match(errors[0].message, /module/)
  assert.deepEqual([errors[0].from, errors[0].to], [0, 'pred_bat'.length])
})

// A boolean setting, taken from the backend schema so the tests follow it.
const booleanSetting = Object.entries(backendSchema).find(([, property]) => [property.type].flat().includes('boolean') && ![property.type].flat().includes('array'))[0]
const header = 'pred_bat:\n  module: predbat\n  class: PredBat\n'
// More than CodeMirror's initial 3000-character parse, as in a real apps.yaml.
const filler = Array.from({ length: 200 }, (_, index) => `  # filler comment line ${index} to push later settings beyond the initial parse\n`).join('')

test('an error late in a long apps.yaml is marked on its setting, not at the start of the file', () => {
  const doc = `${header}${filler}  ${booleanSetting}: "maybe"\n`
  const errors = backendDiagnostics(doc)
  assert.equal(errors.length, 1, JSON.stringify(errors))
  assert.ok(errors[0].from > filler.length, `error at ${errors[0].from}: ${errors[0].message}`)
  assert.equal(doc.slice(errors[0].from, errors[0].to), '"maybe"')
})

test('YAML 1.1 booleans are read the way Predbat reads apps.yaml', () => {
  for (const value of ['on', 'off', 'yes', 'no', 'True', 'false']) {
    const doc = `${header}  ${booleanSetting}: ${value}\n`
    assert.deepEqual(backendDiagnostics(doc).map(error => error.message), [], value)
    assert.equal(typeof support.parseAppsYamlState(EditorState.create({ doc, extensions: [yaml()] })).data.pred_bat[booleanSetting], 'boolean', value)
  }
})

test('an error in a setting brought in by a YAML merge key is marked where the setting is written', () => {
  const doc = `${header}  shared: &shared\n    ${booleanSetting}: "maybe"\n  <<: *shared\n`
  const errors = backendDiagnostics(doc)
  assert.equal(errors.length, 1, JSON.stringify(errors))
  assert.equal(doc.slice(errors[0].from, errors[0].to), '"maybe"')
})

test('an error in a list item is marked on that item, in block and flow lists', () => {
  for (const [list, bad] of [
    ['\n    - true\n    - "maybe"', '"maybe"'],
    ['\n  - true\n  - "maybe"', '"maybe"'],
    [' [true, "maybe"]', '"maybe"'],
  ]) {
    const doc = `${header}${filler}  car_charging_exclusive:${list}\n`
    const errors = backendDiagnostics(doc)
    assert.equal(errors.length, 1, JSON.stringify(errors))
    assert.equal(doc.slice(errors[0].from, errors[0].to), bad, `${list}: ${errors[0].message} at ${errors[0].from}`)
  }
})

test('boolean settings accept the text and entity forms Predbat converts at runtime', () => {
  // get_arg() with a boolean default reads these through get_arg_bool(), and resolves an entity id first.
  for (const value of ["'false'", "'True'", "'off'", "'ON'", "'Enabled'", 'switch.car_exclusive', 'input_boolean.exclusive']) {
    assert.deepEqual(backendDiagnostics(`${header}  car_charging_exclusive:\n  - ${value}\n`).map(error => error.message), [], value)
    assert.deepEqual(backendDiagnostics(`${header}  car_charging_exclusive: ${value}\n`).map(error => error.message), [], value)
  }
  for (const value of ['"maybe"', '"tru"', '123']) {
    assert.ok(backendDiagnostics(`${header}  car_charging_exclusive:\n  - ${value}\n`).length, value)
  }
  assert.deepEqual(backendDiagnostics(`${header}  car_charging_exclusive:\n  - "maybe"\n`).map(error => error.message), ['Expected true or false (or on/off, yes/no, enabled/disabled, or an entity id), but received `maybe`.'])
})

test('template takes the same text booleans as other get_arg() boolean settings', () => {
  for (const value of ["'false'", "'no'", 'True', 'off']) {
    assert.deepEqual(backendDiagnostics(`${header}  template: ${value}\n`).map(error => error.message), [], value)
  }
  assert.ok(backendDiagnostics(`${header}  template: "maybe"\n`).length)
})

test('config switches set in apps.yaml accept only the text the switch loader reads as on or off', () => {
  // A CONFIG_ITEMS switch in apps.yaml becomes the item's default, and the loader reads text as on only for
  // on/true/enable: "yes" or "enabled" would silently turn the switch off, so the editor must not accept them.
  const switchName = backendDefinitions.config_items.find(item => item.type === 'switch' && !Object.hasOwn(backendDefinitions.specs, item.name)).name
  for (const value of ['true', "'false'", "'on'", "'OFF'", "'Enable'", "'disable'"]) {
    assert.deepEqual(backendDiagnostics(`${header}  ${switchName}: ${value}\n`).map(error => error.message), [], `${switchName}: ${value}`)
  }
  for (const value of ["'yes'", "'enabled'", 'switch.some_switch', '"maybe"']) {
    const errors = backendDiagnostics(`${header}  ${switchName}: ${value}\n`)
    assert.equal(errors.length, 1, `${switchName}: ${value}`)
    assert.doesNotMatch(errors[0].message, /\[oO\]/, 'message should not show the raw pattern')
  }
})

test('a config switch message lists only the forms a switch accepts', () => {
  const switchName = backendDefinitions.config_items.find(item => item.type === 'switch' && !Object.hasOwn(backendDefinitions.specs, item.name)).name
  assert.deepEqual(backendDiagnostics(`${header}  ${switchName}: 'yes'\n`).map(error => error.message), ['Expected true or false (or on/off or enable/disable), but received `yes`.'])
})
