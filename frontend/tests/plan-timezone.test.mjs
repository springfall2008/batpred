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
