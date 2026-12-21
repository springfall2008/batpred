import assert from 'node:assert/strict'
import fs from 'node:fs'
import vm from 'node:vm'
import { test } from 'node:test'
import ts from 'typescript'

const source = fs.readFileSync(new URL('../src/utils/plan.ts', import.meta.url), 'utf8')
const compiled = ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.CommonJS } }).outputText
const module = { exports: {} }
vm.runInNewContext(compiled, { module, exports: module.exports })
const { getActionType, getActionLabel } = module.exports

test('plan actions preserve state mappings and view-specific unknown labels', () => {
  const cases = {
    Chrg: ['charge', 'Charge'], HoldChrg: ['hold-charge', 'Hold Charge'], FrzChrg: ['freeze-charge', 'Freeze Charge'],
    Exp: ['export', 'Export'], HoldExp: ['hold-export', 'Hold Export'], FrzExp: ['freeze-export', 'Freeze Export'],
    'Hold for car': ['hold-car', 'Hold for Car'], 'Demand, Hold for car': ['hold-car', 'Hold for Car'],
    'Hold for iBoost': ['hold-iboost', 'Hold for iBoost'], 'Demand, Hold for iBoost': ['hold-iboost', 'Hold for iBoost'],
    'No Charge': ['no-charge', 'No Charge'], Demand: ['demand', 'Demand']
  }
  for (const [state, [action, label]] of Object.entries(cases)) {
    assert.equal(getActionType(state), action)
    assert.equal(getActionLabel(action), label)
  }
  assert.equal(getActionLabel('hold-car-export'), 'Hold for Car → Export')
  assert.equal(getActionType('unrecognised'), 'unknown')
  assert.equal(getActionLabel('unknown'), 'Unknown')
  assert.equal(getActionLabel('unknown', 'Other'), 'Other')
})
