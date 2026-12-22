import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import test from 'node:test'
import vm from 'node:vm'
import ts from 'typescript'

const source = readFileSync(new URL('../src/utils/planTime.ts', import.meta.url), 'utf8')
const module = { exports: {} }
vm.runInNewContext(ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.CommonJS } }).outputText, { module, exports: module.exports })
const { formatPlanTime, planDateKey } = module.exports

test('plan labels use the configured zone across a daylight-saving change', () => {
  const options = { hour: '2-digit', minute: '2-digit' }
  assert.equal(formatPlanTime('2026-12-07T23:30:00Z', 'Europe/London', options), '23:30')
  assert.equal(formatPlanTime('2026-12-07T23:30:00Z', 'Europe/Madrid', options), '00:30')
  assert.equal(formatPlanTime('2026-03-29T00:30:00Z', 'Europe/London', options), '00:30')
  assert.equal(formatPlanTime('2026-03-29T01:30:00Z', 'Europe/London', options), '02:30')
  assert.equal(planDateKey('2026-12-07T23:30:00Z', 'Europe/Madrid'), '2026-12-08')
})

test('unsupported plan zones fall back to browser time for labels, dates and ticks', () => {
  const value = '2026-12-07T23:30:00Z'
  const options = { hour: '2-digit', minute: '2-digit' }
  const { planHour, resolvePlanTimeZone } = module.exports
  const zone = 'Invalid/Zone'
  assert.equal(resolvePlanTimeZone(zone), undefined)
  assert.equal(formatPlanTime(value, zone, options), formatPlanTime(value, undefined, options))
  assert.equal(planDateKey(value, zone), planDateKey(value))
  assert.equal(planHour(value, zone), planHour(value))
  assert.equal(formatPlanTime(value, 'Europe/Madrid', options), '00:30')
})

test('chart times use the plan zone, and every chart and the Overview clock are given it', () => {
  const chartSource = readFileSync(new URL('../src/utils/chartZoom.ts', import.meta.url), 'utf8')
  const Chart = { defaults: { events: [], plugins: {} }, register() {} }
  const chartModule = { exports: {} }
  vm.runInNewContext(ts.transpileModule(chartSource, { compilerOptions: { module: ts.ModuleKind.CommonJS } }).outputText, {
    module: chartModule, exports: chartModule.exports, require: name => name === 'chart.js' ? { Chart } : name === './planTime' ? module.exports : {}
  })
  const { formatChartTimestamp } = chartModule.exports
  const options = { hour: '2-digit', minute: '2-digit', hourCycle: 'h23' }
  assert.equal(formatChartTimestamp(Date.parse('2026-12-07T23:30:00Z'), options, 'Europe/Madrid'), '00:30')
  assert.equal(formatChartTimestamp(Date.parse('2026-12-07T23:30:00Z'), options, 'Europe/London'), '23:30')
  // A chart that names its own zone in the options keeps it.
  assert.equal(formatChartTimestamp(Date.parse('2026-12-07T23:30:00Z'), { ...options, timeZone: 'Europe/London' }, 'Europe/Madrid'), '23:30')

  const chartsPage = readFileSync(new URL('../src/pages/ChartsPage.tsx', import.meta.url), 'utf8')
  for (const chart of ['InDay', 'MarginalCosts', 'Carbon', 'LoadMl', 'Predheat']) {
    assert.match(chartsPage, new RegExp(`<${chart}Chart data=\\{data\\} timezone=\\{plan\\.timezone\\} />`))
    const component = readFileSync(new URL(`../src/components/${chart}Chart.tsx`, import.meta.url), 'utf8')
    assert.doesNotMatch(component, /Intl\.DateTimeFormat\(undefined/, `${chart}Chart formats a time without the plan zone`)
  }
  // Daily charts are keyed by YYYY-MM-DD, which parses as UTC midnight: a zone west of UTC would show the day before.
  const day = { day: 'numeric', month: 'short' }
  assert.equal(formatChartTimestamp(Date.parse('2026-12-07'), day, 'America/New_York'), formatChartTimestamp(Date.parse('2026-12-06'), day, 'UTC'))
  for (const chart of ['Savings', 'BatteryDegradation']) {
    const component = readFileSync(new URL(`../src/components/${chart}Chart.tsx`, import.meta.url), 'utf8')
    assert.doesNotMatch(component, /Intl\.DateTimeFormat\(undefined|timezone/, `${chart}Chart dates must not shift with a zone`)
    assert.equal(component.match(/formatChartTimestamp\([^\n]*'UTC'\)/g)?.length, 2)
  }
  const overview = readFileSync(new URL('../src/pages/OverviewPage.tsx', import.meta.url), 'utf8')
  // The clock lives in OverviewClock, which is given the plan zone and uses it for both the time and the date
  assert.match(overview, /<OverviewClock timezone=\{plan\.timezone\} \/>/)
  assert.match(overview, /const timeZone = resolvePlanTimeZone\(timezone\)/)
  assert.equal(overview.match(/new Intl\.DateTimeFormat\(undefined, \{ timeZone, /g)?.length, 2)
})
