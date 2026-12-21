import assert from 'node:assert/strict'
import fs from 'node:fs'
import vm from 'node:vm'
import { test } from 'node:test'
import ts from 'typescript'

function load(path, require = () => ({}), extra = {}) {
  const source = fs.readFileSync(new URL(path, import.meta.url), 'utf8')
  const code = ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.CommonJS } }).outputText
  const module = { exports: {} }
  vm.runInNewContext(code, { module, exports: module.exports, require, ...extra })
  return module.exports
}

test('chart now marker clips the shaded history while retaining the true marker position', () => {
  const { chartNowMarker } = load('../src/utils/chartNowMarker.ts')
  const calls = []
  const ctx = { save() {}, restore() {}, fillRect: (...args) => calls.push(['rect', ...args]), setLineDash() {}, beginPath() {}, moveTo: (...args) => calls.push(['move', ...args]), lineTo() {}, stroke() {}, fillText() {} }
  const chart = { ctx, chartArea: { left: 10, right: 100, top: 5, bottom: 45 }, scales: { x: { getPixelForValue: value => value } } }
  const plugin = chartNowMarker('test', 150, 'orange')
  plugin.beforeDatasetsDraw(chart)
  plugin.afterDatasetsDraw(chart)
  assert.deepEqual(calls, [['rect', 10, 5, 90, 40], ['move', 150, 5]])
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
