import assert from 'node:assert/strict'
import { test } from 'node:test'

import { fakeHooks, loadTs, nodes, settle, text } from './load-ts.mjs'

const url = path => new URL(`../src/${path}`, import.meta.url)
const { parseHistoryQuery, historyQuery, historyCsv, columnName, formatDuration } = loadTs(url('utils/entityHistory.ts'), { URLSearchParams })
const plain = value => JSON.parse(JSON.stringify(value))

const row = (time, cells, extra = {}) => ({ time, cells, hidden: 0, details: [], ...extra })
const DATA = {
  days: 7, start: 0, end: 600_000, timezone: 'Europe/London',
  entities: [{ entity_id: 'sensor.soc', name: 'Battery', unit: 'kWh', state: '5.2', last_updated: '2026-07-23T12:00:00+00:00', attributes: { soc_max: '9.5' }, control: null }],
  columns: [{ entity_id: 'sensor.soc', attribute: null }],
  charts: [{ unit: 'kWh', lines: [{ name: 'Battery', points: [[0, 1], [300_000, 5.2]] }], timelines: [] }],
  rows: [
    row('2026-07-23T13:12:00+01:00', [['5.2', 'changed']], { details: [{ time: '2026-07-23T13:10:00+01:00', cells: [['4.8', 'reverted']] }] }),
    row('2026-07-23T11:00:00+01:00', [['4.8', null]], { hidden: 3 })
  ]
}

test('the page address and the API share one form, which is also the classic page\'s', () => {
  const chosen = parseHistoryQuery('?entity_id=sensor.a&entity_attribute=,soc,soc&entity_id=&entity_attribute=x&entity_id=sensor.b&days=30')
  assert.deepEqual(plain(chosen), { selections: [{ entity_id: 'sensor.a', attribute: null }, { entity_id: 'sensor.a', attribute: 'soc' }, { entity_id: 'sensor.b', attribute: null }], days: 30 })
  const query = historyQuery(chosen.selections, chosen.days)
  assert.equal(decodeURIComponent(query), 'entity_id=sensor.a&entity_attribute=,soc&entity_id=sensor.b&entity_attribute=&days=30')
  assert.deepEqual(plain(parseHistoryQuery(query)), plain(chosen))
  for (const search of ['?entity_id=sensor.a', '?entity_id=sensor.a&days=8', '?entity_id=sensor.a&days=x']) assert.equal(parseHistoryQuery(search).days, 7, search)
})

test('columns are named from the entity, attribute and unit', () => {
  assert.equal(columnName({ entity_id: 'sensor.soc', attribute: null }, DATA.entities), 'Battery (kWh)')
  assert.equal(columnName({ entity_id: 'sensor.soc', attribute: 'soc_max' }, DATA.entities), 'Battery - soc_max (kWh)')
  assert.equal(columnName({ entity_id: 'sensor.gone', attribute: null }, DATA.entities), 'sensor.gone')
})

test('the CSV has the table\'s rows, with quotes doubled', () => {
  const csv = historyCsv({ ...DATA, rows: [row('2026-07-23T13:00:00+01:00', [['say "hi", all', 'changed']]), ...DATA.rows.slice(1)] })
  assert.deepEqual(csv.split('\n'), ['"Time","Battery (kWh)"', '"2026-07-23T13:00:00+01:00","say ""hi"", all"', '"2026-07-23T11:00:00+01:00","4.8"'])
})

test('durations are short', () => {
  const minute = 60_000
  assert.deepEqual([0, 5, 60, 125, 1440, 1565].map(minutes => formatDuration(minutes * minute)), ['less than a minute', '5m', '1h', '2h 5m', '1d', '1d 2h 5m'])
})

/** Render a component as a function, with real state between renders. */
function mount(component, props = {}) {
  const { hooks, call } = component
  const render = () => { hooks.begin(); const tree = call(props); hooks.flush(); return tree }
  return { render, unmount: hooks.unmount }
}

