import assert from 'node:assert/strict'
import fs from 'node:fs'
import { test } from 'node:test'
import { fileURLToPath } from 'node:url'

import { fakeHooks, loadTs, nodes, runTs } from './load-ts.mjs'

const utilityPath = fileURLToPath(new URL('../src/utils/ratesChart.ts', import.meta.url))

function loadRatesChartUtilities() {
  const source = fs.readFileSync(utilityPath, 'utf8')
  return runTs(source)
}

test('rates helpers find the active and best upcoming tariffs', () => {
  const { currentRate, upcomingRateExtremes } = loadRatesChartUtilities()
  const now = Date.parse('2026-09-18T12:00:00Z')
  const end = Date.parse('2026-09-18T18:00:00Z')
  const imports = [
    { x: Date.parse('2026-09-18T11:30:00Z'), y: 24 },
    { x: Date.parse('2026-09-18T12:30:00Z'), y: -2 },
    { x: Date.parse('2026-09-18T15:00:00Z'), y: 12 }
  ]
  const exports = [
    { x: Date.parse('2026-09-18T11:30:00Z'), y: 5 },
    { x: Date.parse('2026-09-18T13:00:00Z'), y: 18 },
    { x: Date.parse('2026-09-18T17:00:00Z'), y: 10 }
  ]

  assert.equal(currentRate(imports, now), 24)
  assert.deepEqual(
    { ...upcomingRateExtremes(imports, exports, now, end) },
    { lowestImport: -2, highestExport: 18 }
  )
})

test('a rate that crosses the edge of the chart is drawn up to that edge', () => {
  const { steppedPointsInWindow } = loadTs(new URL('../src/utils/batteryChart.ts', import.meta.url))
  const window = { start: 10, end: 20 }
  const drawn = points => Array.from(steppedPointsInWindow(points.map(([x, y]) => ({ x, y })), window), ({ x, y }) => [x, y])
  // Predbat sends the first and last slot of each run: a flat rate has none inside the chart but the live one at now
  assert.deepEqual(drawn([[0, 15], [14, 15], [30, 15]]), [[10, 15], [14, 15], [20, 15]])
  assert.deepEqual(drawn([[0, 15], [30, 15]]), [[10, 15], [20, 15]])
  assert.deepEqual(drawn([[8, 7], [12, 7], [13, 28], [18, 28], [19, 7], [25, 7]]), [[10, 7], [12, 7], [13, 28], [18, 28], [19, 7], [20, 7]])
  // Points on the edges are not doubled, and nothing is made up before the first reading or after the last
  assert.deepEqual(drawn([[0, 1], [10, 2], [20, 3], [25, 3]]), [[10, 2], [20, 3]])
  assert.deepEqual(drawn([[12, 5], [15, 6]]), [[12, 5], [15, 6]])
  assert.deepEqual(drawn([[0, 5], [5, 6]]), [])
  // The forecast range is carried with its rate
  assert.deepEqual({ ...steppedPointsInWindow([{ x: 0, y: 20, low: 18, high: 29 }, { x: 15, y: 9, low: 9, high: 9 }], window)[0] }, { x: 10, y: 20, low: 18, high: 29 })
})

test('the forecast range is shaded behind a rate only when its source gave one', () => {
  const at = time => `2026-09-18T${time}:00Z`
  const rates = { [at('12:00')]: 20, [at('12:30')]: 24, [at('13:00')]: 30 }
  const range = { [at('12:00')]: [20, 20], [at('12:30')]: [18, 29], [at('13:00')]: [30, 30] }
  const draw = series => {
    const hooks = fakeHooks()
    let config
    class Chart {
      static register() {}
      constructor(_canvas, options) { config = options }
      destroy() {}
    }
    const { default: RatesChart } = loadTs(new URL('../src/components/RatesChart.tsx', import.meta.url), {
      mocks: {
        react: { ...hooks.react, useRef: () => ({ current: {} }) }, 'chart.js': { Chart }, '/chartZoom': { formatChartTimestamp: String },
        '/useThemeRevision': { useThemeRevision: () => 0 }, '/useStoredState': { useStoredState: () => [24, () => {}] }, '/chartPlanOverlay': { chartPlanOverlay: () => [] }
      },
      document: {}, getComputedStyle: () => ({ getPropertyValue: () => '' })
    })
    hooks.begin()
    const tree = RatesChart({ data: { generated_at: at('12:00'), currency_unit: 'p', series: { import: rates, export: rates, import_range: {}, export_range: {}, gas: {}, actual_hourly: {}, actual_today: {}, ...series } }, plan: { rows: [] } })
    hooks.flush()
    const { filter, callbacks } = config.options.plugins.tooltip
    return {
      datasets: config.data.datasets,
      legend: Array.from(nodes(tree).map(node => node.props?.item?.label).filter(label => label?.includes('forecast range'))),
      tooltip: index => Array.from(config.data.datasets.map(dataset => ({ dataset, raw: dataset.data[index], parsed: dataset.data[index] })).filter(filter).map(item => callbacks.label(item)))
    }
  }

  const none = draw({})
  assert.deepEqual([none.datasets.length, none.legend], [2, []])
  assert.deepEqual(none.tooltip(1), draw({ import_range: { [at('12:30')]: [24, 24] } }).tooltip(1))

  const one = draw({ export_range: range })
  assert.deepEqual(one.legend, ['Export forecast range'])
  const [, line, low, high] = one.datasets
  assert.equal(one.datasets.length, 4)
  // A rate without a range keeps its place, so the shading does not reach across it
  assert.deepEqual([Array.from(low.data, ({ y }) => y), Array.from(high.data, ({ y }) => y), high.fill.target], [[20, 18, 30], [20, 29, 30], '-1'])
  assert.ok(high.stepped === line.stepped && high.borderColor === line.borderColor)
  const [importLabel, exportLabel, ...rest] = one.tooltip(1)
  assert.equal(rest.length, 0)
  assert.match(importLabel, /^Import rate: 24[^-]*$/)
  assert.match(exportLabel, /^Export rate: 24.* \(18.* - 29.*\)$/)
  assert.doesNotMatch(one.tooltip(0)[1], /-/)

  const both = draw({ import_range: range, export_range: range })
  assert.deepEqual([both.datasets.length, both.legend], [6, ['Import forecast range', 'Export forecast range']])
})
