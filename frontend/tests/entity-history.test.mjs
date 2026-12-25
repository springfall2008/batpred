import assert from 'node:assert/strict'
import { test } from 'node:test'

import { fakeHooks, loadTs, nodes, settle, text } from './load-ts.mjs'

const url = path => new URL(`../src/${path}`, import.meta.url)
const { parseHistoryQuery, historyQuery, columnName, formatDuration } = loadTs(url('utils/entityHistory.ts'), { URLSearchParams })
const plain = value => JSON.parse(JSON.stringify(value))

const row = (time, cells, extra = {}) => ({ time, cells, hidden: 0, details: [], ...extra })
const DATA = {
  days: 7, start: 0, end: 600_000, timezone: 'Europe/London',
  entities: [{ entity_id: 'sensor.soc', name: 'Battery', unit: 'kWh', state: '5.2', last_updated: '2026-07-23T12:00:00+00:00', attributes: { soc_max: '9.5' } }],
  columns: [{ entity_id: 'sensor.soc', attribute: null }],
  charts: [{ unit: 'kWh', lines: [{ name: 'Battery', points: [[0, 1], [300_000, 5.2]] }], timelines: [] }],
  rows: [
    row('2026-07-23T13:12:00+01:00', [['5.2', 'changed']], { details: [{ time: '2026-07-23T13:10:00+01:00', cells: [['4.8', 'reverted']] }] }),
    row('2026-07-23T11:00:00+01:00', [['4.8', null]], { hidden: 3 })
  ]
}

test('the page address and the API share one form, which is also the classic page\'s', () => {
  const chosen = parseHistoryQuery('?entity_id=sensor.a&entity_attribute=,soc&entity_id=&entity_attribute=x&entity_id=sensor.b&days=30')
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
  const requests = [], addresses = []
  const stub = name => { const component = () => null; Object.defineProperty(component, 'name', { value: name }); return component }
  const Lines = stub('Lines'), Timelines = stub('Timelines'), Table = stub('Table')
  const call = loadTs(url('pages/EntityHistoryPage.tsx'), {
    mocks: {
      react: hooks.react,
      '/EntityHistoryCharts': { HistoryLineChart: Lines, HistoryTimelineChart: Timelines },
      '/EntityHistoryTable': { __esModule: true, default: Table }
    },
    URLSearchParams, Error, Date,
    window: { location: { search }, history: { replaceState: (_state, _title, address) => addresses.push(address) } },
    fetch: address => new Promise((resolve, reject) => requests.push({ address, resolve, reject }))
  }).default
  const page = mount({ hooks, call })
  page.render()
  return {
    ...page, requests, addresses, Lines, Timelines, Table,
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

  const tree = await page.respond(0, DATA)
  const shown = text(tree)
  for (const expected of [/Battery/, /sensor\.soc/, /5\.2 kWh/, /soc_max9\.5/]) assert.match(shown, expected)
  assert.doesNotMatch(shown, /Loading|No history/)
  const types = nodes(tree).map(node => node.type)
  assert.ok(types.includes(page.Lines) && types.includes(page.Table) && !types.includes(page.Timelines))
  assert.equal(page.requests.length, 1)
})

test('changing the range asks again and updates the address, and a late answer to the old one is dropped', async () => {
  const page = loadPage('?entity_id=sensor.soc')
  nodes(page.render()).find(node => node.type === 'select').props.onChange({ target: { value: '30' } })
  page.render()
  assert.match(page.requests[1].address, /days=30$/)
  assert.match(page.addresses.at(-1), /days=30$/)
  await page.respond(1, { ...DATA, entities: [{ ...DATA.entities[0], state: '30 days' }] })
  assert.match(text(await page.respond(0, DATA)), /30 days kWh/)
})

test('an error is shown, and Refresh tries again and clears it', async () => {
  const page = loadPage('?entity_id=sensor.soc')
  let tree = await page.respond(0, { error: 'recorder is down' }, 500)
  assert.match(text(tree), /Unable to load the history: recorder is down/)
  assert.doesNotMatch(text(tree), /Loading/)
  nodes(tree).find(node => node.type === 'button').props.onClick()
  page.render()
  tree = await page.respond(1, DATA)
  assert.doesNotMatch(text(tree), /Unable/)
  assert.match(text(tree), /5\.2 kWh/)
})

test('an entity with nothing recorded says so', async () => {
  const page = loadPage('?entity_id=sensor.gone')
  const tree = await page.respond(0, { ...DATA, entities: [{ entity_id: 'sensor.gone', name: 'sensor.gone', unit: '', state: null, last_updated: null, attributes: {} }], charts: [], rows: [] })
  assert.match(text(tree), /Unavailable/)
  assert.match(text(tree), /No history was found/)
})

/** Expand the components inside a rendered tree that take a cells prop. */
const expand = tree => nodes(tree).flatMap(node => typeof node.type === 'function' && node.props.cells ? node.type(node.props) : [])

const mark = cell => nodes(cell).find(node => node.type === 'mark')?.props.className

function table(data) {
  const hooks = fakeHooks()
  const call = loadTs(url('components/EntityHistoryTable.tsx'), { mocks: { react: { ...hooks.react, Fragment: 'fragment' } }, Intl, Set }).default
  return mount({ hooks, call }, { data })
}

test('the table shows local times, marks changes and opens a row to its 5-minute slots', () => {
  const view = table(DATA)
  let tree = view.render()
  assert.match(text(tree), /Battery \(kWh\)/)
  assert.match(text(tree), /Thu,? 23 Jul,? 13:12/)
  assert.match(text(tree), /3 unchanged rows hidden/)
  assert.deepEqual(expand(tree).map(cell => [text(cell), mark(cell)]), [['5.2', 'is-changed'], ['4.8', undefined]])

  const toggle = () => nodes(view.render()).filter(node => node.type === 'button')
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
  const more = () => nodes(view.render()).find(node => node.type === 'button')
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
  assert.ok(nodes(page()).some(node => node.type === 'a' && node.props.href === './entity?entity_id=sensor.a%26b'))
})
