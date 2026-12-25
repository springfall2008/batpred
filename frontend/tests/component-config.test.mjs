import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import test from 'node:test'

import { runTs } from './load-ts.mjs'

const source = readFileSync(new URL('../src/utils/componentConfig.ts', import.meta.url), 'utf8')
const { initialFieldState, validateFieldValue, buildConfigSave } = runTs(source, { JSON, Number, Array, String, Object, isFinite })

const arg = (config_key, type, current_value, extra = {}) => ({ config_key, type, current_value, required: false, required_or: false, secret: false, default: null, options: null, ...extra })

test('starts each field from its current value', () => {
  assert.deepEqual(JSON.parse(JSON.stringify(initialFieldState(arg('wallbox_username', 'text', 'me@example.com')))), { present: true, text: 'me@example.com', checked: false, items: [] })
  assert.equal(initialFieldState(arg('wallbox_username', 'text', '')).present, false)
  assert.equal(initialFieldState(arg('wallbox_poll_seconds', 'integer', 120)).text, '120')
  assert.equal(initialFieldState(arg('wallbox_automatic', 'boolean', true)).checked, true)
  assert.equal(initialFieldState(arg('wallbox_automatic', 'boolean', null)).present, false)
  assert.deepEqual([...initialFieldState(arg('ids', 'string_list', ['a', 'b'])).items], ['a', 'b'])
  assert.deepEqual([...initialFieldState(arg('ids', 'string_list', 'a')).items], ['a'])
  assert.deepEqual([...initialFieldState(arg('ids', 'string_list', null)).items], [''])
  assert.equal(initialFieldState(arg('map', 'dict', { a: 1 })).text, '{\n  "a": 1\n}')
})

test('validates integers and floats, and allows an empty value', () => {
  assert.equal(validateFieldValue('integer', '12'), '')
  assert.equal(validateFieldValue('integer', '-3'), '')
  assert.equal(validateFieldValue('integer', '1.5'), 'Must be a valid integer')
  assert.equal(validateFieldValue('float', '1.5'), '')
  assert.equal(validateFieldValue('float', 'abc'), 'Must be a valid number')
  assert.equal(validateFieldValue('float', ''), '')
  assert.equal(validateFieldValue('text', 'anything'), '')
})

test('an untouched form saves nothing', () => {
  const args = [
    arg('wallbox_username', 'text', 'me@example.com'),
    arg('wallbox_poll_seconds', 'integer', 120),
    arg('wallbox_automatic', 'boolean', true),
    arg('ids', 'string_list', ['a']),
    arg('map', 'dict', { a: 1 }),
    arg('unset_list', 'string_list', null)
  ]
  const states = Object.fromEntries(args.map((item) => [item.config_key, initialFieldState(item)]))
  const result = buildConfigSave(args, states)
  assert.deepEqual({ ...result.changes }, {})
  assert.deepEqual([...result.deletions], [])
})

test('collects changes, additions and deletions', () => {
  const args = [
    arg('wallbox_username', 'text', 'me@example.com', { required: true }),
    arg('wallbox_poll_seconds', 'integer', 120),
    arg('wallbox_automatic', 'boolean', true),
    arg('wallbox_control', 'boolean', null),
    arg('ids', 'string_list', ['a']),
    arg('map', 'dict', { a: 1 })
  ]
  const states = Object.fromEntries(args.map((item) => [item.config_key, initialFieldState(item)]))
  states.wallbox_username = { ...states.wallbox_username, present: false }
  states.wallbox_poll_seconds = { ...states.wallbox_poll_seconds, text: ' 60 ' }
  states.wallbox_automatic = { ...states.wallbox_automatic, checked: false }
  states.wallbox_control = { ...states.wallbox_control, present: true, checked: false }
  states.ids = { ...states.ids, items: ['a', ' ', 'b'] }
  states.map = { ...states.map, text: 'a: 2' }
  const result = buildConfigSave(args, states)
  assert.deepEqual({ ...result.changes }, { wallbox_poll_seconds: '60', wallbox_automatic: false, wallbox_control: false, ids: ['a', 'b'], map: 'a: 2' })
  assert.deepEqual([...result.deletions], ['wallbox_username'])
  assert.deepEqual([...result.missingRequired], ['wallbox_username'])
})

test('clearing a set value deletes it; clearing an unset one does nothing', () => {
  const args = [arg('a', 'text', 'x'), arg('b', 'text', null), arg('c', 'string_list', ['y']), arg('d', 'dict', { k: 1 })]
  const states = Object.fromEntries(args.map((item) => [item.config_key, initialFieldState(item)]))
  states.a = { ...states.a, text: '  ' }
  states.b = { ...states.b, present: true, text: '' }
  states.c = { ...states.c, items: [''] }
  states.d = { ...states.d, text: '' }
  const result = buildConfigSave(args, states)
  assert.deepEqual({ ...result.changes }, {})
  assert.deepEqual([...result.deletions], ['a', 'c', 'd'])
})

test('edits an integer list one number at a time and saves numbers', () => {
  const days = arg('days_previous', 'integer_list', [1, 7])
  const state = initialFieldState(days)
  assert.deepEqual([...state.items], ['1', '7'])
  assert.deepEqual({ ...buildConfigSave([days], { days_previous: state }).changes }, {})
  assert.equal(validateFieldValue('integer_list', 'x'), 'Must be a valid integer')
  const result = buildConfigSave([days], { days_previous: { ...state, items: ['1', '14', ''] } })
  assert.equal(JSON.stringify(result.changes), '{"days_previous":[1,14]}')
})

test('reads the same words as on that Predbat does', () => {
  for (const value of ['on', 'True', 'yes', 'enable']) assert.equal(initialFieldState(arg('mcp_enable', 'boolean', value)).checked, true)
  for (const value of ['off', 'False', 'no', false]) assert.equal(initialFieldState(arg('mcp_enable', 'boolean', value)).checked, false)
})

test('an on/off setting that is not set starts at its default', () => {
  assert.equal(initialFieldState(arg('solax_enable_controls', 'boolean', null, { default: true })).checked, true)
  assert.equal(initialFieldState(arg('solax_enable_controls', 'boolean', false, { default: true })).checked, false)
  assert.equal(initialFieldState(arg('solax_automatic', 'boolean', null, { default: false })).checked, false)
})
