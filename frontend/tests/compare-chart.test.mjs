import assert from 'node:assert/strict'
import fs from 'node:fs'
import { createRequire } from 'node:module'
import { test } from 'node:test'

import { nodes, runTs, text } from './load-ts.mjs'

const require = createRequire(import.meta.url)
const source = fs.readFileSync(new URL('../src/pages/ComparePage.tsx', import.meta.url), 'utf8')
const component = source.slice(source.indexOf('function ComparisonChart('), source.indexOf('/** Compare configured tariffs'))
const loaded = runTs(`${component}\nmodule.exports = ComparisonChart`, {
  require, colours: ['#2563eb'], ACTUAL: 'actual', ACTUAL_NO_CAR: 'no car', useState: initial => [initial, () => {}],
  useThemeRevision: () => 0, useRef: () => ({ current: null }), useEffect: () => {}
})

const empty = { tariffs: [], actual: {}, actual_no_car: {} }
const canvas = props => nodes(loaded(props)).find(node => node.type === 'canvas')

test('comparison canvases expose distinct accessible names and an image role', () => {
  const daily = canvas({ data: empty })
  const rolling = canvas({ data: empty, rolling: true })
  assert.equal(daily.type, 'canvas')
  assert.equal(daily.props.role, 'img')
  assert.equal(daily.props['aria-label'], 'Daily true cost comparison of tariffs and actual costs')
  assert.equal(rolling.props.role, 'img')
  assert.equal(rolling.props['aria-label'], '7-day rolling average tariff cost comparison')
})

test('the Actual line follows the theme and dates are read in UTC, in the tooltip too', () => {
  let config
  const chart = runTs(`${component}\nmodule.exports = ComparisonChart`, {
    require, colours: ['#2563eb'], ACTUAL: 'actual', ACTUAL_NO_CAR: 'no car', useState: initial => [initial, () => {}], document: {}, roundTimeTicks() {},
    getComputedStyle: () => ({ getPropertyValue: name => name === '--color-text' ? '#f8fafc' : '' }),
    Chart: class { constructor(_canvas, options) { config = options } destroy() {} },
    toChartPoints: series => Object.entries(series).map(([day, y]) => ({ x: Date.parse(day), y })),
    formatChartTimestamp: (value, options, timezone) => `${new Intl.DateTimeFormat('en-GB', { ...options, timeZone: timezone ?? 'America/New_York' }).format(value)}`,
    formatMajorCurrency: String, useThemeRevision: () => 0, useRef: () => ({ current: {} }), useEffect: effect => effect()
  })
  chart({ data: { tariffs: [], actual: { '2026-12-16': 1 }, actual_no_car: {} } })
  const [actual] = config.data.datasets
  assert.equal(actual.borderColor, '#f8fafc')
  assert.equal(config.options.scales.x.ticks.callback(actual.data[0].x), '16 Dec')
  assert.match(config.options.plugins.tooltip.callbacks.title([{ parsed: { x: actual.data[0].x } }]), /Wed.*16 Dec/)
})

test('the legend lists every drawn series as a button that hides it', () => {
  let config, hidden = []
  const chart = runTs(`${component}\nmodule.exports = ComparisonChart`, {
    require, colours: ['#2563eb', '#f59e0b'], ACTUAL: ' actual', ACTUAL_NO_CAR: ' actual_no_car', document: {}, roundTimeTicks() {},
    getComputedStyle: () => ({ getPropertyValue: () => '' }),
    Chart: class { constructor(_canvas, options) { config = options } destroy() {} },
    toChartPoints: series => Object.entries(series).map(([day, y]) => ({ x: Date.parse(day), y })),
    useState: () => [hidden, next => { hidden = next }],
    useThemeRevision: () => 0, useRef: () => ({ current: {} }), useEffect: effect => effect()
  })
  const day = { '2026-12-16': 1 }
  const data = {
    tariffs: [{ id: 'agile', name: 'Agile', history: day, rolling7: day }, { id: 'new', name: 'No results yet', history: {}, rolling7: {} }, { id: 'flux', name: 'Flux', history: day, rolling7: {} }],
    actual: day, actual_no_car: day
  }
  const buttons = props => nodes(chart(props)).filter(node => node.type === 'button')
  assert.deepEqual(buttons({ data }).map(text), ['Agile', 'Flux', 'Actual', 'Actual without car'])
  assert.deepEqual(config.data.datasets.map(({ label }) => label), ['Agile', 'Flux', 'Actual', 'Actual without car'])
  assert.deepEqual(buttons({ data, rolling: true }).map(text), ['Agile'])

  buttons({ data })[1].props.onClick()
  assert.deepEqual(buttons({ data }).map(button => button.props['aria-pressed']), [true, false, true, true])
  assert.deepEqual(config.data.datasets.map(dataset => dataset.hidden), [false, true, false, false])
  buttons({ data })[1].props.onClick()
  assert.deepEqual([...hidden], [])
})
