import assert from 'node:assert/strict'
import fs from 'node:fs'
import vm from 'node:vm'
import { createRequire } from 'node:module'
import { test } from 'node:test'
import ts from 'typescript'

const require = createRequire(import.meta.url)
const source = fs.readFileSync(new URL('../src/pages/ComparePage.tsx', import.meta.url), 'utf8')
const component = source.slice(source.indexOf('function ComparisonChart('), source.indexOf('/** Compare configured tariffs'))
const module = { exports: {} }
vm.runInNewContext(ts.transpileModule(`${component}\nmodule.exports = ComparisonChart`, {
  compilerOptions: { jsx: ts.JsxEmit.ReactJSX, module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2023 }
}).outputText, {
  module, exports: module.exports, require,
  useThemeRevision: () => 0, useRef: () => ({ current: null }), useEffect: () => {}
})

test('comparison canvases expose distinct accessible names and an image role', () => {
  const daily = module.exports({ data: {} }).props.children
  const rolling = module.exports({ data: {}, rolling: true }).props.children
  assert.equal(daily.type, 'canvas')
  assert.equal(daily.props.role, 'img')
  assert.equal(daily.props['aria-label'], 'Daily true cost comparison of tariffs and actual costs')
  assert.equal(rolling.props.role, 'img')
  assert.equal(rolling.props['aria-label'], '7-day rolling average tariff cost comparison')
})

test('the Actual line follows the theme and dates are read in UTC, in the tooltip too', () => {
  let config
  const chart = {}
  vm.runInNewContext(ts.transpileModule(`${component}\nmodule.exports = ComparisonChart`, {
    compilerOptions: { jsx: ts.JsxEmit.ReactJSX, module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2023 }
  }).outputText, {
    module: chart, exports: {}, require, colours: ['#2563eb'], document: {},
    getComputedStyle: () => ({ getPropertyValue: name => name === '--color-text' ? '#f8fafc' : '' }),
    Chart: class { constructor(_canvas, options) { config = options } destroy() {} },
    toChartPoints: series => Object.entries(series).map(([day, y]) => ({ x: Date.parse(day), y })),
    formatChartTimestamp: (value, options, timezone) => `${new Intl.DateTimeFormat('en-GB', { ...options, timeZone: timezone ?? 'America/New_York' }).format(value)}`,
    formatMajorCurrency: String, useThemeRevision: () => 0, useRef: () => ({ current: {} }), useEffect: effect => effect()
  })
  chart.exports({ data: { tariffs: [], actual: { '2026-12-16': 1 }, actual_no_car: {} } })
  const [actual] = config.data.datasets
  assert.equal(actual.borderColor, '#f8fafc')
  assert.equal(config.options.scales.x.ticks.callback(actual.data[0].x), '16 Dec')
  assert.match(config.options.plugins.tooltip.callbacks.title([{ parsed: { x: actual.data[0].x } }]), /Wed.*16 Dec/)
})
