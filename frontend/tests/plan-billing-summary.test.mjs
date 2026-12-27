import assert from 'node:assert/strict'
import fs from 'node:fs'
import vm from 'node:vm'
import { createRequire } from 'node:module'
import { test } from 'node:test'

import React from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import ts from 'typescript'

const require = createRequire(import.meta.url)

function load(relative) {
  const source = fs.readFileSync(new URL(relative, import.meta.url), 'utf8')
  const compiled = ts.transpileModule(source, { compilerOptions: { jsx: ts.JsxEmit.ReactJSX, module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2023 } }).outputText
  const module = { exports: {} }
  vm.runInNewContext(compiled, { module, exports: module.exports, require(name) {
    if (name.endsWith('.css')) return {}
    if (name === '../utils/currency') return load('../src/utils/currency.ts')
    if (name === '../utils/planTime') return load('../src/utils/planTime.ts')
    return require(name)
  } })
  return module.exports
}

const PlanBillingSummary = load('../src/components/PlanBillingSummary.tsx').default

const summary = {
  predbat_cost: 2.5, billed_cost: 2.62, diff: 0.12, credits: 0, credits_pending: 0, axle: 0, axle_slots: 0,
  saving_slots: 0, saving_points: 0, saving_value: 0, saving_awarded: null, saving_awarded_value: null, saving_points_valued: true, saving_awarded_pending: 0,
  standing_predbat: 0.5, standing_billed: 0.49, import_kwh: [10.1, 10.2], export_kwh: [3, null], billed_until: '2026-12-20T23:00:00Z',
  missing_slots: 0, export_pending_slots: 0, import_only: false, supplier: 'octopus'
}

const render = (overrides, plan = {}) => renderToStaticMarkup(React.createElement(PlanBillingSummary, { plan: { rows: [], currency_symbols: ['£', 'p'], timezone: 'Europe/London', billing_summary: { ...summary, ...overrides }, ...plan } }))
const tiles = html => Object.fromEntries([...html.matchAll(/<dt>(.*?)<\/dt><dd[^>]*>(.*?)<\/dd>/g)].map(match => [match[1].replace(/<!-- -->/g, ''), match[2].replace(/<!-- -->/g, '')]))

test('the billing summary shows the day against the bill, with the difference coloured', () => {
  const html = render({})
  assert.deepEqual(tiles(html), {
    'Predbat cost': '£2.50', 'Billed (Octopus)': '£2.62', Difference: '+£0.12', 'Import kWh': '10.1 vs 10.2', 'Export kWh': '—', 'Standing charge‡': '£0.50 vs £0.49'
  })
  assert.match(html, /<dd class="is-more">\+£0.12/)
  assert.match(html, /billed to Sun 23:00/)
  assert.doesNotMatch(html, /Credits|Axle|Saving session|import only:/)
  assert.match(render({ diff: -0.004 }), /<dd>£0.00<\/dd>/)
  assert.match(render({ diff: -0.3 }), /<dd class="is-less">-£0.30/)
})

test('credits, Axle, saving sessions and pending slots add their tiles and notes', () => {
  const html = render({ credits: 0, credits_pending: 2, axle: 0.4, axle_slots: 2, saving_slots: 2, saving_points: 120, saving_value: 0.96, saving_awarded: 100, saving_awarded_value: 0.8, saving_awarded_pending: 1, missing_slots: 1, export_pending_slots: 3, import_only: true, supplier: null })
  const values = tiles(html)
  assert.equal(values['Credits*'], 'pending')
  assert.equal(values['Axle (est.)†'], '-£0.40')
  assert.equal(values['Saving session (est.)§'], '120 pts, about £0.96 (100 awarded, about £0.80, more to come)')
  assert.ok('Billed (supplier)' in values)
  assert.match(html, /1 slot before that not billed yet/)
  assert.match(html, /3 slots billed for import only/)
  assert.match(html, /\(2 not posted yet\)/)
  assert.match(html, /import only: no export billing is read/)
  assert.equal(tiles(render({ credits: 1.2 }))['Credits*'], '-£1.20')
})

test('no billing summary renders nothing', () => {
  assert.equal(renderToStaticMarkup(React.createElement(PlanBillingSummary, { plan: { rows: [] } })), '')
})
