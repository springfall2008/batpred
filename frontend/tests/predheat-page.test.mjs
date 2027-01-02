import assert from 'node:assert/strict'
import { test } from 'node:test'

import { fakeHooks, loadTs, nodes, settle, text } from './load-ts.mjs'

const url = name => new URL(`../src/${name}`, import.meta.url)
const { draftOf, draftText, predheatChanges } = loadTs(url('utils/predheatSettings.ts'))
const same = (actual, expected) => assert.deepEqual(JSON.parse(JSON.stringify(actual)), expected)

const settings = [
  { name: 'heat_volume', type: 'number', section: 'system', label: 'Water volume', description: '', value: '75', default: 200 },
  { name: 'mode', type: 'choice', section: 'system', label: 'Type', description: '', value: null, default: 'pump', allowed: ['gas', 'pump'] },
  { name: 'smart_thermostat', type: 'boolean', section: 'system', label: 'Smart', description: '', value: false },
  { name: 'days_previous', type: 'integer_list', section: 'system', label: 'Days', description: '', value: ['7'] },
  { name: 'internal_temperature', type: 'entity_list', section: 'system', label: 'Indoor', description: '', value: ['sensor.in'] },
  { name: 'weather_compensation', type: 'table', section: 'system', label: 'Curve', description: '', value: null, columns: ['Outdoor', 'Flow'] }
]

test('only settings that differ are saved, without blank rows', () => {
  const saved = draftOf(settings)
  same(predheatChanges(settings, saved, saved), {})
  same(predheatChanges(settings, saved, { ...saved, heat_volume: ' 75 ', internal_temperature: ['sensor.in', ''], weather_compensation: [['', '']] }), {})
  same(predheatChanges(settings, saved, { ...saved, heat_volume: '', mode: 'gas', smart_thermostat: true, days_previous: '7, 14', internal_temperature: ['sensor.in', 'sensor.b'], weather_compensation: [['-3', '45'], ['', '']] }), {
    heat_volume: null, mode: 'gas', smart_thermostat: true, days_previous: ['7', '14'], internal_temperature: ['sensor.in', 'sensor.b'], weather_compensation: [['-3', '45']]
  })
  same(predheatChanges(settings, saved, { ...saved, weather_compensation: [['5', '']] }), { weather_compensation: [['5', '']] })
})

test('several edits are saved in one request, and a refused save keeps them', async () => {
  const hooks = fakeHooks(), focused = [], posts = [], replies = [{ success: false, message: 'Nothing was saved.', errors: { heat_volume: 'Enter a number.' } }, { success: true, restarting: true }]
  const { default: PredheatPage } = loadTs(url('pages/PredheatPage.tsx'), {
    Error, Promise, Object,
    window: { addEventListener() {}, removeEventListener() {}, scrollTo() {}, setInterval: () => 1, clearInterval() {} },
    document: { addEventListener() {}, removeEventListener() {}, querySelector: () => /Enter a number/.test(text(latest)) ? { focus: () => focused.push('field'), scrollIntoView() {} } : null },
    fetch: async (_address, options) => {
      if (!options.method) return { ok: true, json: async () => ({ configured: true, enabled: false, sections: [{ id: 'system', title: 'System' }], settings }) }
      posts.push(JSON.parse(options.body))
      return { ok: true, json: async () => replies.shift() }
    },
    mocks: { react: hooks.react }
  })
  let latest
  const render = () => { hooks.begin(); latest = PredheatPage(); hooks.flush(); return latest }
  const button = label => nodes(render()).find(node => node.type === 'button' && text(node) === label).props
  const setting = name => nodes(render()).find(node => node.props?.setting?.name === name).props
  const confirm = async () => { button('Save').onClick(); nodes(render()).find(node => node.props?.confirmLabel === 'Save').props.onConfirm(); await settle() }
  render()
  await settle()
  assert.equal(button('Save').disabled, true)

  setting('heat_volume').onChange('lots')
  setting('mode').onChange('gas')
  nodes(render()).find(node => node.props?.role === 'switch').props.onChange({ target: { checked: true } })
  assert.match(text(render()), /3 unsaved changes/)
  await confirm()
  same(posts, [{ changes: { heat_volume: 'lots', mode: 'gas' }, enabled: true }])
  assert.match(text(render()), /Nothing was saved.*Enter a number\./s)
  assert.match(text(render()), /3 unsaved changes/)
  same(focused, ['field'])

  setting('heat_volume').onChange('80')
  assert.doesNotMatch(text(render()), /Enter a number/)
  await confirm()
  assert.equal(posts[1].changes.heat_volume, '80')
  assert.match(text(render()), /Predbat is restarting/)
  assert.match(text(render()), /No unsaved changes/)
  same(focused, ['field'])
})

