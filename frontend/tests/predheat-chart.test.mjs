import assert from 'node:assert/strict'
import { test } from 'node:test'
import React from 'react'
import { renderToStaticMarkup } from 'react-dom/server'

import { fakeHooks, loadTs, nodes, text } from './load-ts.mjs'

const at = time => `2026-12-25T${time}:00Z`
const time = value => Date.parse(at(value))

test('PredHeat tabs are shown only when enabled, including with an old saved selection', () => {
  const { default: ChartsPage } = loadTs(new URL('../src/pages/ChartsPage.tsx', import.meta.url), {
    mocks: Object.fromEntries([
      ...['Battery', 'BatteryDegradation', 'Carbon', 'Cost', 'Curves', 'InDay', 'MarginalCosts', 'LoadMl', 'Power', 'Predheat', 'PvCalibration', 'Rates', 'Savings', 'Solar'].map(name => [`/${name}Chart`, { default: () => null }]),
      ['/useStoredState', { useStoredState: () => ['predheat', () => {}] }]
    ])
  })
  const render = enabled => renderToStaticMarkup(React.createElement(ChartsPage, { plan: {}, loadMlEnabled: false, predheatEnabled: enabled }))
  assert.doesNotMatch(render(false), />PredHeat/)
  assert.match(render(false), /Loading Battery chart/)
  for (const label of ['PredHeat', 'PredHeat cost', 'PredHeat calibration']) assert.match(render(true), new RegExp(`>${label}</button>`))
  assert.match(render(true), /Loading PredHeat chart/)
})

/** Draw a chart, and return its rendered tree and the configuration it gives Chart.js. */
function draw(data, quantity = 'temperature') {
  const hooks = fakeHooks()
  let config
  class Chart {
    static register() {}
    constructor(_canvas, options) { config = options }
    destroy() {}
  }
  const { default: PredheatChart } = loadTs(new URL('../src/components/PredheatChart.tsx', import.meta.url), {
    mocks: {
      react: { ...hooks.react, useRef: () => ({ current: {} }) },
      'chart.js': { Chart },
      '/useThemeRevision': { useThemeRevision: () => 0 },
      '/useStoredState': { useStoredState: key => [key.endsWith('range') ? 12 : quantity, () => {}] },
      '/chartZoom': { formatChartTimestamp: String },
      '/chartNowMarker': { chartNowMarker: () => ({}) }
    },
    document: {},
    getComputedStyle: () => ({ getPropertyValue: () => '' }),
    Intl
  })
  hooks.begin()
  const tree = PredheatChart({ data: { ready: true, enabled: true, generated_at: at('12:00'), unit: '°F', ...data } })
  hooks.flush()
  const { callbacks } = config.options.plugins.tooltip
  return {
    text: text(tree), nodes: nodes(tree), scales: config.options.scales,
    line: label => config.data.datasets.find(dataset => dataset.label === label),
    tooltip: (label, y) => callbacks.label({ parsed: { y }, dataset: config.data.datasets.find(dataset => dataset.label === label) })
  }
}

test('temperatures use PredHeat’s unit, and energy its own kWh axis', () => {
  const chart = draw({ chart: 'predheat', series: { internal_actual: { [at('11:00')]: 68.5 }, energy_actual: { [at('11:00')]: 4 }, energy_forecast: { [at('13:00')]: 6 } } })
  for (const label of ['Indoor temperature', 'Indoor forecast', 'Outdoor temperature', 'Outdoor forecast', 'Target temperature', 'Target forecast', 'Heating target', 'Volume temperature', 'Volume forecast', 'Heating energy', 'Energy forecast', '12h', '24h', '48h']) {
    assert.ok(chart.text.includes(label), label)
  }
  assert.match(chart.text, /Dashed lines show predictions/)
  assert.ok(chart.nodes.some(node => node.type === 'canvas' && node.props.role === 'img' && node.props['aria-label']))
  assert.equal(chart.scales.y.ticks.callback(70), '70 °F')
  assert.equal(chart.tooltip('Indoor temperature', 68.52), 'Indoor temperature: 68.5 °F')
  assert.equal(chart.line('Heating energy').yAxisID, 'energy')
  assert.equal(chart.tooltip('Heating energy', 4), 'Heating energy: 4.00 kWh')
  assert.deepEqual([chart.scales.energy.display, chart.scales.energy.position], [true, 'right'])
  assert.equal(draw({ chart: 'predheat', series: {} }).scales.energy.display, false)
})

test('the heating target has a gap, not zero degrees, while the heating is off', () => {
  const { data } = draw({ chart: 'predheat', series: { heat_to: { [at('13:00')]: 70, [at('13:30')]: null, [at('14:00')]: 70 } } }).line('Heating target')
  assert.deepEqual(Array.from(data, point => point.y), [70, NaN, 70])
})

test('the cost chart covers today and the forecast in the minor currency unit', () => {
  const chart = draw({ chart: 'predheat_cost', unit: 'p', series: { cost_actual: { [at('00:00')]: 0, [at('11:30')]: 45 }, cost_forecast: { [at('12:30')]: 50 } } })
  assert.match(chart.text, /Cost so far today.*Predicted cost/)
  assert.deepEqual([chart.scales.x.min, chart.scales.x.max], [time('00:00'), time('12:00') + 12 * 3600_000])
  assert.equal(chart.scales.y.ticks.callback(50), '50p')
  assert.equal(chart.tooltip('Predicted cost', 50), 'Predicted cost: 50.00p')
  assert.equal(chart.scales.energy.display, false)
})

test('calibration compares each prediction with what happened, for temperature or energy', () => {
  const series = {
    internal_actual: { [at('01:00')]: 19 }, internal_h1: { [at('02:00')]: 20 }, internal_h8: { [at('19:00')]: 21 },
    energy_actual: { [at('01:00')]: 1 }, energy_h1: { [at('02:00')]: 2 }
  }
  const temperature = draw({ chart: 'predheat_calibration', unit: '°C', series })
  assert.doesNotMatch(temperature.text, /48h/)
  assert.deepEqual([temperature.scales.x.min, temperature.scales.x.max], [time('01:00'), time('19:00')])
  assert.equal(temperature.line('Predicted 1h ahead').data[0].y, 20)
  assert.ok(temperature.line('Predicted 2h ahead'))
  assert.equal(temperature.line('Heating energy'), undefined)

  const energy = draw({ chart: 'predheat_calibration', unit: '°C', series }, 'energy')
  assert.equal(energy.line('Predicted 1h ahead').data[0].y, 2)
  assert.equal(energy.line('Predicted 2h ahead'), undefined)
  assert.deepEqual([energy.scales.y.display, energy.scales.energy.display, energy.scales.energy.position], [false, true, 'left'])
})