function loadPage(search) {
  const hooks = fakeHooks()
  const requests = [], addresses = [], files = []
  const stub = name => { const component = () => null; Object.defineProperty(component, 'name', { value: name }); return component }
  const Lines = stub('Lines'), Timelines = stub('Timelines'), Table = stub('Table'), Card = stub('Card'), Picker = stub('Picker')
  const call = loadTs(url('pages/EntityHistoryPage.tsx'), {
    mocks: {
      react: hooks.react,
      '/EntityHistoryCharts': { HistoryLineChart: Lines, HistoryTimelineChart: Timelines },
      '/EntityHistoryTable': { __esModule: true, default: Table },
      '/EntityHistoryCard': { __esModule: true, default: Card },
      '/EntityPicker': { __esModule: true, default: Picker }
    },
    URLSearchParams, Error, Date,
    Blob: class { constructor(parts) { this.text = parts.join('') } },
    URL: { createObjectURL: blob => blob.text, revokeObjectURL() {} },
    document: { createElement: () => ({ click() { files.push([this.download, this.href]) } }) },
    window: { location: { search }, history: { replaceState: (_state, _title, address) => addresses.push(address) } },
    fetch: address => new Promise((resolve, reject) => requests.push({ address, resolve, reject }))
  }).default
  const page = mount({ hooks, call })
  page.render()
  return {
    ...page, requests, addresses, files, Lines, Timelines, Table, Card, Picker,
    async respond(index, data, status = 200) {
      requests[index].resolve({ ok: status === 200, status, json: async () => data })
      await settle()
      return page.render()
    }
  }
}

test('the page asks for the entity in its address and shows its state, chart and table', async () => {
  const page = loadPage('?entity_id=sensor.soc')
  const query = 'entity_id=sensor.soc&entity_attribute=&days=7'
  assert.deepEqual(page.requests.map(request => request.address), [`../api/entity_history?${query}`])
  assert.deepEqual(page.addresses, [`?${query}`])
  assert.match(text(page.render()), /Loading history/)
  // With no name yet, the ID is the heading and isn't repeated below it
  assert.equal(text(page.render()).match(/sensor\.soc/g).length, 1)

  const tree = await page.respond(0, DATA)
  const shown = text(tree)
  for (const expected of [/Battery/, /sensor\.soc/]) assert.match(shown, expected)
  assert.doesNotMatch(shown, /Loading|No history/)
  const types = nodes(tree).map(node => node.type)
  assert.ok(types.includes(page.Lines) && types.includes(page.Table) && types.includes(page.Card) && !types.includes(page.Timelines))
  assert.equal(page.requests.length, 1)
})

test('changing the range asks again and updates the address, and a late answer to the old one is dropped', async () => {
  const page = loadPage('?entity_id=sensor.soc')
  nodes(page.render()).find(node => node.type === 'select').props.onChange({ target: { value: '30' } })
  page.render()
  assert.match(page.requests[1].address, /days=30$/)
  assert.match(page.addresses.at(-1), /days=30$/)
  await page.respond(1, { ...DATA, entities: [{ ...DATA.entities[0], name: '30 days' }] })
  assert.match(text(await page.respond(0, DATA)), /30 days/)
})

test('an error is shown, and Refresh tries again and clears it', async () => {
  const page = loadPage('?entity_id=sensor.soc')
  let tree = await page.respond(0, { error: 'recorder is down' }, 500)
  assert.match(text(tree), /Unable to load the history: recorder is down/)
  assert.doesNotMatch(text(tree), /Loading/)
  nodes(tree).find(node => node.type === 'button' && /Refresh/.test(text(node))).props.onClick()
  page.render()
  tree = await page.respond(1, DATA)
  assert.doesNotMatch(text(tree), /Unable/)
  assert.match(text(tree), /Battery/)
})

test('a saved change loads the entity again', async () => {
  const page = loadPage('?entity_id=sensor.soc')
  nodes(await page.respond(0, DATA)).find(node => node.type === page.Card).props.onSaved()
  page.render()
  assert.equal(page.requests.length, 2)
  assert.equal(page.requests[1].address, page.requests[0].address)
})

