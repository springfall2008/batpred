import assert from 'node:assert/strict'
import { test } from 'node:test'

import { fakeHooks, loadTs } from './load-ts.mjs'

const hour = 60 * 60 * 1000
const now = Date.parse('2026-12-24T18:00:00Z')

/** A rate series with a point every two hours over the given range. */
const series = (from, to) => Object.fromEntries(
  Array.from({ length: (to - from) / 2 + 1 }, (_, index) => [new Date(now + (from + index * 2) * hour).toISOString(), 10 + index])
)

/** Draw the chart and return the configuration it gives Chart.js. */
function drawChart(forecastHours) {
  const hooks = fakeHooks()
  let config
  class Chart {
    static register() {}
    constructor(_canvas, options) { config = options }
    destroy() {}
  }
  const { default: MarginalCostsChart } = loadTs(new URL('../src/components/MarginalCostsChart.tsx', import.meta.url), {
    mocks: {
      react: { ...hooks.react, useRef: () => ({ current: {} }) },
      'chart.js': { Chart },
      '/Popup': { default: () => null },
      '/useThemeRevision': { useThemeRevision: () => 0 },
      '/useStoredState': { useStoredState: () => [24, () => {}] },
      '/chartZoom': { formatChartTimestamp: String },
      '/chartNowMarker': { chartNowMarker: () => ({}) }
    },
    document: {},
    getComputedStyle: () => ({ getPropertyValue: () => '' }),
    Intl
  })
  hooks.begin()
  MarginalCostsChart({
    data: {
      chart: 'marginal', ready: true, generated_at: new Date(now).toISOString(), currency_unit: 'p',
      levels: [{ id: 'low', label: 'Low', kwh: 1, current_cost: 10, cheap: true, moderate: false, series: series(-24, forecastHours) }],
      grid_import: series(-24, forecastHours), grid_export: series(-24, forecastHours)
    }
  })
  hooks.flush()
  return config
}

test('a forecast longer than 12 hours is drawn to its last window', () => {
  const config = drawChart(22)
  assert.equal(config.options.scales.x.max, now + 22 * hour)
  for (const dataset of config.data.datasets) assert.equal(dataset.data.at(-1).x, now + 22 * hour, dataset.label)
})

test('the default 12-hour forecast and shorter ones keep a 12-hour axis', () => {
  assert.equal(drawChart(12).options.scales.x.max, now + 12 * hour)
  assert.equal(drawChart(0).options.scales.x.max, now + 12 * hour)
})

test('a longer forecast leaves the history shown unchanged', () => {
  assert.equal(drawChart(22).options.scales.x.min, now - 12 * hour)
  assert.equal(drawChart(12).options.scales.x.min, now - 12 * hour)
})
