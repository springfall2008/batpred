import assert from 'node:assert/strict'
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

/** Render the panel with the given metrics and return its Control failures section. */
async function renderFailures(changes) {
  const hooks = fakeHooks()
  const { default: MetricsPanel } = loadTs(new URL('../src/components/MetricsPanel.tsx', import.meta.url), {
    mocks: { react: hooks.react, './MetricsCharts': { default: () => null }, '/polling': { pollWhileVisible: () => () => {} } },
    fetch: async () => ({ ok: true, json: async () => ({ ...metrics, ...changes }) }), Intl
  })
  const render = () => { hooks.begin(); const tree = MetricsPanel({ lastStarted: null, now: Date.parse('2026-12-24T02:00:00Z'), socBoundaries: { low: 20, medium: 50 }, timezone: 'Europe/Madrid' }); hooks.flush(); return tree }
  render()
  await settle()
  nodes(render()).find(node => node.type === 'button').props.onClick()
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