test('an entity with nothing recorded says so', async () => {
  const page = loadPage('?entity_id=sensor.gone')
  const tree = await page.respond(0, { ...DATA, entities: [{ entity_id: 'sensor.gone', name: 'sensor.gone', unit: '', state: null, last_updated: null, attributes: {}, control: null }], charts: [], rows: [] })
  assert.match(text(tree), /No history was found/)
})

test('adding an entity asks for both and keeps them in the address', async () => {
  const page = loadPage('?entity_id=sensor.soc')
  const find = type => nodes(page.render()).find(node => node.type === type)
  await page.respond(0, DATA)
  assert.equal(find(page.Picker), undefined)
  nodes(page.render()).find(node => node.type === 'button' && /Add entity/.test(text(node))).props.onClick()
  assert.deepEqual(plain(find(page.Picker).props.chosen), ['sensor.soc'])
  find(page.Picker).props.onChoose('sensor.b')
  assert.match(text(page.render()), /2 entities/)
  assert.equal(find(page.Picker), undefined)
  assert.equal(page.requests.length, 2)
  assert.equal(page.addresses.at(-1), '?entity_id=sensor.soc&entity_attribute=&entity_id=sensor.b&entity_attribute=&days=7')
  // The old charts stay up while the new ones load
  assert.ok(find(page.Lines))
})

test('Download CSV saves the table', async () => {
  const page = loadPage('?entity_id=sensor.soc')
  nodes(await page.respond(0, DATA)).find(node => node.type === page.Table).props.onDownload()
  assert.deepEqual(page.files, [['entity_history.csv', historyCsv(DATA)]])
})

function card(selections, entity = DATA.entities[0]) {
  const chosen = []
  const Card = loadTs(url('components/EntityHistoryCard.tsx'), { mocks: { '/EntityControl': { __esModule: true, default: () => null } }, Date }).default
  const tree = Card({ entity, selections, onSelect: next => chosen.push(plain(next)), onSaved() {}, timezone: 'Europe/London' })
  const boxes = Object.fromEntries(nodes(tree).filter(node => node.type === 'li').map(item => [text(item).trim(), nodes(item).find(node => node.type === 'input').props]))
  return { tree, boxes, chosen, remove: nodes(tree).find(node => node.type === 'button') }
}

test('ticking attributes adds and removes them, and the last one stays', () => {
  const state = { entity_id: 'sensor.soc', attribute: null }, attribute = { entity_id: 'sensor.soc', attribute: 'soc_max' }
  const one = card([state])
  assert.match(text(one.tree), /5\.2 kWh/)
  assert.match(text(one.tree), /23 Jul 2026, 13:00/, 'the time is Predbat\'s, whatever the browser\'s language')
  assert.deepEqual(Object.entries(one.boxes).map(([name, { checked, disabled }]) => [name, checked, disabled]), [['State5.2', true, true], ['soc_max9.5', false, false]])
  one.boxes['State5.2'].onChange()
  assert.deepEqual(one.chosen, [])
  one.boxes['soc_max9.5'].onChange()
  assert.deepEqual(one.chosen, [[state, attribute]])
  assert.equal(one.remove, undefined)

  const other = { entity_id: 'sensor.b', attribute: null }
  const both = card([state, attribute, other])
  both.boxes['State5.2'].onChange()
  both.remove.props.onClick()
  assert.deepEqual(both.chosen, [[attribute, other], [other]])
})

test('an attribute the entity no longer has can still be unticked', () => {
  const { boxes, chosen } = card([{ entity_id: 'sensor.soc', attribute: 'gone' }, { entity_id: 'sensor.soc', attribute: null }])
  boxes.gone.onChange()
  assert.deepEqual(chosen, [[{ entity_id: 'sensor.soc', attribute: null }]])
})