test('a number a sensor can supply offers to find one, and other numbers do not', () => {
  const hooks = fakeHooks(), waits = []
  const { default: PredheatPage } = loadTs(url('pages/PredheatPage.tsx'), { Error, Promise, Object, window: { setInterval: (_refresh, wait) => { waits.push(wait) }, clearInterval() {} }, document: { addEventListener() {}, removeEventListener() {} }, fetch: async () => ({ ok: true, json: async () => ({ cards: [{ label: 'COP', value: '3.4', detail: 'Over 8 days' }], configured: true, enabled: false, sections: [{ id: 'system', title: 'System' }], settings: [{ name: 'heating_cop', section: 'system', type: 'number', sensor: true, label: 'Efficiency (COP)', description: '', value: '4' }, settings.find(({ name }) => name === 'heat_volume')] }) }), mocks: { react: hooks.react } })
  const render = () => { hooks.begin(); const tree = PredheatPage(); hooks.flush(); return tree }
  render()
  return settle().then(() => {
    const inputs = nodes(render()).filter(node => node.props?.setting?.name)
    const finds = inputs.map(node => { hooks.begin(); return nodes(node.type(node.props)).some(child => /^Find an entity/.test(child.props?.['aria-label'] ?? '')) })
    same(finds, [true, false])
    same(waits, [300000])
    assert.match(text(render()), /COP.*3\.4.*Over 8 days/s)
  })
})

test('removing the last row moves focus to Add point, and other rows keep it', () => {
  const hooks = fakeHooks(), focused = [], changes = []
  const { default: PredheatPage } = loadTs(url('pages/PredheatPage.tsx'), { Error, Promise, Object, window: { setInterval: () => 1, clearInterval() {} }, document: { addEventListener() {}, removeEventListener() {} }, fetch: async () => ({ ok: true, json: async () => ({ configured: true, enabled: false, sections: [{ id: 'system', title: 'System' }], settings: [{ ...settings.at(-1), value: [['-5', '45'], ['15', '28']] }, { ...settings[4], required: true }] }) }), mocks: { react: hooks.react } })
  const render = () => { hooks.begin(); const tree = PredheatPage(); hooks.flush(); return tree }
  render()
  return settle().then(() => {
    const [table, entities] = nodes(render()).filter(node => node.props?.setting?.name)
    const event = { currentTarget: { closest: () => ({ querySelector: selector => ({ focus: () => focused.push(selector) }) }) } }
    hooks.begin()
    const removes = nodes(table.type({ ...table.props, onChange: value => changes.push(value) })).filter(node => /^Remove/.test(node.props?.['aria-label'] ?? ''))
    removes[0].props.onClick(event)
    same(focused, [])
    removes[1].props.onClick(event)
    same(focused, ['.predheat-add'])
    same(changes, [[['15', '28']], [['-5', '45']]])
    hooks.begin()
    const input = nodes(entities.type(entities.props)).find(node => node.type === 'input').props
    same([input.required, input.autoCapitalize, input.autoCorrect, input.id], [true, 'none', 'off', 'predheat-internal_temperature'])
  })
})

