import assert from 'node:assert/strict'
import { test } from 'node:test'
import { LineElement } from 'chart.js'

import { fakeHooks, loadTs, text } from './load-ts.mjs'

const now = '2026-12-19T12:00:00Z'
const at = time => `2026-12-19T${time}:00Z`

/** Render the chart, and return its text and the configuration it gives Chart.js without mounting a canvas. */
function draw(props) {
  const hooks = fakeHooks()
  let config
  class Chart {
    static register() {}
    constructor(_canvas, options) { config = options }
    destroy() {}
  }
  const { default: PowerChart } = loadTs(new URL('../src/components/PowerChart.tsx', import.meta.url), {
    mocks: {
      react: { ...hooks.react, useRef: () => ({ current: {} }) },
      'chart.js': { Chart },
      '/useThemeRevision': { useThemeRevision: () => 0 },
      '/useStoredState': { useStoredState: () => [24, () => {}] },
      '/chartZoom': { formatChartTimestamp: String },
      '/chartPlanOverlay': { chartPlanOverlay: () => [] }
    },
    document: {},
    getComputedStyle: () => ({ getPropertyValue: () => '' })
  })
  hooks.begin()
  const series = { battery: {}, solar: {}, solar_after_clipping: {}, grid: {}, load: {}, iboost_energy: {}, ...props.series }
  const legendAndText = tree => [tree?.props?.children].flat(Infinity).map(child => child && typeof child === 'object' ? typeof child.type === 'function' ? text(child.type(child.props)) : legendAndText(child) : child || child === 0 ? String(child) : '').join(' ')
  const tree = PowerChart({ data: { chart: 'power', ready: true, generated_at: now, ...props, series }, plan: { rows: [] } })
  hooks.flush()
  const { datasets } = config.data
  return {
    text: legendAndText(tree), datasets, x: config.options.scales.x,
    line: label => datasets.find(dataset => dataset.label === label),
    tooltip: (label, y) => config.options.plugins.tooltip.callbacks.label({ dataset: { label }, datasetIndex: datasets.findIndex(dataset => dataset.label === label), parsed: { y } })
  }
}

test('power curves do not turn backwards or overshoot a long plateau after a steep rise', () => {
  const { datasets } = draw({ actual: { load: { [at('01:00')]: 1 } } })
  assert.ok(datasets.length)
  for (const dataset of datasets) {
    // Pixel coordinates: a 5-minute rise followed by three hours at constant power.
    const line = new LineElement({
      options: { ...LineElement.defaults, ...dataset },
      points: [{ x: 5, y: 300 }, { x: 10, y: 20 }, { x: 190, y: 20 }]
    })
    line.updateControlPoints({ left: 0, right: 200, top: 0, bottom: 400 }, 'x')
    const { x } = line.interpolate({ y: 160 }, 'y')
    assert.ok(x >= 5 && x <= 10, `${dataset.label} rise left its time interval at x=${x}`)
    assert.equal(line.interpolate({ x: 100 }, 'x').y, 20, `${dataset.label} plateau should stay flat`)
  }
})

test('actual power runs from midnight up to now, then the forecast in the same colour', () => {
  const chart = draw({
    actual: { battery: { [at('00:00')]: 0.5, [at('12:00')]: 1 }, solar: {}, grid: { [at('00:00')]: -0.3, [at('12:00')]: 2 }, load: { [at('00:00')]: 0.4 } },
    series: { grid: { [at('12:05')]: -0.5 }, solar: { [at('12:05')]: 3 } }
  })
  assert.deepEqual([chart.x.min, chart.x.max], [Date.parse(at('00:00')), Date.parse(now) + 24 * 3600_000])
  assert.match(chart.text, /Actual power since midnight/)
  assert.equal(chart.line('Grid power').borderColor, chart.line('Grid power forecast').borderColor)
  // Drawn with import upwards, for the actual line and the forecast alike
  assert.deepEqual(Array.from(chart.line('Grid power').data, point => point.y), [0.3, -2])
  assert.deepEqual(Array.from(chart.line('Grid power forecast').data, point => point.y), [0.5])
  assert.equal(chart.tooltip('Grid power', 0.3), 'Grid power: 0.30 kW · importing')
  assert.equal(chart.tooltip('Grid power forecast', -2), 'Grid power forecast: 2.00 kW · exporting')
  // No recorded history for solar: only its forecast
  assert.equal(chart.line('Solar generation'), undefined)
  assert.ok(chart.line('Solar generation forecast'))
})

test('without any recorded history the chart is the forecast from just before now', () => {
  for (const actual of [undefined, {}, { battery: {}, solar: {}, grid: {}, load: {} }]) {
    const chart = draw({ actual, series: { load: { [at('12:05')]: 1 } } })
    assert.equal(chart.x.min, Date.parse(now) - 30 * 60_000)
    assert.match(chart.text, /optimised forecast for generation/)
    assert.deepEqual(Array.from(chart.datasets, dataset => dataset.label), ['Solar generation', 'Home demand', 'Battery power', 'Grid power'])
  }
})

test('solar after clipping is drawn only when the plan expects to lose some', () => {
  const solar = { [at('12:05')]: 5, [at('12:10')]: 5 }
  const same = draw({ series: { solar, solar_after_clipping: { ...solar } } })
  assert.equal(same.line('Solar after clipping'), undefined)
  assert.doesNotMatch(same.text, /after clipping/)
  const clipped = draw({ series: { solar, solar_after_clipping: { ...solar, [at('12:10')]: 3.68 } } })
  assert.deepEqual(Array.from(clipped.line('Solar after clipping').data, point => point.y), [5, 3.68])
  assert.match(clipped.text, /Solar after clipping/)
  assert.equal(clipped.tooltip('Solar after clipping', 3.68), 'Solar after clipping: 3.68 kW · left after clipping')
  // After the forecast, so the forecast is drawn over it and it shows only where the two part
  assert.ok(clipped.datasets.indexOf(clipped.line('Solar after clipping')) > clipped.datasets.indexOf(clipped.line('Solar generation')))
})
