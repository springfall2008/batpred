import assert from 'node:assert/strict'
import fs from 'node:fs'
import vm from 'node:vm'
import { test } from 'node:test'

import ts from 'typescript'

const source = fs.readFileSync(new URL('../src/utils/planData.ts', import.meta.url), 'utf8')
const compiled = ts.transpileModule(source, {
  compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2023 }
}).outputText
const module = { exports: {} }
vm.runInNewContext(compiled, { module, exports: module.exports, URLSearchParams })

const { planDataQuery, resolvePlanData } = module.exports

test('an unchanged response keeps the last complete plan', () => {
  const cached = { unchanged: false, plan: { num_cars: 1 }, overrides_hash: 'old' }
  assert.equal(resolvePlanData({ unchanged: true, overrides_hash: 'same' }, cached), cached)
})

test('an unchanged response is rejected when no complete plan has loaded', () => {
  assert.equal(resolvePlanData({ unchanged: true, overrides_hash: 'empty' }, null), null)
})

test('a full response replaces the cached plan', () => {
  const response = { unchanged: false, plan: { num_cars: 2 }, overrides_hash: 'new' }
  assert.equal(resolvePlanData(response, null), response)
})

test('the first poll asks for the full plan', () => {
  assert.equal(planDataQuery(null), '')
})

test('later polls send the newest snapshot timestamp and the overrides hash', () => {
  const cached = {
    unchanged: false,
    plan: { timestamp: '2026-12-11T20:30:00+0000' },
    yesterday: { timestamp: '2026-12-11T20:35:00+0000' },
    baseline: null,
    overrides_hash: 'abc'
  }
  const params = new URLSearchParams(planDataQuery(cached).slice(1))
  assert.equal(params.get('newest_timestamp'), '2026-12-11T20:35:00+0000')
  assert.equal(params.get('overrides_hash'), 'abc')
})

test('the newest snapshot is found by time, not by text, when the clocks go back', () => {
  const cached = { unchanged: false, plan: { timestamp: '2026-10-25T01:05:00+0000' }, yesterday: { timestamp: '2026-10-25T01:55:00+0100' }, baseline: null, overrides_hash: 'abc' }
  assert.equal(new URLSearchParams(planDataQuery(cached).slice(1)).get('newest_timestamp'), '2026-10-25T01:05:00+0000')
})

test('a plan without timestamps still asks for the full plan', () => {
  assert.equal(planDataQuery({ unchanged: false, plan: {}, yesterday: null, baseline: null, overrides_hash: 'abc' }), '')
})

test('the dashboard plan poll sends the conditional-fetch query', () => {
  // Without this the poll silently goes back to downloading the full plan every 30 s.
  const app = fs.readFileSync(new URL('../src/App.tsx', import.meta.url), 'utf8')
  assert.match(app, /fetchJson<PlanDataResponse>\('plan', '\.\.\/api\/plan_data' \+ planDataQuery\(planDataRef\.current\)\)/)
})
