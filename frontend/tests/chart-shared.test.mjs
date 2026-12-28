import assert from 'node:assert/strict'
import fs from 'node:fs'
import { test } from 'node:test'

import { loadTs, runTs } from './load-ts.mjs'

function load(path, require = () => ({}), extra = {}) {
  const source = fs.readFileSync(new URL(path, import.meta.url), 'utf8')
  return runTs(source, { require, ...extra })
}

test('chart now marker clips the shaded history and hides a marker that is out of view', () => {
  const { chartNowMarker } = load('../src/utils/chartNowMarker.ts')
  const calls = []
  const ctx = { save() {}, restore() {}, fillRect: (...args) => calls.push(['rect', ...args]), setLineDash() {}, beginPath() {}, moveTo: (...args) => calls.push(['move', ...args]), lineTo() {}, stroke() {}, measureText: () => ({ width: 20 }), fillText: (...args) => calls.push(['text', ...args]) }
  const chart = { ctx, chartArea: { left: 10, right: 100, top: 5, bottom: 45 }, scales: { x: { getPixelForValue: value => value } } }
  const plugin = chartNowMarker('test', 150, 'orange')
  plugin.beforeDatasetsDraw(chart)
  plugin.afterDatasetsDraw(chart)
  assert.deepEqual(calls, [['rect', 10, 5, 90, 40]])
  chartNowMarker('test', 50, 'orange').afterDatasetsDraw(chart)
  // The label goes under the chart, centred on the line but kept within the chart's sides, and the times move down for it
  assert.deepEqual(calls.slice(-2), [['move', 50, 5], ['text', 'Now', 50, 58]])
  chartNowMarker('test', 12, 'orange').afterDatasetsDraw(chart)
  assert.deepEqual(calls.at(-1), ['text', 'Now', 20, 58])
  chartNowMarker('test', 99, 'orange').afterDatasetsDraw(chart)
  assert.deepEqual(calls.at(-1), ['text', 'Now', 90, 58])
  const options = { scales: { x: { ticks: {} } } }
  plugin.beforeInit({ options })
  assert.equal(options.scales.x.ticks.padding, 10)
})

test('the plan overlay shades charge and export slots inside the window and marks zero and the prediction end', () => {
  const calls = []
  const ctx = new Proxy({}, { get: (target, name) => target[name] ?? ((...args) => { if (name === 'measureText') return { width: 20 }; if (name === 'fillRect') calls.push([ctx.fillStyle, ...args]); if (name === 'moveTo' || name === 'fillText') calls.push([name, ...args]) }) })
  const chart = { ctx, chartArea: { left: 0, right: 240, top: 0, bottom: 50 }, scales: { x: { getPixelForValue: value => value / 60_000 }, y: { getPixelForValue: () => 25 } } }
  const row = (minute, state) => ({ time: new Date(minute * 60_000).toISOString(), state })
  const plan = { rows: [row(0, 'Chrg'), row(30, 'Demand'), row(60, 'Exp'), row(90, 'HoldChrg'), row(120, 'Exp')] }
  const { chartPlanOverlay } = loadTs(new URL('../src/utils/chartPlanOverlay.ts', import.meta.url))
  const draw = options => {
    calls.length = 0
    const plugins = chartPlanOverlay(plan, { start: 10 * 60_000, end: 100 * 60_000, now: 20 * 60_000, nowColour: 'orange', ...options })
    plugins.forEach(plugin => plugin.beforeDatasetsDraw(chart))
    plugins.forEach(plugin => plugin.afterDatasetsDraw(chart))
    return calls.slice()
  }
  const charge = 'rgba(37, 99, 235, 0.08)', exporting = 'rgba(124, 58, 237, 0.08)'
  const shading = [['rgba(15, 23, 42, 0.07)', 0, 0, 20, 50], [charge, 10, 0, 20, 50], [exporting, 60, 0, 30, 50], [charge, 90, 0, 10, 50]]
  const now = [['moveTo', 20, 0], ['fillText', 'Now', 20, 63]]
  assert.deepEqual(draw(), [...shading, ...now])
  assert.deepEqual(draw({ zeroColour: 'grey', predictionEnd: 95 * 60_000 }), [...shading, ...now, ['moveTo', 0, 25], ['moveTo', 95, 0], ['fillText', 'Prediction ends', 95, 63]])
  assert.deepEqual(draw({ predictionEnd: 200 * 60_000 }), [...shading, ...now])
  // Zoomed in to minutes 65 to 95: nothing is drawn over the axis either side
  chart.chartArea = { left: 65, right: 95, top: 0, bottom: 50 }
  assert.deepEqual(draw({ now: 70 * 60_000 }), [['rgba(15, 23, 42, 0.07)', 65, 0, 5, 50], [exporting, 65, 0, 25, 50], [charge, 90, 0, 5, 50], ['moveTo', 70, 0], ['fillText', 'Now', 75, 63]])
})

test('chart theme hook observes theme changes and disconnects on cleanup', () => {
  let callback, observed, disconnected = false, next
  class Observer {
    constructor(fn) { callback = fn }
    observe(element, options) { observed = { element, attributes: Array.from(options.attributeFilter), enabled: options.attributes } }
    disconnect() { disconnected = true }
  }
  const root = {}
  let cleanup
  const react = { useState: () => [0, fn => { next = fn(0) }], useEffect: fn => { cleanup = fn() } }
  const { useThemeRevision } = load('../src/hooks/useThemeRevision.ts', () => react, { MutationObserver: Observer, document: { documentElement: root } })
  assert.equal(useThemeRevision(), 0)
  assert.deepEqual(observed, { element: root, attributes: ['data-theme'], enabled: true })
  callback()
  assert.equal(next, 1)
  cleanup()
  assert.equal(disconnected, true)
})
