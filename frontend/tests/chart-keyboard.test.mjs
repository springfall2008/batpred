import assert from 'node:assert/strict'
import fs from 'node:fs'
import { test } from 'node:test'

import { runTs } from './load-ts.mjs'

/** A stand-in for the few element features the zoom buttons use. */
function createElement() {
  const element = { children: [], attributes: {}, setAttribute(name, value) { this.attributes[name] = value }, append(child) { this.children.push(child) }, addEventListener(_, fn) { this.click = fn } }
  return element
}

test('vertical swipes on a chart are left to the page', () => {
  assert.match(fs.readFileSync(new URL('../src/utils/chartZoom.css', import.meta.url), 'utf8'), /canvas\.is-zoomable \{ touch-action: pan-y !important; \}/)
})

test('chart keyboard controls zoom, pan and reset and are removed on destroy', () => {
  const source = fs.readFileSync(new URL('../src/utils/chartZoom.ts', import.meta.url), 'utf8')
  let plugin, handler, tableShown = false
  const Chart = { defaults: { events: [], plugins: {} }, register(...plugins) { plugin = plugins[1] } }
  runTs(source, {
    require: name => name === 'chart.js' ? { Chart } : name === './chartTable' ? { toggleChartTable: () => { tableShown = !tableShown; return tableShown } } : {}, document: { createElement }
  })
  assert.equal(Chart.defaults.plugins.zoom.zoom.wheel.modifierKey, 'ctrl', 'a plain wheel is left to scroll the page')
  const calls = []
  const container = createElement()
  container.querySelector = () => container.children[0]
  const canvas = { parentElement: container, classList: { add: name => assert.equal(name, 'is-zoomable') }, addEventListener: (_, fn) => { handler = fn }, removeEventListener: (_, fn) => calls.push(fn === handler ? 'removed' : 'wrong handler') }
  const chart = { canvas, options: { plugins: {} }, zoom: value => calls.push(value), pan: value => calls.push(value.x), resetZoom: () => calls.push('reset'), isZoomedOrPanned: () => false }
  plugin.afterInit(chart)
  assert.equal(canvas.tabIndex, 0)
  plugin.afterInit(chart)
  assert.equal(container.children.length, 1, 'a rebuilt chart keeps the same buttons')
  Chart.getChart = target => target === canvas ? chart : undefined
  const buttons = container.children[0].children
  assert.deepEqual(buttons.map(button => button.attributes['aria-label']), ['Zoom out', 'Zoom in', 'Reset zoom', undefined])
  buttons.slice(0, 3).forEach(button => button.click())
  buttons[3].click()
  assert.equal(buttons[3].textContent, 'Show as chart', 'the button offers the way back')
  buttons[3].click()
  assert.equal(buttons[3].textContent, 'Show as table')
  assert.deepEqual(calls.splice(0), [1 / 1.5, 1.5, 'reset'])
  for (const key of ['+', '-', 'ArrowLeft', 'ArrowRight', 'Home']) handler({ key, preventDefault: () => calls.push('prevented') })
  plugin.beforeDestroy(chart)
  assert.deepEqual(calls, [1.2, 'prevented', 1 / 1.2, 'prevented', 50, 'prevented', -50, 'prevented', 'reset', 'prevented', 'removed'])
  const staticCanvas = { addEventListener() { throw new Error('Static chart should not receive keyboard controls') } }
  plugin.afterInit({ canvas: staticCanvas, options: { plugins: { zoom: { pan: { enabled: false } } } } })
  assert.equal(staticCanvas.title, undefined)
})
