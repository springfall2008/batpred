import assert from 'node:assert/strict'
import fs from 'node:fs'
import { test } from 'node:test'
import { fileURLToPath } from 'node:url'

import React from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { createRequire } from 'node:module'

import { runTs } from './load-ts.mjs'

const utilityPath = fileURLToPath(new URL('../src/utils/metrics.ts', import.meta.url))

function loadUtilities() {
  const source = fs.readFileSync(utilityPath, 'utf8')
  return runTs(source, { Date })
}

test('metric helpers summarise labelled values and timestamps', () => {
  const { formatMetricAge, metricVersion, sumMetricValues } = loadUtilities()

  assert.equal(sumMetricValues({ "{'type': 'warning'}": 2, "{'type': 'error'}": 3 }), 5)
  assert.equal(metricVersion({ "{'version': 'v9.2.0'}": 1 }), 'v9.2.0')
  assert.equal(formatMetricAge(1000, 4665), '1h 1m ago')
  assert.equal(formatMetricAge(0, 4665), 'Never')
})

test('metric chart helpers split signed power and order energy totals', () => {
  const { metricEnergyValues, metricPowerValues } = loadUtilities()
  const metrics = {
    battery_power: -2.5,
    grid_power: 1.25,
    load_power: 0.8,
    pv_power: 3.1,
    load_today_kwh: 9.2,
    pv_today_kwh: 12.4,
    import_today_kwh: 2.3,
    export_today_kwh: 4.7
  }

  assert.deepEqual(Array.from(metricPowerValues(metrics)), [2.5, 0, 0.8, 3.1, 0, 1.25])
  assert.deepEqual(Array.from(metricEnergyValues(metrics)), [9.2, 12.4, 2.3, 4.7])
})

test('dashboard chart descriptions contain the values and units shown in each chart', () => {
  const source = fs.readFileSync(new URL('../src/components/MetricsCharts.tsx', import.meta.url), 'utf8')
  const require = createRequire(import.meta.url)
  const loaded = runTs(source, {
    require: name => name === 'chart.js' ? { Chart: { register() {} } } : name.endsWith('/metrics') ? loadUtilities() : name.endsWith('/useThemeRevision') ? { useThemeRevision: () => 0 } : require(name)
  })
  const metrics = { battery_soc_percent: 42, battery_soc_kwh: 4.2, battery_max_kwh: 10, battery_power: -2.5, grid_power: 1.25, load_power: 0.8, pv_power: 3.1, load_today_kwh: 9.2, pv_today_kwh: 12.4, import_today_kwh: 2.3, export_today_kwh: 4.7 }
  const html = renderToStaticMarkup(React.createElement(loaded.default, { metrics, socBoundaries: { low: 20, medium: 50 } }))
  assert.match(html, /42%, 4\.2 of 10\.0 kWh/)
  assert.match(html, /battery charge 2\.50 kW.*grid export 1\.25 kW/)
  assert.match(html, /load 9\.2 kWh.*grid export 4\.7 kWh/)
})

test('cost and saving tones follow the sign of the figure as displayed', () => {
  const { costTone, savingTone } = loadUtilities()

  assert.equal(savingTone(125), 'good')
  assert.equal(savingTone(-125), undefined)
  assert.equal(savingTone(0.4), undefined)
  assert.equal(savingTone(0.5), 'good')
  assert.equal(costTone(-125), 'good')
  assert.equal(costTone(125), undefined)
  assert.equal(costTone(-0.4), undefined)
  assert.equal(costTone(Number.NaN), undefined)
})

test('Performance and health starts with the system health cards, and All metrics reveals the rest', () => {
  const require = createRequire(import.meta.url)
  const metrics = {
    up: { "{'version': 'v10.2.0'}": 1 }, errors_total: {}, last_update_timestamp: 1000, config_valid: 0, config_warnings: 0, config_errors: { pv_today: 'missing' },
    plan_valid: 1, plan_age_minutes: 3, data_age_days: 28, data_age_required_days: 7, currency_symbol: '£', cost_today: 120, savings_today_pvbat: 90, savings_today_actual: 200, savings_today_predbat_adjusted: 50,
    api_services: {}, solcast_api_limit: 10, solcast_api_used: 4, solcast_api_remaining: 6, pv_scaling_worst: 1, pv_scaling_best: 1, pv_scaling_total: 1,
    control_conflicts_24h: 0, control_conflicts_sustained_total: 0, control_conflicts_events: [], control_conflicts_sustained_controls: [], control_failures_24h: 0, control_failures_total: 0, control_failures_events: []
  }
  const states = [metrics]
  let cursor = 0
  const react = { useEffect() {}, useState(initial) { const index = cursor++; if (!(index in states)) states[index] = initial; return [states[index], value => { states[index] = value }] } }
  const Panel = runTs(fs.readFileSync(new URL('../src/components/MetricsPanel.tsx', import.meta.url), 'utf8'), {
    require(name) {
      if (name === 'react') return react
      if (name.endsWith('/metrics')) return loadUtilities()
      if (name === './MetricsCharts') return { __esModule: true, default: () => 'Charts' }
      if (name.startsWith('../utils/')) return { formatMajorCurrency: String, formatPlanTime: String, pollWhileVisible() {} }
      return name.endsWith('.css') ? {} : require(name)
    }
  }).default
  const nodes = node => !node || typeof node !== 'object' ? [] : [node, ...[node.props?.children].flat(Infinity).flatMap(nodes)]
  const render = () => { cursor = 0; return Panel({ lastStarted: null, now: 1000000, socBoundaries: { low: 20, medium: 50 } }) }

  let html = renderToStaticMarkup(render())
  assert.match(html, /System health/)
  assert.match(html, /Configuration errors/, 'configuration errors are never hidden')
  assert.match(html, /aria-expanded="false"/)
  assert.doesNotMatch(html, /Charts|Cost and savings|Control failures/)

  nodes(render()).find(node => node.type === 'button').props.onClick()
  html = renderToStaticMarkup(render())
  assert.match(html, /aria-expanded="true"/)
  for (const heading of ['Charts', 'Cost and savings', 'API services', 'Solar forecasting', 'Control conflicts', 'Control failures']) assert.match(html, new RegExp(heading))
})
