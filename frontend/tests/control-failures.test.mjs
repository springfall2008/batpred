import assert from 'node:assert/strict'
import fs from 'node:fs'
import { test } from 'node:test'

import { fakeHooks, loadTs, nodes, settle, text } from './load-ts.mjs'

const at = value => Date.parse(value) / 1000
const failure = { inverter: 0, mode: 'Charging', slot_start: at('2026-12-24T01:30:00Z'), slot_end: at('2026-12-24T02:00:00Z'), at: at('2026-12-24T01:35:00Z'), requested_w: 2600, measured_w: 40, failed_minutes: 12.34 }
const metrics = {
  up: { "{'version': 'v10'}": 1 }, errors_total: {}, last_update_timestamp: at('2026-12-24T02:00:00Z'), config_valid: 1, config_warnings: 0, config_errors: {}, plan_valid: 1, plan_age_minutes: 1,
  data_age_days: 7, data_age_required_days: 7, currency_symbol: '£', cost_today: 0, savings_today_pvbat: 0, savings_today_actual: 0, savings_today_predbat_adjusted: 0,
  api_services: {}, pv_scaling_worst: 1, pv_scaling_best: 1, pv_scaling_total: 1,
  control_conflicts_24h: 0, control_conflicts_sustained_total: 0, control_conflicts_events: [], control_conflicts_sustained_controls: [],
  control_failures_24h: 0, control_failures_total: 0, control_failures_events: []
}

/** Render the panel with the given metrics, and return a function that renders it again. */
async function renderPanel(changes) {
  const hooks = fakeHooks()
  const { default: MetricsPanel } = loadTs(new URL('../src/components/MetricsPanel.tsx', import.meta.url), {
    mocks: { react: hooks.react, './MetricsCharts': { default: () => null }, '/polling': { pollWhileVisible: () => () => {} } },
    fetch: async () => ({ ok: true, json: async () => ({ ...metrics, ...changes }) }), Intl
  })
  const render = () => { hooks.begin(); const tree = MetricsPanel({ lastStarted: null, now: Date.parse('2026-12-24T02:00:00Z'), socBoundaries: { low: 20, medium: 50 }, timezone: 'Europe/Madrid' }); hooks.flush(); return tree }
  render()
  await settle()
  return render
}

const allMetrics = panel => nodes(panel).find(node => node.type === 'button')
const headings = panel => nodes(panel).filter(node => node.type === 'h3').map(text)

/** Open All metrics and return the Control failures section. */
async function renderFailures(changes) {
  const render = await renderPanel(changes)
  allMetrics(render()).props.onClick()
  return nodes(render()).find(node => node.props?.className === 'metrics-section' && nodes(node).some(child => child.type === 'h3' && text(child) === 'Control failures'))
}

const cards = section => nodes(section).filter(node => node.props?.label).map(({ props }) => [props.label, props.value, props.tone])

test('failed slots are counted and listed newest first in the plan time zone', async () => {
  const freeze = { ...failure, inverter: 1, mode: 'Freeze charging', slot_start: at('2026-12-24T03:00:00Z'), slot_end: at('2026-12-24T03:30:00Z'), requested_w: null, measured_w: -512 }
  const section = await renderFailures({ control_failures_24h: 2, control_failures_total: 31, control_failures_events: [failure, freeze] })
  assert.deepEqual(cards(section), [['Failed slots · 24h', '2', 'warning'], ['Failed slots · total', '31', undefined]])
  const rows = nodes(section).filter(node => node.type === 'tr').slice(1).map(row => nodes(row).filter(node => node.type === 'td').slice(1).map(text))
  assert.deepEqual(rows, [
    ['1', 'Freeze charging', '04:00–04:30', '—', '-512 W', '12.3'],
    ['0', 'Charging', '02:30–03:00', '2600 W', '40 W', '12.3']
  ])
})

test('a restored record without a measured power still shows', async () => {
  const section = await renderFailures({ control_failures_24h: 1, control_failures_events: [{ ...failure, measured_w: undefined }] })
  assert.match(text(section), /2600 W—12\.3/)
})

test('no recent failures leaves the counts and no table', async () => {
  const section = await renderFailures({ control_failures_total: 5 })
  assert.deepEqual(cards(section), [['Failed slots · 24h', '0', 'good'], ['Failed slots · total', '5', undefined]])
  assert.equal(nodes(section).some(node => node.type === 'table'), false)
})

test('the panel starts with system health only, and All metrics shows the rest', async () => {
  const render = await renderPanel({ config_errors: { pv_today: 'missing' } })
  assert.deepEqual(headings(render()), ['System health'])
  assert.match(text(render()), /Configuration errors/)
  assert.equal(allMetrics(render()).props['aria-expanded'], false)
  allMetrics(render()).props.onClick()
  assert.deepEqual(headings(render()), ['System health', 'Cost and savings', 'API services', 'Solar forecasting', 'Control conflicts', 'Control failures'])
  assert.equal(allMetrics(render()).props['aria-expanded'], true)
})

test('control problems show without opening All metrics', async () => {
  assert.deepEqual(headings((await renderPanel({ control_failures_24h: 1 }))()), ['System health', 'Control failures'])
  assert.deepEqual(headings((await renderPanel({ control_conflicts_24h: 1 }))()), ['System health', 'Control conflicts'])
  // Old failures are not a current problem
  assert.deepEqual(headings((await renderPanel({ control_failures_total: 5 }))()), ['System health'])
})

test('the compact row of health cards never hides one with a problem', () => {
  const css = fs.readFileSync(new URL('../src/components/MetricsPanel.css', import.meta.url), 'utf8')
  const hiding = css.match(/\.is-compact[^{]*\{\s*display: none;/g)
  assert.equal(hiding.length, 2, 'one rule for three columns and one for two')
  for (const rule of hiding) assert.match(rule, /:nth-child\(n \+ [34]\):not\(:has\(\.is-warning, \.is-bad\)\)/)
})