test('the picker lists entities not yet shown, searches them, and can list all of Home Assistant\'s', async () => {
  const hooks = fakeHooks(), requests = [], picked = []
  const call = loadTs(url('components/EntityPicker.tsx'), {
    mocks: { react: hooks.react, '/Modal': { __esModule: true, default: 'dialog' } }, Error, Map, Set,
    fetch: address => new Promise(resolve => requests.push({ address, resolve }))
  }).default
  const { render } = mount({ hooks, call }, { chosen: ['sensor.a'], onChoose: id => picked.push(id), onClose() {} })
  const answer = async list => { requests.at(-1).resolve({ ok: true, json: async () => list }); await settle(); return render() }
  const buttons = () => nodes(render()).filter(node => node.type === 'button')
  const ids = () => buttons().map(button => text(nodes(button).find(node => node.type === 'code')))
  const input = type => nodes(render()).find(node => node.type === 'input' && node.props.type === type).props

  render()
  assert.equal(requests[0].address, '../api/entities')
  const entity = (id, name) => ({ id, name, group: 'G' })
  await answer([entity('sensor.a', 'Shown'), entity('sensor.b', 'Battery'), entity('sensor.b', 'Battery'), entity('sensor.c', 'Car')])
  assert.deepEqual(ids(), ['sensor.b', 'sensor.c'])
  input('search').onChange({ target: { value: 'CAR' } })
  assert.deepEqual(ids(), ['sensor.c'])
  buttons()[0].props.onClick()
  assert.deepEqual(picked, ['sensor.c'])

  input('search').onChange({ target: { value: '' } })
  input('checkbox').onChange({ target: { checked: true } })
  render()
  assert.equal(requests[1].address, '../api/entities?all=1')
  assert.match(text(await answer(Array.from({ length: 150 }, (_, index) => entity(`sensor.n${index}`, 'N')))), /Showing 100 of 150/)
  assert.equal(buttons().length, 100)
})

/** Expand the components inside a rendered tree that take a cells prop. */
const expand = tree => nodes(tree).flatMap(node => typeof node.type === 'function' && node.props.cells ? node.type(node.props) : [])

const mark = cell => nodes(cell).find(node => node.type === 'mark')?.props.className

function table(data) {
  const hooks = fakeHooks()
  const call = loadTs(url('components/EntityHistoryTable.tsx'), { mocks: { react: { ...hooks.react, Fragment: 'fragment' } }, Intl, Set }).default
  return mount({ hooks, call }, { data, onDownload() {} })
}

test('the table shows local times, marks changes and opens a row to its 5-minute slots', () => {
  const view = table(DATA)
  let tree = view.render()
  assert.match(text(tree), /Battery \(kWh\)/)
  assert.match(text(tree), /Thu,? 23 Jul,? 13:12/)
  assert.match(text(tree), /3 unchanged rows hidden/)
  assert.deepEqual(expand(tree).map(cell => [text(cell), mark(cell)]), [['5.2', 'is-changed'], ['4.8', undefined]])

  const toggle = () => nodes(view.render()).filter(node => node.type === 'button' && 'aria-expanded' in node.props)
  assert.equal(toggle().length, 1)
  assert.equal(toggle()[0].props['aria-expanded'], false)
  toggle()[0].props.onClick()
  tree = view.render()
  assert.equal(toggle()[0].props['aria-expanded'], true)
  assert.match(text(tree), /13:10/)
  assert.deepEqual(expand(tree).map(mark), ['is-changed', 'is-reverted', undefined])
  toggle()[0].props.onClick()
  assert.doesNotMatch(text(view.render()), /13:10/)
})

test('a long table is shown in parts', () => {
  const rows = Array.from({ length: 230 }, (_, index) => row(new Date(1.8e12 - index * 1_800_000).toISOString(), [[String(index), 'changed']]))
  const view = table({ ...DATA, rows })
  const more = () => nodes(view.render()).find(node => node.type === 'button' && /Show more/.test(text(node)))
  assert.equal(expand(view.render()).length, 100)
  assert.match(text(more()), /130 left/)
  more().props.onClick()
  more().props.onClick()
  assert.equal(expand(view.render()).length, 230)
  assert.equal(more(), undefined)
})