test('blank cards hold the space until the real ones arrive', async () => {
  const hooks = fakeHooks()
  let arrive
  const { default: PredheatPage } = loadTs(url('pages/PredheatPage.tsx'), { Error, Promise, Object, window: { setInterval: () => 1, clearInterval() {} }, document: { addEventListener() {}, removeEventListener() {} }, fetch: async address => address.endsWith('summary') ? new Promise(resolve => { arrive = () => resolve({ json: async () => ({ cards: [{ label: 'Indoors', value: '20°C', detail: '' }] }) }) }) : { ok: true, json: async () => ({ configured: true, enabled: true, sections: [], settings: [{ name: 'heating_energy', section: 'sensors', type: 'entity', label: 'Energy used', value: 'sensor.energy' }] }) }, mocks: { react: hooks.react } })
  const summary = () => { hooks.begin(); const tree = PredheatPage(); hooks.flush(); return nodes(tree).find(node => node.type === 'dl') }
  assert.equal(summary(), undefined)
  await settle()
  same([nodes(summary()).filter(node => node.type === 'dt').length, summary().props['aria-hidden']], [5, true])
  arrive()
  await settle()
  same([nodes(summary()).filter(node => node.type === 'dt').map(text), summary().props['aria-hidden']], [['Indoors'], false])
})

test('chosen suggestions fill in the page, and one that could not be worked out says why', async () => {
  const curve = [['-5', '45'], ['15', '28']], used = [], hooks = fakeHooks()
  const { default: PredheatSuggestions } = loadTs(url('components/PredheatSuggestions.tsx'), {
    Error, Object,
    fetch: async () => ({ ok: true, json: async () => ({ suggestions: [{ name: 'weather_compensation', value: curve, basis: '200 hours' }, { name: 'heat_volume', value: '90', basis: 'x' }, { name: 'heat_output', problem: 'Choose a sensor.' }] }) }),
    mocks: { react: hooks.react }
  })
  let closed = 0
  const render = () => { hooks.begin(); const tree = PredheatSuggestions({ settings, draft: draftOf(settings), unsaved: true, onUse: values => used.push(values), onClose: () => closed++ }); hooks.flush(); return tree }
  render()
  await settle()
  const boxes = () => nodes(render()).filter(node => node.props?.type === 'checkbox')
  const useButton = () => nodes(render().props.footer).find(node => node.type === 'button' && text(node) === 'Use selected').props
  assert.equal(boxes().length, 2)
  assert.match(text(render()), /45° at -5°C, 28° at 15°C.*not set.*now 75.*Choose a sensor\./s)
  assert.equal(useButton().disabled, true)
  boxes()[0].props.onChange({ target: { checked: true } })
  useButton().onClick()
  same(used, [{ weather_compensation: curve }])
  assert.equal(closed, 1)
  assert.equal(draftText('90', 'W'), '90 W')
})

test('choosing an entity offers only the right kind, from all of Home Assistant', async () => {
  const hooks = fakeHooks(), asked = [], chosen = []
  const { default: EntityPicker } = loadTs(url('components/EntityPicker.tsx'), {
    Error, Map,
    fetch: async address => { asked.push(address); return { ok: true, json: async () => [{ id: 'weather.home', name: 'Home' }, { id: 'weather.old', name: 'Old' }, { id: 'sensor.weather', name: 'Outdoors' }] } },
    mocks: { react: hooks.react }
  })
  const render = () => { hooks.begin(); const tree = EntityPicker({ chosen: ['weather.old'], homeAssistant: true, domain: 'weather', onChoose: id => chosen.push(id), onClose() {} }); hooks.flush(); return tree }
  render()
  await settle()
  const offered = nodes(render()).filter(node => node.type === 'button')
  same(asked, ['../api/entities?all=1'])
  assert.equal(offered.length, 1)
  offered[0].props.onClick()
  same(chosen, ['weather.home'])
})
