import assert from 'node:assert/strict'
import { test } from 'node:test'

import { fakeHooks, loadTs } from './load-ts.mjs'

const now = '2026-12-27T23:00:00Z'
const keys = {
  Rates: ['import', 'export', 'import_range', 'export_range', 'gas', 'actual_hourly', 'actual_today'],
  Battery: ['actual', 'optimized', 'base', 'base10', 'optimized10', 'predicted_h1', 'predicted_h8', 'charge_limit_base', 'charge_limit_optimized', 'export_limit_optimized', 'record'],
  Power: ['battery', 'solar', 'solar_after_clipping', 'grid', 'load', 'iboost_energy'],
  Cost: ['actual', 'actual_import', 'actual_export', 'base', 'optimized', 'base10', 'optimized10'],
  Carbon: ['actual', 'base', 'optimized', 'intensity'],
  Predheat: []
}

/** Render a chart of the next 24 hours, for a home in New York, and return what it gives Chart.js. */
function draw(name, series = {}) {
  const hooks = fakeHooks()
  let config
  class Chart {
    static register() {}
    constructor(_canvas, options) { config = options }
    destroy() {}
  }
  const { default: Component } = loadTs(new URL(`../src/components/${name}Chart.tsx`, import.meta.url), {
    mocks: {
      react: { ...hooks.react, useRef: () => ({ current: {} }) }, 'chart.js': { Chart }, '/chartZoom': { formatChartTimestamp: String },
      '/useThemeRevision': { useThemeRevision: () => 0 }, '/useStoredState': { useStoredState: () => [24, () => {}] },
      '/chartPlanOverlay': { chartPlanOverlay: () => [] }, '/chartNowMarker': { chartNowMarker: () => ({}) }
    },
    document: {}, getComputedStyle: () => ({ getPropertyValue: () => '' }), Intl
  })
  const timezone = 'America/New_York'
  hooks.begin()
  Component({ data: { chart: name.toLowerCase(), generated_at: now, currency_unit: 'p', currency_symbol: '£', series: { ...Object.fromEntries(keys[name].map(key => [key, {}])), ...series } }, plan: { rows: [], timezone }, timezone })
  hooks.flush()
  const line = label => Array.from(config.data.datasets.find(dataset => dataset.label === label).data, ({ x, y }) => [new Date(x).toISOString().slice(5, 16), y])
  return { line, start: new Date(config.options.scales.x.min).toISOString().slice(5, 16) }
}

test('charts of today start at midnight in Predbat’s time zone', () => {
  for (const name of ['Rates', 'Battery', 'Predheat']) assert.equal(draw(name).start, '12-27T05:00', name)
})

test('a flat rate is drawn from one edge of the chart to the other', () => {
  // What Predbat sends: the first and last slot of the run, and the live rate
  const flat = { '2026-12-26T05:00:00Z': 15, [now]: 15, '2026-12-31T04:30:00Z': 15 }
  const { line } = draw('Rates', { import: flat, export: flat })
  for (const label of ['Import rate', 'Export rate']) assert.deepEqual(line(label), [['12-27T05:00', 15], ['12-27T23:00', 15], ['12-28T23:00', 15]])
})

test('a forecast that stays level past the end of the chart is drawn up to the end', () => {
  const level = { [now]: 2, '2026-12-28T02:00:00Z': 1, '2026-12-29T23:00:00Z': 1 }
  for (const [name, key, label, scale = 1] of [
    ['Battery', 'optimized', 'Optimised forecast'], ['Battery', 'charge_limit_optimized', 'Charge limit'], ['Battery', 'export_limit_optimized', 'Export limit'],
    ['Power', 'battery', 'Battery power'], ['Power', 'solar', 'Solar generation'], ['Power', 'grid', 'Grid power', -1], ['Power', 'load', 'Home demand'],
    ['Cost', 'optimized', 'Optimised forecast'], ['Carbon', 'optimized', 'Optimised forecast', 1000], ['Carbon', 'base', 'Base forecast', 1000]
  ]) {
    assert.deepEqual(draw(name, { [key]: level }).line(label), [['12-27T23:00', 2 / scale], ['12-28T02:00', 1 / scale], ['12-28T23:00', 1 / scale]], `${name} ${key}`)
  }
})
