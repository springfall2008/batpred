import assert from 'node:assert/strict'
import { test } from 'node:test'

import { fakeHooks, loadTs, nodes, text } from './load-ts.mjs'

const component = new URL('../src/components/BatteryChart.tsx', import.meta.url)

/** Mount the chart with real hooks and data helpers, capturing what it gives Chart.js. */
function mount(inverters) {
  const hooks = fakeHooks()
  let config
  class Chart {
    static register() {}
    constructor(canvas, configuration) { config = configuration }
    destroy() {}
  }
  const { default: BatteryChart } = loadTs(component, {
    document: { documentElement: {} },
    getComputedStyle: () => ({ getPropertyValue: () => '' }),
    mocks: {
      react: hooks.react, 'chart.js': { Chart }, '/chartPlanOverlay': { chartPlanOverlay: () => [] }, '/chartZoom': {},
      '/useStoredState': { useStoredState: () => [24, () => {}] }, '/useThemeRevision': { useThemeRevision: () => 0 }, '/Popup': { default: () => null }
    }
  })
  const series = Object.fromEntries(['actual', 'optimized', 'base', 'base10', 'optimized10', 'predicted_h1', 'predicted_h8', 'charge_limit_base', 'charge_limit_optimized', 'export_limit_optimized', 'record'].map(key => [key, {}]))
  const data = { generated_at: '2026-12-25T12:00:00Z', soc_max: 10, inverters, series }
  const plan = { rows: [], timezone: 'UTC' }
  return () => {
    hooks.begin()
    const tree = BatteryChart({ data, plan })
    // The canvas is not mounted, so give the ref something for the chart to be made on
    const canvas = nodes(tree).find(node => node.type === 'canvas')
    canvas.props.ref.current = {}
    hooks.flush()
    return { tree, config }
  }
}

const soc = [
  { id: 0, data: { '2026-12-25T11:00:00Z': 80, '2026-12-25T12:00:00Z': 82 } },
  { id: 1, data: { '2026-12-25T11:00:00Z': 20, '2026-12-25T12:00:00Z': 21 } }
]
const checkbox = (tree, label) => nodes(nodes(tree).find(node => node.type === 'label' && text(node) === label)).find(node => node.type === 'input')

test('inverter lines are off until ticked, then drawn in % on their own axis', () => {
  const render = mount(soc)
  let { tree, config } = render()
  assert.match(text(tree), /Show each inverter/)
  assert.equal(checkbox(tree, 'Inverter 1 SOC').props.checked, false)
  assert.ok(config.data.datasets.every(dataset => dataset.yAxisID !== 'yPercent'))
  assert.equal(config.options.scales.yPercent.display, false)

  checkbox(tree, 'Inverter 1 SOC').props.onChange();
  ({ tree, config } = render())
  assert.equal(checkbox(tree, 'Inverter 1 SOC').props.checked, true)
  const drawn = config.data.datasets.filter(dataset => dataset.yAxisID === 'yPercent')
  assert.deepEqual(Array.from(drawn, dataset => dataset.label), ['Inverter 1 SOC'])
  assert.deepEqual(Array.from(drawn[0].data, point => point.y), [20, 21])
  const { display, min, max } = config.options.scales.yPercent
  assert.deepEqual([display, min, max], [true, 0, 100])

  const { label } = config.options.plugins.tooltip.callbacks
  assert.equal(label({ parsed: { y: 21 }, dataset: drawn[0] }), 'Inverter 1 SOC: 21%')
  assert.equal(label({ parsed: { y: 5 }, dataset: { label: 'Actual' } }), 'Actual: 5.00 kWh · 50%')

  checkbox(tree, 'Inverter 1 SOC').props.onChange();
  ({ config } = render())
  assert.ok(config.data.datasets.every(dataset => dataset.yAxisID !== 'yPercent'))
})

test('nothing is offered with one inverter, or from an older Predbat', () => {
  for (const inverters of [[], undefined]) assert.doesNotMatch(text(mount(inverters)().tree), /Show each inverter/)
})