function drawChart(name, props) {
  const configurations = []
  class Chart {
    static register() {}
    constructor(_canvas, configuration) { configurations.push(configuration) }
    destroy() {}
  }
  const hooks = fakeHooks()
  hooks.react.useRef = () => ({ current: {} })
  const component = loadTs(url('components/EntityHistoryCharts.tsx'), {
    mocks: {
      react: hooks.react,
      'chart.js': { Chart },
      '/useThemeRevision': { useThemeRevision: () => 0 },
      '/chartZoom': { formatChartTimestamp: (value, _options, timezone) => `${value}@${timezone}` }
    },
    document: {}, getComputedStyle: () => ({ getPropertyValue: () => '' })
  })[name]
  hooks.begin()
  const tree = component(props)
  hooks.flush()
  return { tree, configuration: configurations[0] }
}

/** The colour keys in a rendered tree. */
const keys = tree => nodes(tree).filter(node => node.props?.items)

const range = { start: 0, end: 600_000, timezone: 'Europe/London' }

test('numbers are step lines over the whole range asked for, named only when there are several', () => {
  const { lines } = DATA.charts[0]
  const { tree, configuration } = drawChart('HistoryLineChart', { lines, unit: 'kWh', range })
  assert.deepEqual(plain(configuration.data.datasets[0].data), [{ x: 0, y: 1 }, { x: 300_000, y: 5.2 }])
  assert.equal(configuration.data.datasets[0].stepped, true)
  assert.deepEqual([configuration.options.scales.x.min, configuration.options.scales.x.max], [0, 600_000])
  assert.equal(configuration.options.plugins.tooltip.callbacks.label({ dataset: { label: 'Battery' }, parsed: { y: 5.2 } }), 'Battery: 5.2 kWh')
  assert.equal(configuration.options.plugins.tooltip.callbacks.title([{ parsed: { x: 5 } }]), '5@Europe/London')
  assert.equal(keys(tree).length, 0)
  const two = drawChart('HistoryLineChart', { lines: [...lines, { name: 'Other', points: [] }], unit: '', range })
  assert.deepEqual(keys(two.tree)[0].props.items.map(([name]) => name), ['Battery', 'Other'])
  assert.notEqual(two.configuration.data.datasets[0].borderColor, two.configuration.data.datasets[1].borderColor)
})

test('states are bars in their own colours, with how long each lasted', () => {
  const timelines = [{ name: 'Status', ranges: [[0, 300_000, 'Idle'], [300_000, 600_000, 'Charging']], colours: { Idle: 'grey', Charging: 'gold' } }]
  const { tree, configuration } = drawChart('HistoryTimelineChart', { timelines, range })
  const [key] = keys(tree)
  assert.equal(text(key.type(key.props)), 'IdleCharging')
  const many = Object.fromEntries(Array.from({ length: 13 }, (_, index) => [`State ${index}`, 'grey']))
  assert.equal(keys(drawChart('HistoryTimelineChart', { timelines: [{ name: 'Text', ranges: [], colours: many }], range }).tree).length, 0)
  const [dataset] = configuration.data.datasets
  assert.deepEqual(plain(dataset.data.map(({ x, y }) => [x, y])), [[[0, 300_000], 'Status'], [[300_000, 600_000], 'Status']])
  assert.deepEqual(plain(dataset.backgroundColor), ['grey', 'gold'])
  assert.deepEqual(plain(configuration.options.plugins.tooltip.callbacks.label({ raw: dataset.data[1] })), ['Charging', '300000@Europe/London to 600000@Europe/London', '5m'])

  // A label is written only where it fits, and in the part of its bar that zooming leaves in view
  const written = []
  const ctx = { save() {}, restore() {}, measureText: label => ({ width: label.length * 6 }), strokeText() {}, fillText: (label, x) => written.push([label, x]) }
  const bars = [{ base: -100, x: 60, y: 5 }, { base: 60, x: 80, y: 5 }]
  // Like Chart.js, getDatasetMeta needs to be called on the chart
  const chart = { ctx, bars, chartArea: { left: 0, right: 200 }, data: configuration.data, getDatasetMeta() { return { data: this.bars.map(bar => ({ getProps: () => bar })) } } }
  configuration.plugins[0].afterDatasetsDraw(chart)
  assert.deepEqual(written, [['Idle', 30]])
})

