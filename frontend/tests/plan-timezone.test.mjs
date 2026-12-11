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