test('the entity list links to the history page', () => {
  const hooks = fakeHooks()
  hooks.react.useState = initial => [initial instanceof Function ? initial() : Array.isArray(initial) ? [{ id: 'sensor.a&b', name: 'A', group: 'G' }] : initial, () => {}]
  const page = loadTs(url('pages/EntitiesPage.tsx'), { mocks: { react: hooks.react, '/useStoredState': { useStoredState: () => ['false', () => {}] } }, encodeURIComponent, fetch: () => new Promise(() => {}) }).default
  hooks.begin()
  assert.ok(nodes(page({ timezone: 'Europe/London' })).some(node => node.type === 'a' && node.props.href === './entity?entity_id=sensor.a%26b'))
})

const limits = { min: null, max: null, step: null, options: [] }

function control(state, info) {
  const hooks = fakeHooks()
  const posts = [], saved = []
  const call = loadTs(url('components/EntityControl.tsx'), {
    mocks: { react: hooks.react }, Error,
    FormData: class { constructor(form) { this.form = form } get() { return this.form.value } },
    fetch: (address, options) => new Promise((resolve, reject) => posts.push({ address, ...options, resolve, reject }))
  }).default
  const props = { entity: { ...DATA.entities[0], entity_id: 'x.y', state, control: info && { ...limits, ...info } }, onSaved: () => saved.push(true) }
  const { render } = mount({ hooks, call }, props)
  const find = type => nodes(render()).find(node => node.type === type)
  return {
    posts, saved, render, find, props,
    submit(value) { find('form').props.onSubmit({ preventDefault() {}, currentTarget: { value } }) },
    async answer(status, data = {}) { posts.at(-1).resolve({ ok: status === 200, status, json: async () => data }); await settle(); return render() }
  }
}

test('an entity that cannot be changed has no control', () => {
  assert.equal(control('1', null).render(), null)
})

test('a switch saves at once and shows the new value until the entity is loaded again', async () => {
  const view = control('off', { type: 'toggle' })
  assert.equal(view.find('input').props.checked, false)
  view.find('input').props.onChange({ target: { checked: true } })
  assert.deepEqual([view.posts[0].address, view.posts[0].method, JSON.parse(view.posts[0].body)], ['../api/entity', 'POST', { entity_id: 'x.y', value: 'on' }])
  assert.deepEqual([view.find('input').props.checked, view.find('input').props.disabled], [true, true])
  await view.answer(200)
  assert.equal(view.saved.length, 1)
  assert.deepEqual([view.find('input').props.checked, view.find('input').props.disabled], [true, false])
  // Predbat did not take the change: the state it reports wins
  view.props.entity = { ...view.props.entity }
  assert.equal(view.find('input').props.checked, false)
})

test('a refused change goes back to the old value and says why', async () => {
  const view = control('one', { type: 'select', options: ['one', 'two', ''] })
  assert.deepEqual(nodes(view.render()).filter(node => node.type === 'option').map(text), ['one', 'two', 'None'])
  view.find('select').props.onChange({ target: { value: 'two' } })
  assert.equal(view.find('select').props.value, 'two')
  const tree = await view.answer(400, { error: 'two is not one of the options' })
  assert.match(text(tree), /Not saved\. two is not one of the options/)
  assert.equal(view.find('select').props.value, 'one')
  assert.equal(view.saved.length, 0)
})

test('a select whose state is not an option still shows that state', () => {
  const view = control('old', { type: 'select', options: ['one'] })
  assert.deepEqual(nodes(view.render()).filter(node => node.type === 'option').map(text), ['old', 'one'])
})

test('a number is only sent when it is a number within its limits', async () => {
  const view = control('4', { type: 'number', min: 0, max: 9.5, step: 0.1 })
  for (const value of ['', 'abc', '-1', '9.6']) {
    view.submit(value)
    assert.match(text(view.render()), /Not saved\. Enter a number of at least 0 and at most 9\.5\./, value)
  }
  assert.equal(view.posts.length, 0)
  view.submit('9.5')
  assert.equal(JSON.parse(view.posts[0].body).value, '9.5')
  assert.doesNotMatch(text(await view.answer(200)), /Not saved/)
  assert.equal(view.saved.length, 1)
})
