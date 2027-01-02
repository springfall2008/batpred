import assert from 'node:assert/strict'
import fs from 'node:fs'
import { createRequire } from 'node:module'
import { test } from 'node:test'
import { fileURLToPath } from 'node:url'

import React from 'react'
import { renderToStaticMarkup } from 'react-dom/server'

import { fakeHooks, loadTs, nodes, runTs, text } from './load-ts.mjs'

const require = createRequire(import.meta.url)
const componentPath = fileURLToPath(new URL('../src/components/PlanTable.tsx', import.meta.url))
const currencyUtilityPath = fileURLToPath(new URL('../src/utils/currency.ts', import.meta.url))
const planUtilityPath = fileURLToPath(new URL('../src/utils/plan.ts', import.meta.url))
const planTimeUtilityPath = fileURLToPath(new URL('../src/utils/planTime.ts', import.meta.url))
const rateSourcePath = fileURLToPath(new URL('../src/components/rateSource.ts', import.meta.url))
const splitActionsFixturePath = fileURLToPath(new URL('./fixtures/plan-data-split-actions.json', import.meta.url))

function loadTypeScriptModule(path, globals) {
  const source = fs.readFileSync(path, 'utf8')
  return runTs(source, globals)
}

function loadPopup() {
  const source = fs.readFileSync(fileURLToPath(new URL('../src/components/Popup.tsx', import.meta.url)), 'utf8')
  return runTs(source, { require: specifier => specifier.endsWith('.css') ? {} : require(specifier) })
}

function loadPlanTable(globals = {}) {
  const source = fs.readFileSync(componentPath, 'utf8')
  return runTs(source, {
    FormData,
    console,
    ...globals,
    require(specifier) {
      if (specifier.endsWith('.css')) {
        return {}
      }

      if (specifier.endsWith('/utils/currency')) {
        return loadTypeScriptModule(currencyUtilityPath)
      }

      if (specifier.endsWith('/utils/plan')) {
        return loadTypeScriptModule(planUtilityPath, globals)
      }

      if (specifier.endsWith('/hooks/useMediaQuery')) {
        return loadTypeScriptModule(fileURLToPath(new URL('../src/hooks/useMediaQuery.ts', import.meta.url)), { ...globals, require })
      }

      if (specifier.endsWith('/usePlanOptionsChange')) return { usePlanOptionsChange() {} }

      if (specifier.endsWith('/utils/numberInput')) {
        return loadTypeScriptModule(fileURLToPath(new URL('../src/utils/numberInput.ts', import.meta.url)))
      }

      if (specifier.endsWith('/utils/planTime')) {
        return loadTypeScriptModule(planTimeUtilityPath)
      }

      if (specifier === './Popup') {
        return loadPopup()
      }

      if (specifier === './Modal') return { default: () => null }
      if (specifier === './PlanImageDialog') return { default: () => null }

      if (specifier === './DisplayOptions') return { PlanOptions: () => null }

      if (specifier === './planActionIcon') {
        const iconSource = fs.readFileSync(new URL('../src/components/planActionIcon.tsx', import.meta.url), 'utf8')
        return runTs(iconSource, { require })
      }

      if (specifier === './rateSource') {
        return loadTypeScriptModule(rateSourcePath)
      }

      if (specifier === './NordPoolIcon') {
        return (props) => React.createElement('svg', { ...props, 'data-icon': 'nord-pool' })
      }

      if (specifier === './SnailIcon') {
        return () => React.createElement('svg', { 'data-icon': 'snail' })
      }

      return require(specifier)
    }
  })
}

const row = {
  time: '2099-01-01T12:00:00Z',
  slot_minute: 720,
  import_rate: 10,
  export_rate: 5,
  import_rate_adjusted: 12.34,
  export_rate_adjusted: 4.25,
  rate_color_import: '#3AEE85',
  state: 'Demand',
  state_target: '60',
  show_limit: '60 (55)',
  state_override: '',
  reasons: [],
  pv_forecast: 1.2,
  pv_forecast10: 0.8,
  load_forecast: 0.5,
  load_forecast10: 0.3,
  load_color: '#F18261',
  clipped: 0.15,
  extra_load: '0.10, 0.05',
  soc_percent: 60,
  soc_change: 0,
  cost_change: 0.12,
  total_cost: 1.23,
  cost_color: '#FFFF00',
  description: ''
}

const plan = {
  rows: [row],
  reason_templates: {},
  currency_symbols: ['€', 'c'],
  soc: 6,
  soc_max: 10,
  mode: 'Control charge & discharge',
  num_cars: 0,
  car_charging_from_battery: true,
  car_energy_reported_load: false,
  totals: {
    total_cost: 2.34,
    pv_forecast: 1.2,
    load_forecast: 2.4,
    soc_percent: 55
  }
}

const overrides = {
  manual_charge_times: [],
  manual_export_times: [],
  manual_freeze_charge_times: [],
  manual_freeze_export_times: [],
  manual_demand_times: [],
  manual_import_rates: [],
  manual_export_rates: [],
  manual_load_adjust: [],
  manual_soc: [],
  manual_soc_max: []
}

function renderPlanTable(debugEnabled, selectedPlan = plan, globals = {}, selectedOverrides = overrides) {
  const PlanTable = loadPlanTable(globals).default

  return renderToStaticMarkup(
    React.createElement(PlanTable, {
      plan: selectedPlan,
      overrides: selectedOverrides,
      debugEnabled,
      onOverrideSubmitted() {}
    })
  )
}

test('daily cost resets at each new day while the forecast total stays unchanged', () => {
  const rows = [
    { ...row, time: '2099-01-01T23:30:00', total_cost: 1.23 },
    { ...row, time: '2099-01-02T00:00:00', total_cost: 1.50 },
    { ...row, time: '2099-01-02T00:30:00', total_cost: 1.75 },
    { ...row, time: '2099-01-03T00:00:00', total_cost: 2.00 }
  ]
  const normal = renderPlanTable(false, { ...plan, rows })
  const daily = renderPlanTable(false, { ...plan, rows, plan_daily_cost: true })
  const totals = html => [...html.matchAll(/<td class="plan-number">(€[^<]+)<\/td>/g)].map(match => match[1])
  assert.deepEqual(totals(normal), ['€1.23', '€1.50', '€1.75', '€2.00'])
  assert.deepEqual(totals(daily), ['€1.23', '€0.00', '€0.25', '€0.00'])
  assert.match(daily, /€2.34/)
})

test('phones leave the units out of the cells and list them under the table', () => {
  const window = { matchMedia: query => ({ matches: query !== '(orientation: landscape)' && query.startsWith('(max-width'), addEventListener() {}, removeEventListener() {} }) }
  const selected = { ...plan, num_cars: 1, carbon_enable: true }
  const cells = html => [...html.match(/<tr[^>]*class="[^"]*plan-row[\s\S]*?<\/tr>/)[0].matchAll(/<td[\s\S]*?<\/td>/g)].map(([cell]) => cell.replace(/<span class="visually-hidden">.*?<\/span>/g, '').replace(/<[^>]+>/g, ''))
  const units = html => html.match(/<p class="plan-units">(.*?)<\/p>/)?.[1].replace(/<\/strong>/g, '; ').replace(/<[^>]+>/g, '')
  const allColumns = { window, localStorage: { getItem: key => key === 'predbat-plan-columns' ? '{"pv":true,"car":true,"co2":true,"co2-total":true}' : null, setItem() {}, removeItem() {} } }
  const desktop = renderPlanTable(false, selected)
  const phone = renderPlanTable(false, selected, allColumns)

  assert.ok(cells(desktop).includes('+12c') && cells(desktop).includes('€1.23') && cells(desktop).includes('60%'))
  assert.equal(units(desktop), undefined)
  assert.ok(cells(phone).includes('+12') && cells(phone).includes('1.23') && cells(phone).includes('60'))
  assert.doesNotMatch(cells(phone).join('|'), /[€%]|\dc/)
  assert.equal(units(phone), 'Import, Export: c/kWh; PV, Load, Car: kWh; Target, SOC: %; Cost: c; Total: €; CO₂ intensity: g/kWh; CO₂ total: kg; ')
  // Phones start with fewer columns, to keep the text large
  assert.equal(units(renderPlanTable(false, selected, { window })), 'Import, Export: c/kWh; Load: kWh; Target, SOC: %; Cost: c; Total: €; ')
  // The Time heading has an icon, so it gets no short label for the day to run into
  assert.doesNotMatch(phone.match(/<thead>.*?<\/th>/)[0], /plan-column-label-mobile/)
  // Screen readers still hear them, in the cells and on the buttons
  assert.deepEqual([...phone.matchAll(/<span aria-hidden="true">([^<]*)<\/span><span class="visually-hidden">([^<]*)<\/span>/g)].map(match => match.slice(1)).slice(0, 3), [['60', '60%'], ['12', '12c'], ['1.23', '€1.23']])
  assert.match(phone, /import rate \d+\.\d\dc/i)
  assert.match(phone, /aria-label="Target SOC 60%/)
})

test('historical warnings show a flag and all errors in the action tooltip', () => {
  const html = renderPlanTable(false, {
    ...plan,
    rows: [{
      ...row,
      time: '2020-01-01T12:00:00Z',
      reasons: [
        { code: 'demand_steady', params: {} },
        { code: 'status_warning', params: { warnings: 'Warn: Sensor <unavailable>' } },
        { code: 'status_warning', params: { warnings: 'Error: Inverter offline' } }
      ]
    }]
  })
  assert.match(html, /data-icon="flag"/)
  assert.match(html, /class="[^"]*plan-warning-flag/)
  const tooltip = html.match(/class="popup plan-action-tooltip"[^>]*>(.*?)<\/span>/)?.[1]
  assert.ok(tooltip?.includes('Warn: Sensor &lt;unavailable&gt;; Error: Inverter offline'))
  assert.doesNotMatch(renderPlanTable(false), /data-icon="flag"/)
})

test('EV cells preserve uncertain energy alongside confirmed charging', () => {
  for (const [charging, uncertain, expected] of [
    [0, 2.63, '2.63'],
    [1, 2.63, '1.00 +2.63'],
    [1, undefined, '1.00'],
    [0, 0, '—'],
    [undefined, undefined, '—']
  ]) {
    const html = renderPlanTable(false, {
      ...plan,
      num_cars: 1,
      rows: [{ ...row, car_charging: charging, car_charging_cancelled: uncertain }],
      totals: { ...plan.totals, car_charging: charging ?? 0 }
    })
    const cell = html.match(/<td class="[^"]*plan-car[^"]*">(.*?)<\/td>/)?.[1]
    assert.ok(cell)
    assert.equal(cell.replace(/<[^>]*>/g, ''), expected)
    assert.equal(cell.includes('data-icon="car"'), (charging ?? 0) > 0 || (uncertain ?? 0) > 0)
    assert.equal(cell.includes('data-icon="clock"'), (uncertain ?? 0) > 0)
    if ((uncertain ?? 0) > 0) {
      assert.match(cell, /title="Scheduled car charging slot, not guaranteed"/)
      assert.match(cell, /aria-label="2\.63 kWh — Scheduled car charging slot, not guaranteed"/)
    }
    assert.match(html, new RegExp(`<td>${(charging ?? 0).toFixed(2).replace('.', '\\.')}</td>`))
  }
})

test('debug mode exposes the diagnostic plan values supplied by Predbat', () => {
  const html = renderPlanTable(true)

  assert.match(html, /Debug details are enabled/)
  // The Plan colours choice lives on the Theme & UI page
  assert.doesNotMatch(html, /Plan colour display/)
  assert.match(html, /PV \(10%\)/)
  assert.match(html, /Clip/)
  assert.match(html, /XLoad/)
  assert.match(html, /12\.34c with loss/)
  assert.match(html, /10\.00c/)
  assert.match(html, /aria-label="import rate \d+\.\d\dc, 12\.34c with loss per kWh/)
  assert.match(html, /€1\.23/)
  assert.match(html, /0\.80/)
  assert.match(html, /0\.15/)
  assert.match(html, /0\.10, 0\.05/)
  assert.match(html, /Internal optimiser limit/)
  assert.match(html, />\(55\)</)
})

test('a split charge and export slot displays both planned actions', () => {
  const fixture = JSON.parse(fs.readFileSync(splitActionsFixturePath, 'utf8'))

  const html = renderPlanTable(false, {
    ...plan,
    ...fixture.plan
  })

  assert.match(html, /plan-action-multiple/)
  assert.match(html, /plan-action-badge plan-action-charge/)
  assert.match(html, /plan-action-badge plan-action-export/)
  assert.match(html, />Charge<\/span>/)
  assert.match(html, />Export<\/span>/)
})

test('a Demand row with a car-hold reason displays Hold for Car', () => {
  const html = renderPlanTable(false, {
    ...plan,
    rows: [{
      ...row,
      state: 'Demand',
      reasons: [{ code: 'hold_for_car', params: {} }]
    }]
  })

  assert.match(html, /plan-action-neutral/)
  assert.match(html, />Hold for Car<\/span>/)
  assert.doesNotMatch(html, />Demand<\/span>/)
})

test('a car hold followed by export displays both actions in one slot', () => {
  const html = renderPlanTable(false, {
    ...plan,
    rows: [{
      ...row,
      state: 'Exp',
      state_text: '&#128663;',
      state2_text: 'Exp&searr;',
      reasons: [{ code: 'hold_for_car_before_export', params: { split_time: '14:15' } }]
    }]
  })

  assert.match(html, /plan-action-multiple/)
  assert.match(html, />Hold for Car<\/span>/)
  assert.match(html, />Export<\/span>/)
})

test('future rates show a prediction indicator', () => {
  const html = renderPlanTable(false, {
    ...plan,
    rows: [{ ...row, import_rate_adjust_type: 'future' }]
  })

  assert.match(html, /aria-label="Predicted rate"/)
  assert.match(html, /Predbat is using Nord Pool data/)
  assert.match(html, /data-icon="nord-pool"/)
})

test('event-adjusted slots show their backend event type once', () => {
  const html = renderPlanTable(false, {
    ...plan,
    rows: [{
      ...row,
      import_rate_adjust_type: 'saving',
      export_rate_adjust_type: 'saving',
      rate_event_type: 'octopus_power_down'
    }]
  })

  assert.match(html, /Octopus Power Down \/ Saving Session/)
  assert.match(html, /plan-saving-session-badge/)
  assert.match(html, /plan-saving-session-badge is-power-down/)
  assert.equal((html.match(/>Power Down</g) ?? []).length, 1)
})

test('energy event types use their semantic badge colour', () => {
  const eventColours = {
    octopus_power_up: 'power-up',
    octopus_happy_hour: 'power-up',
    octopus_free_electricity: 'power-up',
    axle_import: 'axle-import',
    axle_export: 'axle-export',
    axle_event: 'axle-event',
    energy_event: 'generic'
  }

  for (const [rateEventType, colour] of Object.entries(eventColours)) {
    const html = renderPlanTable(false, {
      ...plan,
      rows: [{
        ...row,
        import_rate_adjust_type: 'saving',
        rate_event_type: rateEventType
      }]
    })

    assert.match(html, new RegExp(`plan-saving-session-badge is-${colour}`))
  }
})

test('iBoost column appears when iBoost is enabled', () => {
  const enabledHtml = renderPlanTable(false, {
    ...plan,
    iboost_enable: true,
    rows: [{
      ...row,
      iboost: 1.25,
      iboost_change: 0.5,
      iboost_color: '#FFFF00'
    }],
    totals: {
      ...plan.totals,
      iboost: 1.75
    }
  })
  const disabledHtml = renderPlanTable(false)

  assert.match(enabledHtml, />iBoost</)
  assert.match(enabledHtml, /Cumulative energy diverted to iBoost/)
  assert.match(enabledHtml, /1\.25 \(\+0\.50\)/)
  assert.match(enabledHtml, /1\.75/)
  assert.match(enabledHtml, /--plan-cell-colour:#FFFF00/)
  assert.doesNotMatch(disabledHtml, />iBoost</)
})

test('normal mode keeps diagnostic plan values hidden', () => {
  const html = renderPlanTable(false)

  assert.doesNotMatch(html, /Debug details are enabled/)
  // The Plan colours choice lives on the Theme & UI page
  assert.doesNotMatch(html, /Plan colour display/)
  assert.doesNotMatch(html, /PV \(10%\)/)
  assert.doesNotMatch(html, /12\.34c with loss/)
  assert.doesNotMatch(html, /0\.10, 0\.05/)
  assert.doesNotMatch(html, /Internal optimiser limit/)
  assert.match(html, /plan-pv-value is-generating/)
  assert.match(html, /--plan-cell-colour:#3AEE85/)
  assert.match(html, /--plan-cell-colour:#F18261/)
  assert.match(html, /--plan-cell-colour:#FFFF00/)
  assert.match(html, /\+12c/)
  assert.match(html, /plan-column-label">Total<\/span>/)
  assert.match(html, /Plan total/)
  assert.match(html, /€2\.34/)
})

test('carbon columns appear only when carbon planning is enabled', () => {
  const carbonPlan = {
    ...plan,
    carbon_enable: true,
    rows: [{
      ...row,
      carbon_intensity: 123,
      carbon_change: 25,
      total_carbon: 0.42,
      carbon_intensity_color: '#90EE90',
      carbon_color: '#FFAA00'
    }],
    totals: {
      ...plan.totals,
      carbon_intensity: 123,
      total_carbon: 0.67
    }
  }

  const enabledHtml = renderPlanTable(false, carbonPlan)
  const disabledHtml = renderPlanTable(false)

  assert.match(enabledHtml, /CO₂ intensity/)
  assert.match(enabledHtml, /CO₂ total/)
  assert.match(enabledHtml, /0\.42/)
  assert.match(enabledHtml, /0\.67/)
  assert.match(enabledHtml, /--plan-cell-colour:#90EE90/)
  assert.doesNotMatch(disabledHtml, /CO₂ intensity/)
})

test('plan view selection maps history and baseline data', () => {
  const { getEffectivePlanState, selectPlanView, shouldShowPlanDebug } = loadTypeScriptModule(planUtilityPath)
  const history = { rows: ['history'] }
  const baseline = { rows: ['baseline'] }

  assert.equal(selectPlanView('plan', plan, history, baseline), plan)
  assert.equal(selectPlanView('yesterday', plan, history, baseline), history)
  assert.equal(selectPlanView('baseline', plan, history, baseline), baseline)

  assert.equal(shouldShowPlanDebug('plan', { ...plan, plan_debug: true }), true)
  assert.equal(shouldShowPlanDebug('plan', { ...plan, plan_debug: false }), false)
  assert.equal(shouldShowPlanDebug('yesterday', { ...plan, plan_debug: true }), false)
  // Show debug on the Theme & UI page shows them too, without the switch (#7085)
  const withChoice = loadTypeScriptModule(planUtilityPath, { localStorage: { getItem: key => key === 'predbat-plan-debug' ? 'on' : null } })
  assert.equal(withChoice.shouldShowPlanDebug('plan', { ...plan, plan_debug: false }), true)
  assert.equal(withChoice.shouldShowPlanDebug('yesterday', { ...plan, plan_debug: false }), false)
  // The developer switch no longer drives the Plan page's debug columns
  const app = fs.readFileSync(fileURLToPath(new URL('../src/App.tsx', import.meta.url)), 'utf8')
  assert.doesNotMatch(app, /statusData\.debug_enable/)
  assert.equal(getEffectivePlanState({ state: 'Demand', reasons: [{ code: 'hold_for_car', params: {} }] }), 'Hold for car')
  assert.equal(getEffectivePlanState({ state: 'Demand', reasons: [] }), 'Demand')
})

test('curtailment calls show beside the battery action and tint the PV value', () => {
  const rows = [
    { ...row, time: '2099-01-01T12:00:00Z', curtail_export: 'block', curtail_solar: 'off' },
    { ...row, time: '2099-01-01T12:30:00Z', curtail_export: 'block', curtail_solar: 'off_full', pv_color: '#C8A2C8' },
    { ...row, time: '2099-01-01T13:00:00Z', curtail_export: 'off', curtail_solar: 'off' }
  ]
  const html = renderPlanTable(false, { ...plan, rows })
  assert.equal((html.match(/plan-saving-session-badge is-curtail/g) ?? []).length, 2)
  assert.match(html, /Curtail export/)
  assert.match(html, /Solar off/)
  // The tint follows the plan's lilac PV colour (solar actually held back), not the call
  assert.equal((html.match(/plan-pv-value[^"]*is-curtailed/g) ?? []).length, 1)
  assert.doesNotMatch(renderPlanTable(false), /is-curtail/)
})

test('plan rows show local weekdays and slot times and mark only weather alerts', () => {
  const rows = [
    { ...row, time: '2099-01-01T23:30:00Z', alert: true },
    { ...row, time: '2099-01-02T00:00:00Z', alert: false }
  ]
  const render = timezone => renderPlanTable(false, { ...plan, rows, timezone })
  const html = render('Europe/London')
  assert.match(html, /class="plan-time"><span class="plan-weekday">Thu <\/span>23:30/)
  // The phone heading names the day in view, which starts as the first row's and follows these
  assert.match(html, /class="plan-day-in-view" aria-hidden="true" data-first="Thu">Thu</)
  assert.deepEqual([...html.matchAll(/data-day="(\w+)"/g)].map(match => match[1]), ['Thu', 'Fri'])
  assert.match(render('Europe/Madrid'), /class="plan-time"><span class="plan-weekday">Fri <\/span>00:30/)
  assert.match(html, /class="plan-number plan-soc[^"]*"[^>]*>(?:(?!<\/td>).)*<span class="plan-colour-value">\d+%<\/span><svg[^>]*data-icon="cloud-bolt"/)
  assert.equal(html.match(/data-icon="cloud-bolt"/g)?.length, 1)
})

test('override forms submit the selected slot in Predbat local time across midnight', () => {
  const { buildOverrideForm } = loadPlanTable()
  const time = '2026-12-07T23:30:00+0000'
  for (const action of ['Set Import', 'Set Load', 'Set SOC', 'Manual Charge']) {
    const form = buildOverrideForm(time, 'Europe/London', action)
    assert.equal(form.get('time'), 'Mon 23:30')
    assert.equal(form.get('action'), action)
  }
  assert.equal(buildOverrideForm(time, 'Europe/Madrid', 'Manual Charge').get('time'), 'Tue 00:30')
  assert.equal(buildOverrideForm([time, '2026-12-08T00:00:00+0000'], 'Europe/London', 'Manual Charge').get('time'), 'Mon 23:30,Tue 00:00')
  for (const zone of [undefined, 'Invalid/Zone']) {
    for (const offset of ['+0000', '+0530', '-04:00']) {
      assert.equal(buildOverrideForm('2026-12-07T23:30:00' + offset, zone, 'Manual Charge').get('time'), 'Mon 23:30')
    }
  }
})

test('plan override boxes treat a blank value as missing, not 0', () => {
  const { parseNumberInput } = loadTypeScriptModule(fileURLToPath(new URL('../src/utils/numberInput.ts', import.meta.url)))
  for (const blank of ['', ' ', '-', 'Infinity']) assert.equal(parseNumberInput(blank), null)
  for (const [text, value] of [['0', 0], ['-3.5', -3.5], ['12.25', 12.25]]) assert.equal(parseNumberInput(text), value)
  const source = fs.readFileSync(componentPath, 'utf8')
  assert.equal(source.match(/= parseNumberInput\(value\)/g).length, 3)
  assert.doesNotMatch(source, /Number\(value\)/)
})

for (const [cell, action, expected, blankMessage, subject, box = 0] of [
  ['RateCell', 'Set Import', '12.5', 'Enter a valid rate.', 'rate'],
  ['LoadCell', 'Set Load', '0.7', 'Enter a valid load forecast.', 'load forecast'],
  ['TargetCell', 'Set SOC', '55', 'Enter a target between 0 and 100%.', 'target SOC'],
  ['TargetCell', 'Set SOC Max', '80', 'Enter a maximum between 0 and 100%.', 'maximum SOC', 1]
]) {
  test(`the ${action} box rejects a blank, shows a failed save and sends the value typed`, async () => {
    const react = { ...React, ...fakeHooks().react }
    const posts = []
    let ok = false, open = false, submitted = 0
    const { default: PlanTable } = loadTs(new URL('../src/components/PlanTable.tsx', import.meta.url), {
      mocks: { react, 'react-dom': { flushSync: run => run() } },
      FormData, document: { hasFocus: () => true, addEventListener() {}, removeEventListener() {} },
      fetch: async (url, { body }) => { posts.push([url, body.get('action'), body.get('rate')]); return { ok, status: ok ? 200 : 500, json: async () => ({ success: ok }) } }
    })
    const table = PlanTable({ plan, overrides, debugEnabled: false, onOverrideSubmitted: () => { submitted++ } })
    const { type: Cell, props } = nodes(table).find(node => node.type?.name === cell)

    // From here on the hooks belong to the one cell
    const hooks = fakeHooks()
    Object.assign(react, hooks.react)
    const render = () => {
      hooks.begin()
      const tree = Cell({ ...props, open, onToggle: () => { open = !open }, onClose: () => { open = false } })
      hooks.flush()
      return type => nodes(tree).filter(node => node.type === type)[type === 'button' ? 0 : box]
    }
    const submit = async value => {
      render()('input').props.onChange({ target: { value } })
      await render()('form').props.onSubmit({ preventDefault() {} })
    }
    render()('button').props.onClick()
    await submit('')
    assert.equal(posts.length, 0)
    assert.ok(text(render()('form')).includes(blankMessage))
    await submit(expected)
    assert.ok(text(render()('form')).includes(`Unable to update ${subject}: HTTP 500`))
    const alert = nodes(render()('form')).find(node => node.props?.role === 'alert')
    assert.ok(alert.props.id)
    assert.equal(render()('input').props['aria-describedby'], alert.props.id)
    assert.equal(submitted, 0)
    ok = true
    await submit(expected)
    assert.deepEqual(posts, Array(2).fill(['../rate_override', action, expected]))
    assert.equal(open, false)
    assert.equal(submitted, 1)
  })
}

test("the plan table's cog opens the plan options, and a choice there changes the plan behind it", () => {
  const hooks = fakeHooks()
  const stored = {}
  let fitDeps
  // The table isn't in a document here, so its layout effects don't run
  const useLayoutEffect = (_, deps) => { if (deps?.includes(plan.rows)) fitDeps = deps }
  const { default: PlanTable } = loadTs(new URL('../src/components/PlanTable.tsx', import.meta.url), {
    mocks: { react: { ...React, ...hooks.react, useLayoutEffect }, 'react-dom': { flushSync: run => run() } },
    localStorage: { getItem: key => stored[key] ?? null }
  })
  const render = (props = { offerDebug: true }) => {
    hooks.begin()
    return nodes(PlanTable({ plan, overrides, debugEnabled: false, onOverrideSubmitted() {}, ...props }))
  }
  const named = (tree, name) => tree.find(node => node.type?.name === name)
  const isDots = tree => !tree.find(node => node.type === 'table').props.className.includes('is-cell-colours')
  let tree = render()
  assert.equal(named(tree, 'Modal'), undefined)
  tree.find(node => node.props?.['aria-label'] === 'Plan settings').props.onClick()
  tree = render()
  assert.equal(isDots(tree), false)
  assert.equal(named(tree, 'PlanOptions').props.offerDebug, true)
  assert.equal(named(render({}), 'PlanOptions').props.offerDebug, false, 'Compare and What If plans do not follow Show debug')
  const fittedWith = fitDeps
  stored['predbat-plan-colours'] = 'dots'
  tree = render()
  assert.equal(isDots(tree), true)
  assert.notDeepEqual(fitDeps, fittedWith, 'dots change the table width, so Fit to width measures it again')
  const scrolls = []
  tree.find(node => node.props?.['aria-label'] === 'Plan settings').props.ref.current = { scrollIntoView: options => scrolls.push({ ...options }) }
  named(tree, 'Modal').props.onClose()
  assert.equal(named(render(), 'Modal'), undefined)
  assert.deepEqual(scrolls, [{ block: 'nearest' }], 'the cog is back on screen if hiding the sections moved it off')
})

test('the camera opens the plan image, named after the first day of the plan', () => {
  const hooks = fakeHooks()
  const { default: PlanTable } = loadTs(new URL('../src/components/PlanTable.tsx', import.meta.url), {
    mocks: { react: { ...React, ...hooks.react, useLayoutEffect() {} }, 'react-dom': { flushSync: run => run() } }
  })
  const render = props => { hooks.begin(); return nodes(PlanTable({ plan, overrides, debugEnabled: false, onOverrideSubmitted() {}, ...props })) }
  const dialog = tree => tree.find(node => node.type?.name === 'PlanImageDialog')
  let tree = render()
  assert.equal(dialog(tree), undefined)
  tree.find(node => node.props?.['aria-label'] === 'Save plan as an image').props.onClick()
  tree = render()
  assert.match(dialog(tree).props.fileName, /^predbat-plan-\d{4}-\d\d-\d\d\.png$/)
  assert.match(dialog(render({ tariff: 'Agile' })).props.fileName, /\d-Agile\.png$/)
  dialog(tree).props.onClose()
  assert.equal(dialog(render()), undefined)
})

test('the target cell shows a maximum SOC override and clears it without touching the minimum', async () => {
  const limited = { ...overrides, manual_soc_max: [{ minutes: 720, target: 80 }] }
  const cellOf = html => html.match(/<td class="[^"]*plan-target.*?<\/td>/)[0]
  const shown = cellOf(renderPlanTable(false, plan, {}, limited))
  assert.match(shown, /aria-label="Target SOC 60%, max 80%"/)
  assert.match(shown, /max 80%/)
  assert.doesNotMatch(cellOf(renderPlanTable(false, plan)), /max/)

  const react = { ...React, ...fakeHooks().react }
  const posts = []
  const { default: PlanTable } = loadTs(new URL('../src/components/PlanTable.tsx', import.meta.url), {
    mocks: { react, 'react-dom': { flushSync: run => run() } },
    FormData, document: { addEventListener() {}, removeEventListener() {} },
    fetch: async (url, { body }) => { posts.push([body.get('action'), body.get('rate')]); return { ok: true, json: async () => ({ success: true }) } }
  })
  const { type: Cell, props } = nodes(PlanTable({ plan, overrides: limited, debugEnabled: false, onOverrideSubmitted() {} })).find(node => node.type?.name === 'TargetCell')
  Object.assign(react, fakeHooks().react)
  const tree = Cell({ ...props, open: true })
  assert.match(text(tree), /SOC override/)
  const clears = nodes(tree).filter(node => node.type === 'button' && /^(Use Predbat target|Remove maximum)$/.test(text(node)))
  assert.deepEqual(clears.map(text), ['Remove maximum'])
  await clears[0].props.onClick()
  assert.deepEqual(posts, [['Clear SOC Max', '80']])
})

test('plan cells explain what each scenario gives, and stay quiet where the scenarios agree', () => {
  const scenarioPlan = {
    ...plan, scenario_fields: ['soc_percent', 'pv_forecast', 'load_forecast', 'cost_change', 'total_cost'], scenario_names: { 10: 'Pessimistic', 90: 'Optimistic' },
    rows: [{ ...row, scenarios: { 90: [75, 2.4, 0.5, -0.05, 1.1], 10: [48, 0.8, 0.5, 0.2, 1.5] } }]
  }
  const tips = html => [...html.matchAll(/class="popup plan-scenario-tooltip"[^>]*>([^<]*)</g)].map(match => match[1].split('\n'))
  assert.deepEqual(tips(renderPlanTable(false, scenarioPlan)), [
    ['Expected 1.20 kWh', 'Pessimistic 0.80 kWh', 'Optimistic 2.40 kWh'],
    // The load is the same in every scenario, so it has no tip
    ['Expected 60%', 'Pessimistic 48%', 'Optimistic 75%'],
    ['Expected +12c', 'Pessimistic +20c', 'Optimistic -5c'],
    ['Expected €1.23', 'Pessimistic €1.50', 'Optimistic €1.10']
  ])
  // Field order comes from the plan, and a scenario the plan does not name is still shown
  const reordered = { ...scenarioPlan, scenario_fields: ['load_forecast'], scenario_names: undefined, rows: [{ ...row, scenarios: { 10: [0.9] } }] }
  assert.deepEqual(tips(renderPlanTable(false, reordered)), [['Expected 0.50 kWh', 'PV10 0.90 kWh']])
  assert.deepEqual(tips(renderPlanTable(false)), [])
})

test('scenario totals restart each day when the plan shows daily costs', () => {
  const day = (time, total_cost, scenarios) => ({ ...row, time, total_cost, scenarios })
  const daily = {
    ...plan, timezone: 'UTC', plan_daily_cost: true, scenario_fields: ['total_cost'], scenario_names: { 10: 'Pessimistic' },
    rows: [day('2099-01-01T23:30:00Z', 1, { 10: [2] }), day('2099-01-02T00:00:00Z', 1.5, { 10: [3] }), day('2099-01-02T00:30:00Z', 1.75, { 10: [4] })]
  }
  const tips = [...renderPlanTable(false, daily).matchAll(/plan-scenario-tooltip"[^>]*>([^<]*)</g)].map(match => match[1])
  assert.deepEqual(tips, ['Expected €1.00\nPessimistic €2.00', 'Expected €0.25\nPessimistic €1.00'])

  // A scenario left out of the midnight row matched the expected plan there, so its day starts from the same total
  const same = { ...daily, rows: [daily.rows[0], day('2099-01-02T00:00:00Z', 1.5), daily.rows[2]] }
  assert.match(renderPlanTable(false, same), /Expected €0\.25\nPessimistic €2\.50</)
})

test('history shows the car rate beside the house rate where they differ', () => {
  const PlanTable = loadPlanTable().default
  const split = { ...row, rate_split: true, car_rate: 28, car_rate_color: '#F18261' }
  const render = (rows, readOnly) => renderToStaticMarkup(React.createElement(PlanTable, { plan: { ...plan, rows }, overrides, debugEnabled: false, readOnly, onOverrideSubmitted() {} }))
  const cells = html => [...html.matchAll(/<td class="[^"]*plan-rate-cell.*?<\/td>/g)].map(match => match[0])

  const [importCell, exportCell] = cells(render([split], true))
  assert.match(importCell, /aria-label="import rate 10\.00c, car rate 28\.00c per kWh"/)
  assert.match(importCell, /data-icon="car".*<span class="plan-colour-value" style="--plan-cell-colour:#F18261">28\.00c/)
  assert.doesNotMatch(exportCell, /plan-rate-car|car rate/)

  // The same rate for both, or the live plan, where the cell is an editor for the house rate
  assert.doesNotMatch(render([{ ...split, rate_split: false }], true), /plan-rate-car/)
  assert.doesNotMatch(render([split], false), /plan-rate-car/)
})

test('history links each slot to the debug snapshot taken at its start', () => {
  const PlanTable = loadPlanTable().default
  const rows = [{ ...row, time: '2026-12-24T02:00:00+0000' }, { ...row, time: '2026-12-24T02:30:00+0000' }]
  const render = debugSnapshots => renderToStaticMarkup(React.createElement(PlanTable, { plan: { ...plan, rows, timezone: 'Europe/London' }, overrides, debugEnabled: false, readOnly: true, onOverrideSubmitted() {}, debugSnapshots }))
  const html = render([{ id: 'a b&c', timestamp: '2026-12-24T02:30:00.400000+00:00' }, { id: 'between', timestamp: '2026-12-24T02:10:00+00:00' }, { id: 'broken', timestamp: '' }])
  assert.deepEqual([...html.matchAll(/href="([^"]*debug_history[^"]*)"/g)].map(match => match[1]), ['../debug_history_download?id=a%20b%26c'])
  assert.match(html, /aria-label="Download the debug snapshot from 02:30"/)

  // Every row keeps the same number of cells, and the column goes when no slot has a snapshot
  const cells = markup => ({
    head: markup.match(/<thead>.*<\/thead>/)[0].match(/<th>/g).length,
    body: [...markup.matchAll(/<tr class="plan-row.*?<\/tr>/g)].map(match => match[0].match(/<td/g).length),
    foot: markup.match(/<tfoot>.*<\/tfoot>/)[0].match(/<td/g).length + 3
  })
  assert.deepEqual(cells(html), { head: 11, body: [11, 11], foot: 11 })
  assert.deepEqual(cells(render([])), { head: 10, body: [10, 10], foot: 10 })
  assert.doesNotMatch(render([{ id: 'between', timestamp: '2026-12-24T02:10:00+00:00' }]), /debug_history_download/)
})

test('export rates are coloured like the import rates', () => {
  const html = renderPlanTable(false, { ...plan, rows: [{ ...row, rate_color_export: '#48deff' }] })
  const exportCell = html.match(/<td class="([^"]*)" style="([^"]*)"><div class="plan-rate-control"><button[^>]*aria-label="export rate/)
  assert.ok(exportCell, 'export rate cell carries a colour')
  assert.match(exportCell[1], /has-plan-cell-colour/)
  assert.match(exportCell[2], /--plan-cell-colour:#48deff/)
})

test('phone layout hides action labels by class, so layered icons and split badges stay visible', () => {
  const html = renderPlanTable(false, { ...plan, rows: [{ ...row, state: 'Exp' }] })
  assert.match(html, /<span class="fa-layers[^"]*">/)
  assert.match(html, /<span class="plan-action-label">Export<\/span>/)

  const css = fs.readFileSync(fileURLToPath(new URL('../src/pages/PlanPage.css', import.meta.url)), 'utf8')
  assert.match(css, /\.plan-table:not\(\.is-cards\) \.plan-action-label \{[^}]*clip: rect\(0, 0, 0, 0\)/)
  assert.doesNotMatch(css, /\.plan-action > span:first-of-type/)
  assert.doesNotMatch(css, /\.plan-table\.is-debug/, 'as specific as .is-cards and loaded later, so it would undo the cards')
})

test('plan cells are filled with colour unless Dots or Underline was chosen', () => {
  const tableClass = value => renderPlanTable(false, plan, { localStorage: { getItem: key => key === 'predbat-plan-colours' ? value : null } }).match(/<table[^>]*class="([^"]*)"/)[1]
  assert.equal(tableClass(null), 'plan-table is-cell-colours is-filled-actions')
  assert.equal(tableClass('dots'), 'plan-table is-dot-colours')
  assert.equal(tableClass('underline'), 'plan-table is-underline-colours')
  const css = fs.readFileSync(fileURLToPath(new URL('../src/components/PlanTable.css', import.meta.url)), 'utf8')
  assert.match(css, /\.is-dot-colours \.has-plan-cell-colour \.plan-colour-value::before \{[^}]*background: var\(--plan-cell-colour\);/)
  assert.match(css, /\.is-underline-colours \.plan-colour-value \{[^}]*underline 3px var\(--plan-cell-colour, transparent\);/, 'values without a colour get no line')
})

test('the phone layout hides the weekday on each slot, and the words after a debug rate', () => {
  const css = fs.readFileSync(fileURLToPath(new URL('../src/pages/PlanPage.css', import.meta.url)), 'utf8')
  assert.match(css, /\.plan-table \.plan-weekday,\s*\.plan-table \.plan-with-loss,\s*\.plan-table \.plan-now-label \{\s*display: none;/)
})

test('the phone layout stacks a slot\'s two actions, which side by side would shrink the text (#7044)', () => {
  const css = fs.readFileSync(fileURLToPath(new URL('../src/pages/PlanPage.css', import.meta.url)), 'utf8')
  assert.match(css, /\.plan-table :is\(\.plan-action, \.plan-action-badges\) \{\s*flex-direction: column;/)
})

test('PV cells use the classic plan colours, and none when there is too little solar', () => {
  const pvCell = colour => renderPlanTable(false, { ...plan, rows: [{ ...row, pv_forecast: 0.4, pv_color: colour }] }).match(/<td class="plan-number plan-pv-value[^>]*>/)[0]
  assert.match(pvCell('#FFAAAA'), /has-plan-cell-colour" style="--plan-cell-colour:#FFAAAA"/)
  assert.doesNotMatch(pvCell('#FFFFFF'), /has-plan-cell-colour/)
})

test('a slot with no load has no cell colour', () => {
  const loadCell = (load_forecast, load_color) => renderPlanTable(false, { ...plan, rows: [{ ...row, load_forecast, load_color }] }).match(/<td class="plan-number plan-load[^>]*>/)[0]
  assert.match(loadCell(0.4, '#F18261'), /has-plan-cell-colour" style="--plan-cell-colour:#F18261"/)
  assert.equal(loadCell(0, '#FFFFFF'), '<td class="plan-number plan-load">')
})

test('very high carbon is filled more lightly, so its text stays readable', () => {
  const html = carbon_intensity_color => renderPlanTable(false, { ...plan, carbon_enable: true, rows: [{ ...row, carbon_intensity: 460, carbon_intensity_color }] })
  assert.match(html('#8B0000'), /style="--plan-cell-colour:#8B0000;--plan-cell-strength:40%"/)
  assert.match(html('#FF0000'), /style="--plan-cell-colour:#FF0000"/)
})

test('on a wide screen the plan is only as wide as its contents, unless Fit page was chosen', () => {
  const read = path => fs.readFileSync(fileURLToPath(new URL(path, import.meta.url)), 'utf8')
  assert.match(read('../src/components/PlanTable.css'), /@media \(min-width: 1025px\) \{\s*\.plan-table-card:has\(\.plan-table:not\(\.is-page-width\)\) \{\s*width: fit-content;/)
  // PlanPage.css loads later, so a width there would stretch the table again
  assert.doesNotMatch(read('../src/pages/PlanPage.css'), /^\.plan-table \{[^}]*width:/m)
})

test('plan columns are centred except Time and Action, and their editors are not', () => {
  const css = fs.readFileSync(fileURLToPath(new URL('../src/components/PlanTable.css', import.meta.url)), 'utf8')
  assert.match(css, /:is\(thead th, \.plan-row td\):nth-child\(n \+ 3\),[^{]*\{\s*text-align: center;/)
  assert.match(css, /^\.plan-cell-popover \{[^}]*text-align: left;/m)
})

test('a past slot is described by its explanation instead of being disabled', () => {
  const html = renderPlanTable(false, {
    ...plan,
    rows: [
      { ...row, time: '2020-01-01T12:00:00Z', reasons: [{ code: 'status_warning', params: { warnings: 'Error: Inverter offline' } }] },
      { ...row, time: '2020-01-01T12:30:00Z' },
      { ...row, time: '2099-01-01T12:00:00Z' }
    ]
  })
  // The past slot promises no popup (wide screens open none) and is described by its tooltip text.
  // Column help buttons in the header are described too, so look in the body.
  const pastButton = html.slice(html.indexOf('<tbody')).match(/<button[^>]*aria-describedby="([^"]+)"[^>]*>/)
  assert.ok(pastButton, 'past slot button is described by its tooltip')
  assert.doesNotMatch(pastButton[0], /aria-haspopup|aria-expanded/)
  assert.match(html, new RegExp(`id="${pastButton[1]}"[^>]*popover="manual" role="tooltip" class="popup plan-action-tooltip"[^>]*>[^<]*Error: Inverter offline`))
  // A later slot's box is a group of ordinary buttons, so it must not promise a menu's arrow keys
  assert.doesNotMatch(html.slice(html.indexOf('<tbody')), /aria-haspopup/)
  assert.match(html, /class="plan-action [^>]*aria-expanded="false"/)
  assert.doesNotMatch(html, /aria-disabled="true"[^>]*plan-action|plan-action[^>]*aria-disabled="true"/)
})

test('in the sheet layout a past slot opens a dialog, and the layout query matches the CSS', () => {
  const pastPlan = { ...plan, rows: [{ ...row, time: '2020-01-01T12:00:00Z' }, { ...row, time: '2020-01-01T12:30:00Z' }, { ...row, time: '2099-01-01T12:00:00Z' }] }
  const window = { matchMedia: query => ({ matches: query === '(max-width: 700px)', addEventListener() {}, removeEventListener() {} }) }
  const sheetHtml = renderPlanTable(false, pastPlan, { window })
  const pastButton = sheetHtml.slice(sheetHtml.indexOf('<tbody')).match(/<button[^>]*aria-describedby="[^"]+"[^>]*>/)
  assert.ok(pastButton, 'past slot button is described by its tooltip')
  assert.match(pastButton[0], /aria-haspopup="dialog"/)
  assert.match(pastButton[0], /aria-expanded="false"/)

  // The component's sheet-layout query must be the one under which the CSS hides the tooltip.
  const { PHONE_QUERY: query } = loadTypeScriptModule(planUtilityPath)
  assert.equal(query, '(max-width: 700px)')
  const css = fs.readFileSync(fileURLToPath(new URL('../src/components/PlanTable.css', import.meta.url)), 'utf8')
  const sheetBlock = css.split(`@media ${query} {`).slice(1).find(block => /\.plan-action-tooltip \{\s*display: none;/.test(block.split(/\n\}/)[0]))
  assert.ok(sheetBlock, 'PlanTable.css hides the tooltip under the same query')
})

test('action explanations let the pointer reach the row underneath', () => {
  const html = renderPlanTable(false, plan)
  assert.match(html, /class="popup plan-action-tooltip"[^>]*data-passive="true"/)
  const css = fs.readFileSync(new URL('../src/components/Popup.css', import.meta.url), 'utf8')
  assert.match(css, /\.popup\[data-passive="true"\]\s*\{[^}]*pointer-events: none;/)
})

test('a past slot click opens its explanation only where the tooltip cannot show it', () => {
  const opens = loadTypeScriptModule(planUtilityPath).pastSlotClickOpensExplanation
  assert.equal(opens(false, 'mouse', 1), false, 'a mouse click on a wide screen keeps the hover tooltip only')
  assert.equal(opens(false, 'touch', 0), false, 'a keyboard press after an earlier tap opens nothing')
  assert.equal(opens(false, '', 1), false)
  assert.equal(opens(false, 'touch', 1), true, 'a finger tap at any width')
  assert.equal(opens(false, 'pen', 1), true, 'a pen tap at any width')
  assert.equal(opens(true, 'mouse', 1), true, 'any click in the sheet layout')
  assert.equal(opens(true, '', 0), true)

  // Devices that cannot hover hide the tooltip, so iOS delivers the first tap as a click.
  const css = fs.readFileSync(fileURLToPath(new URL('../src/components/PlanTable.css', import.meta.url)), 'utf8')
  assert.match(css, /@media \(hover: none\) \{\s*\.plan-action-tooltip \{\s*display: none;/)
})

test('SOC cells use the theme battery colours and the UI Settings boundaries', () => {
  const socCell = html => html.match(/<td class="plan-number plan-soc has-plan-cell-colour" style="--plan-cell-colour:([^"]+)">/)?.[1]
  const rowAt = soc => ({ ...plan, rows: [{ ...row, soc_percent: soc }] })
  assert.equal(socCell(renderPlanTable(false, rowAt(60))), 'var(--color-battery-high)')
  assert.equal(socCell(renderPlanTable(false, rowAt(50))), 'var(--color-battery-medium)')
  assert.equal(socCell(renderPlanTable(false, rowAt(20))), 'var(--color-battery-low)')

  const PlanTable = loadPlanTable().default
  const custom = renderToStaticMarkup(React.createElement(PlanTable, { plan: rowAt(60), overrides, debugEnabled: false, onOverrideSubmitted() {}, socBoundaries: { low: 30, medium: 70 } }))
  assert.equal(socCell(custom), 'var(--color-battery-medium)')
})

test('the plan column headers stay in view while the page scrolls, or the box when the table is too wide (#6862)', () => {
  const read = path => fs.readFileSync(fileURLToPath(new URL(path, import.meta.url)), 'utf8')
  const css = read('../src/components/PlanTable.css')
  const block = selector => css.match(new RegExp(`^${selector.replaceAll('.', '\\.')} \\{([^}]*)\\}`, 'm'))?.[1] ?? assert.fail(selector)
  // Any overflow but visible on these would make the headers stick to a box that never scrolls
  assert.doesNotMatch(block('.plan-table-card'), /overflow/)
  assert.doesNotMatch(block('.plan-table-scroll'), /overflow|max-height/)
  assert.doesNotMatch(read('../src/pages/ComparePage.css').match(/\.compare-plans details \{ min-width[^}]*\}/)[0], /overflow/)
  assert.match(block('.plan-table thead th'), /position: sticky;[^}]*top: calc\(\(100dvh - var\(--page-height\)\)/)
  assert.match(block('.plan-table-scroll.is-wide'), /max-height:[^}]*overflow: auto;/)
  assert.match(block('.plan-table-scroll.is-wide thead th'), /top: 0;/)
})

/** Call PlanTable with real hooks and stand-ins for the page; returns its tree and the callbacks it registered. */
function mountPlanTable(globals = {}) {
  const hooks = fakeHooks()
  const react = { ...React, ...hooks.react }
  const observers = []
  const target = { addEventListener() {}, removeEventListener() {} }
  const { default: PlanTable } = loadTs(new URL('../src/components/PlanTable.tsx', import.meta.url), {
    mocks: { react },
    document: target, window: target,
    ResizeObserver: class { constructor(callback) { observers.push(callback) } observe() {} disconnect() {} },
    ...globals
  })
  const rows = [{ ...row, time: '2099-01-01T23:30:00Z' }, { ...row, time: '2099-01-02T00:00:00Z' }]
  const render = () => {
    hooks.begin()
    return PlanTable({ plan: { ...plan, rows, timezone: 'UTC' }, overrides, debugEnabled: false, onOverrideSubmitted() {} })
  }
  return { hooks, react, observers, render, tree: render() }
}

test('only a table wider than its box gets a scroll box, and loses it once it fits (#7047)', () => {
  const { hooks, observers, tree } = mountPlanTable()
  const classes = new Set()
  const scroll = { offsetWidth: 800, classList: { toggle: (name, on) => on ? classes.add(name) : classes.delete(name) } }
  const table = { offsetWidth: 900, style: { removeProperty() {} } }
  nodes(tree).find(node => node.props?.className === 'plan-table-scroll').props.ref.current = scroll
  nodes(tree).find(node => node.type === 'table').props.ref.current = table
  hooks.flush()
  assert.deepEqual([...classes], ['is-wide'])
  scroll.offsetWidth = 900
  observers.forEach(callback => callback())
  assert.deepEqual([...classes], [])
  table.offsetWidth = 901
  observers.forEach(callback => callback())
  assert.deepEqual([...classes], ['is-wide'])
})

test('on a phone the edited row stays just below the editor, even when an error makes it taller (#7044)', () => {
  const target = { addEventListener() {}, removeEventListener() {} }
  const { hooks, observers, render, tree } = mountPlanTable({ window: { ...target, matchMedia: query => ({ ...target, matches: query === '(max-width: 700px)' }) } })
  let bottom = 213, placed = 0
  const editedRow = { style: {}, scrollIntoView() { placed++ } }
  const editor = { getBoundingClientRect: () => ({ bottom }), closest: () => editedRow }
  nodes(tree).find(node => node.type === 'table').props.ref.current = { style: { removeProperty() {} }, querySelector: () => editor }
  hooks.flush()
  assert.equal(placed, 0)
  nodes(tree).find(node => node.type?.name === 'LoadCell').props.onToggle()
  render()
  hooks.flush()
  assert.equal(placed, 1)
  assert.match(editedRow.style.scrollMarginTop, /^calc\(213px/)
  bottom = 254
  observers.forEach(callback => callback())
  assert.equal(placed, 2)
  assert.match(editedRow.style.scrollMarginTop, /^calc\(254px/)
})

test('a slot reached by keyboard scrolls clear of the column names', () => {
  const css = fs.readFileSync(fileURLToPath(new URL('../src/components/PlanTable.css', import.meta.url)), 'utf8')
  assert.match(css, /\.plan-action,\s*\.plan-rate-button,\s*\.plan-load-button,\s*\.plan-target-button \{[^}]*scroll-margin-top: calc\(\(100dvh - var\(--page-height\)\)/)
})

test('the phone heading follows the day in view, both ways', () => {
  const listeners = {}
  const { react, tree } = mountPlanTable({ window: { addEventListener: (name, listener) => { listeners[name] = listener }, removeEventListener() {} } })
  const { type: DayInView, props } = nodes(tree).find(node => node.type?.name === 'DayInView')
  const hooks = fakeHooks()
  Object.assign(react, hooks.react)
  let scrolled = 0, visible = true
  // The heading's bottom edge is at 50, the day rows start at 100 and 500
  const days = [['Thu', 100], ['Fri', 500]].map(([day, top]) => ({ dataset: { day }, getBoundingClientRect: () => ({ top: top - scrolled }) }))
  const heading = { getBoundingClientRect: () => ({ bottom: 50 }), closest: () => ({ querySelectorAll: () => days }) }
  const label = { closest: () => heading, getClientRects: () => visible ? [{}] : [] }
  const render = () => { hooks.begin(); const span = DayInView(props); span.props.ref.current = label; hooks.flush(); return text(span) }
  const at = position => { scrolled = position; listeners.scroll(); return render() }
  assert.equal(render(), 'Thu')
  assert.equal(at(449), 'Thu')
  assert.equal(at(451), 'Fri')
  assert.equal(at(200), 'Thu')
  // Not worked out while the heading is hidden, as on a desktop
  visible = false
  assert.equal(at(451), 'Thu')
})

test('on a phone the value editor sits at the top of the screen, where the keyboard cannot cover it (#7044)', () => {
  const css = fs.readFileSync(fileURLToPath(new URL('../src/components/PlanTable.css', import.meta.url)), 'utf8')
  const editor = css.match(/^  \.plan-cell-popover \{([^}]*)\}/m)[1]
  assert.match(editor, /position: fixed;\s*inset: calc\(100dvh - var\(--page-height\)\) 0 auto;/)
  // iOS scrolls to where the input is when it takes focus, which would be off screen
  assert.doesNotMatch(editor, /animation:/)
})

test('Fit to width does not widen the table for its touch targets, which would shrink the text (#7044)', () => {
  const css = fs.readFileSync(fileURLToPath(new URL('../src/components/PlanTable.css', import.meta.url)), 'utf8')
  const width = css.match(/\.plan-table\.is-fit :is\(\.plan-action, [^{]*\) \{[^}]*min-width: (\d+)px/)?.[1]
  assert.ok(width && Number(width) <= 44)
})

test('phones and tablets use Fit to width unless Scroll was chosen, and rows are Comfortable unless Compact was', () => {
  const classes = (small, stored = {}) => renderPlanTable(false, plan, {
    window: { matchMedia: query => ({ matches: small && query === '(max-width: 1024px)', addEventListener() {}, removeEventListener() {} }) },
    localStorage: { getItem: key => stored[key] ?? null, setItem() {} },
  }).match(/class="(plan-table [^"]*)"/)[1].split(' ').filter(name => ['is-fit', 'is-compact', 'is-page-width'].includes(name))
  assert.deepEqual(classes(true), ['is-fit'])
  assert.deepEqual(classes(false), [])
  assert.deepEqual(classes(true, { 'predbat-plan-phone-layout': 'scroll' }), [])
  assert.deepEqual(classes(true, { 'predbat-plan-phone-layout': 'compact' }), ['is-fit'], 'the old Compact layout is gone')
  assert.deepEqual(classes(false, { 'predbat-plan-row-height': 'compact' }), ['is-compact'])
  assert.deepEqual(classes(false, { 'predbat-plan-table-width': 'page' }), ['is-page-width'])
})

test('Cards name each value on a small screen and are never shrunk to fit', () => {
  const render = (small, shown = plan) => renderPlanTable(false, shown, {
    window: { matchMedia: query => ({ matches: small && query === '(max-width: 1024px)', addEventListener() {}, removeEventListener() {} }) },
    localStorage: { getItem: key => ({ 'predbat-plan-view': 'cards', 'predbat-plan-columns': '{"export":false}' })[key] ?? null, setItem() {} },
  })
  const small = render(true)
  assert.match(small, /class="plan-table is-cards/)
  assert.match(small, /is-filled-actions/, 'the action fills the left side')
  assert.match(small, /<td><span class="plan-card-time">\d\d:\d\d<\/span><div class="plan-action-control"/, 'the time centres with its action')
  assert.doesNotMatch(small, /is-fit/)
  const labels = [...small.matchAll(/\.plan-row > :nth-child\((\d+)\)::before \{ content: (?:"|&quot;)(.*?)(?:"|&quot;)/g)].map(match => [Number(match[1]), match[2]])
  assert.deepEqual(labels.slice(0, 4), [[3, 'Import c'], [4, 'Export c'], [5, 'PV'], [6, 'Load']], 'prices have their unit in the label')
  assert.match(small, /content: (?:"|&quot;)Import c(?:"|&quot;) \/ (?:"|&quot;)Import(?:"|&quot;);/, 'screen readers get the unit with the value only')
  assert.match(small, /display: none !important/, 'a hidden column stays hidden, although cards lay out their cells')
  assert.doesNotMatch(render(false), /plan-card-time/)
  const now = { ...plan, rows: [{ ...plan.rows[0], time: new Date().toISOString() }] }
  assert.match(render(true, now), /class="plan-card-time">\d\d:\d\d<span class="plan-now-label">Now</, 'the current slot says so')
  assert.doesNotMatch(render(false), /::before/, 'a wide screen keeps the column names above')
})

test('a phone card puts Import above Export, PV above Load, SOC above Target and Cost above Total', () => {
  const places = (stored, shown = plan) => {
    const html = renderPlanTable(false, shown, {
      window: { matchMedia: () => ({ matches: true, addEventListener() {}, removeEventListener() {} }) },
      localStorage: { getItem: key => ({ 'predbat-plan-view': 'cards', ...stored })[key] ?? null, setItem() {} },
    })
    const names = Object.fromEntries([...html.matchAll(/\.plan-row > :nth-child\((\d+)\)::before \{ content: (?:"|&quot;)(.*?)(?:"|&quot;)/g)].map(match => [match[1], match[2]]))
    return Object.fromEntries([...html.matchAll(/\.plan-row > :nth-child\((\d+)\)[^{}]*\{ grid-area: (\d+ \/ \d+)/g)].map(match => [names[match[1]], match[2]]))
  }
  assert.deepEqual(places({}), { 'Import c': '1 / 2', 'Export c': '2 / 2', PV: '1 / 3', Load: '2 / 3', SOC: '1 / 4', Target: '2 / 4', 'Cost c': '1 / 5', 'Total €': '2 / 5' })
  const extra = places({ 'predbat-plan-columns': '{"car":true,"co2":true,"co2-total":true}' }, { ...plan, num_cars: 1, carbon_enable: true })
  assert.deepEqual([extra.Car, extra['CO₂ g'], extra['CO₂ kg']], ['3 / 2', '3 / 4', '4 / 2'], 'other values follow in lines of two')
  assert.deepEqual(places({ 'predbat-plan-columns': '{"pv":false}' }).Load, '1 / 3', 'a value whose partner is hidden moves up')
})

test('Fit to width zooms the table into its scroll box, correcting text that shrinks less than the zoom', () => {
  const { fitTableToWidth } = loadTypeScriptModule(planUtilityPath)
  // A fake table 500px wide whose text, like Safari's, shrinks 3px less than the zoom asks for
  const fake = (naturalWidth, clientWidth, slack) => {
    const props = {}
    const table = { style: { zoom: '', setProperty: (name, value) => { props[name] = value } }, get offsetWidth() { return naturalWidth * Number(this.style.zoom || 1) } }
    const scroll = { clientWidth, get scrollWidth() { const zoom = Number(table.style.zoom || 1); return Math.max(clientWidth, Math.ceil(naturalWidth * zoom + (zoom < 1 ? slack : 0))) } }
    return { table, scroll, props }
  }

  const wide = fake(500, 364, 3)
  const zoom = fitTableToWidth(wide.scroll, wide.table)
  assert.ok(zoom < 364 / 500, 'the zoom is corrected below the first guess')
  assert.equal(wide.scroll.scrollWidth, 364, 'nothing overflows after the correction')
  assert.equal(wide.table.style.zoom, String(zoom))
  assert.equal(wide.props['--plan-fit-zoom'], String(zoom), 'pop-ups get the zoom to undo')

  const narrow = fake(300, 364, 3)
  assert.equal(fitTableToWidth(narrow.scroll, narrow.table), 1, 'a table that already fits is never enlarged')
})

test('two fingers enlarge a fitted plan, and a refresh keeps it enlarged until they pinch back in (#7044)', () => {
  const visualViewport = { scale: 1 }
  const { pinchToZoom } = loadTs(planUtilityPath, { window: { visualViewport, scrollBy() {} } })
  const classes = new Set()
  const listeners = {}
  // A table 800px wide in a 400px box, so it is fitted at 0.5
  const table = { style: { zoom: '', setProperty() {} }, get offsetWidth() { return 800 * Number(this.style.zoom) }, getBoundingClientRect: () => ({ left: 0, top: 0 }) }
  const scroll = {
    clientWidth: 400, scrollWidth: 400, scrollLeft: 0, scrollTop: 0, scrollBy() {}, scrollIntoView() {},
    classList: { contains: name => classes.has(name), toggle: (name, on) => (on ? classes.add(name) : classes.delete(name), on) },
    addEventListener: (type, listener) => { listeners[type] = listener },
    removeEventListener: type => { delete listeners[type] },
  }
  const pinch = { current: 1 }
  let prevented = 0, saved = 0
  const { fit, stop } = pinchToZoom(scroll, table, pinch, () => { saved++ })
  const touch = (type, ...xs) => listeners[type]({ touches: xs.map(clientX => ({ clientX, clientY: 0 })), cancelable: true, preventDefault() { prevented++ } })
  const zoom = () => Number(table.style.zoom)
  fit()
  assert.equal(zoom(), 0.5)

  touch('touchstart', 100)
  touch('touchmove', 150)
  assert.equal(prevented, 0, 'one finger still scrolls')
  assert.equal(zoom(), 0.5)

  touch('touchstart', 100, 200)
  touch('touchmove', 50, 250)
  assert.equal(zoom(), 1)
  assert.equal(prevented, 1, 'the browser does not zoom or scroll as well')
  assert.ok(classes.has('is-wide'), 'an enlarged table can be scrolled sideways')
  fit()
  assert.equal(zoom(), 1, 'a refreshed plan stays enlarged')
  touch('touchmove', 0, 1000)
  assert.equal(zoom(), 2, 'there is a largest size')
  touch('touchend')
  touch('touchend')
  assert.equal(saved, 1, 'the size is saved once, when the fingers lift')

  touch('touchstart', 0, 400)
  touch('touchmove', 100, 110)
  assert.equal(zoom(), 0.5, 'never smaller than fitted')
  assert.ok(!classes.has('is-wide'))

  visualViewport.scale = 2
  touch('touchstart', 100, 200)
  touch('touchmove', 50, 250)
  assert.equal(zoom(), 0.5, 'a page the browser has zoomed itself is left to the browser')
  stop()
  assert.deepEqual(Object.keys(listeners), [])
})

test('a predicted rate tells keyboard and screen-reader users, as its icon cannot take focus', () => {
  const html = renderPlanTable(false, { ...plan, rows: [{ ...row, import_rate_adjust_type: 'future' }] })
  const button = html.match(/<button[^>]*aria-label="import rate [^"]*, predicted rate"[^>]*>/)
  assert.ok(button, 'the import rate button says the rate is predicted')
  const describedBy = button[0].match(/aria-describedby="([^"]+)"/)?.[1]
  assert.match(html, new RegExp(`id="${describedBy}"[^>]*role="tooltip"[^>]*>Predicted rate: Predbat is using Nord Pool data`))
  assert.doesNotMatch(renderPlanTable(false), /, predicted rate"/)
})

function renderRateRow(fields, selectedOverrides = overrides) {
  const PlanTable = loadPlanTable().default

  return renderToStaticMarkup(
    React.createElement(PlanTable, {
      plan: { ...plan, rows: [{ ...row, ...fields }] },
      overrides: selectedOverrides,
      debugEnabled: false,
      onOverrideSubmitted() {}
    })
  )
}

test('a published rate carries no rate source marker', () => {
  const html = renderRateRow({})

  assert.doesNotMatch(html, /plan-rate-value is-/)
  assert.doesNotMatch(html, /plan-rate-source/)
  assert.match(html, /aria-label="import rate 10\.00c per kWh"/)
})

test('a rate copied from the day before is italic with a question mark', () => {
  const html = renderRateRow({ import_rate_adjust_type: 'copy' })

  assert.match(html, /class="plan-colour-value plan-rate-value is-estimated">10\.00c</)
  assert.match(html, /class="plan-rate-source is-estimated plan-tooltip-trigger"[^>]*aria-hidden="true"[^>]*>\?</)
  assert.match(html, /aria-label="import rate 10\.00c per kWh, estimated rate"/)
  assert.match(html, /estimated from earlier rates, normally the same time the day before/)
})

test('an offset estimate is italic with a question mark and its own label', () => {
  const html = renderRateRow({ export_rate_adjust_type: 'offset' })

  assert.match(html, /class="plan-colour-value plan-rate-value is-estimated">5\.00c</)
  assert.match(html, /class="plan-rate-source is-estimated plan-tooltip-trigger"[^>]*>\?</)
  assert.match(html, /aria-label="export rate 5\.00c per kWh, estimated rate with offset"/)
  assert.match(html, /plus the future rate offset/)
})

test('a Nord Pool prediction is italic with its icon and no text marker', () => {
  const html = renderRateRow({ import_rate_adjust_type: 'future' })

  assert.match(html, /class="plan-colour-value plan-rate-value is-estimated">10\.00c</)
  assert.match(html, /data-icon="nord-pool"/)
  assert.match(html, /aria-label="import rate 10\.00c per kWh, predicted rate"/)
  assert.doesNotMatch(html, /plan-rate-source/)
})

test('an unknown adjust type falls back to the estimate marker', () => {
  const html = renderRateRow({ import_rate_adjust_type: 'something_new' })

  assert.match(html, /class="plan-colour-value plan-rate-value is-estimated">10\.00c</)
  assert.match(html, /class="plan-rate-source is-estimated plan-tooltip-trigger"[^>]*>\?</)
  assert.match(html, /aria-label="import rate 10\.00c per kWh, estimated rate"/)
})

test('configured overrides and increments are upright with their own markers', () => {
  const userHtml = renderRateRow({ import_rate_adjust_type: 'user' })

  assert.match(userHtml, /class="plan-colour-value plan-rate-value is-adjusted">10\.00c</)
  assert.match(userHtml, /class="plan-rate-source is-adjusted plan-tooltip-trigger"[^>]*>=</)
  assert.match(userHtml, /aria-label="import rate 10\.00c per kWh, rate override"/)

  const incrementHtml = renderRateRow({ export_rate_adjust_type: 'increment' })

  assert.match(incrementHtml, /class="plan-rate-source is-adjusted plan-tooltip-trigger"[^>]*>±</)
  assert.match(incrementHtml, /aria-label="export rate 5\.00c per kWh, rate increment"/)
})

test('manual and saving-session tags add no marker; the manual dot follows the live override list', () => {
  const staleHtml = renderRateRow({ import_rate_adjust_type: 'manual' })

  assert.doesNotMatch(staleHtml, /plan-rate-value is-/)
  assert.doesNotMatch(staleHtml, /plan-rate-source/)
  assert.doesNotMatch(staleHtml, /plan-rate-manual-dot/)

  const liveHtml = renderRateRow({ import_rate_adjust_type: 'manual' }, { ...overrides, manual_import_rates: [{ minutes: 720, rate: 10 }] })

  assert.match(liveHtml, /plan-rate-manual-dot/)
  assert.match(liveHtml, /manually overridden/)

  const savingHtml = renderRateRow({ import_rate_adjust_type: 'saving' })

  assert.doesNotMatch(savingHtml, /plan-rate-value is-/)
  assert.doesNotMatch(savingHtml, /plan-rate-source/)
})

test('history billing adds Billed and Diff columns with the classic markers', () => {
  const billedRow = (overrides) => ({ ...row, time: '2020-01-01T12:00:00Z', billed: null, billed_buckets: null, billing_diff: null, billing_pending_export: false, billing_event: null, billing_credit: null, billing_axle: null, billing_saving: null, billing_saving_value: null, ...overrides })
  const html = renderPlanTable(false, {
    ...plan,
    rows: [
      billedRow({ billed: 0.15, billed_buckets: { Day: { kwh: 0.5, cost: 0.15 } }, billing_diff: 0.03 }),
      billedRow({ billed: 0.1, billing_diff: -0.02, billing_credit: 'pending' }),
      billedRow({ billed: 0.2, billing_pending_export: true }),
      billedRow({ billed: 0.05, billing_diff: 0.001, billing_axle: 0.4, billing_saving: 120, billing_saving_value: 0.96, billing_event: 'Free electricity' }),
      billedRow({})
    ]
  })
  assert.match(html, /plan-column-label">Billed</)
  assert.match(html, /plan-column-label">Diff</)
  const billed = [...html.matchAll(/<td class="plan-number plan-billed(?: has-billing-event)?"[^>]*>(.*?)<\/td>/g)].map(match => match[1].replace(/<[^>]+>/g, ''))
  assert.equal(billed.length, 5)
  assert.match(billed[0], /^15c$/)
  assert.match(html, /title="Day: 0.5 kWh 15c"/)
  assert.match(billed[1], /\*.*not posted yet/)
  assert.match(billed[2], /import, export not billed yet/)
  assert.match(billed[3], /†.*40c estimated.*§.*about 120 points \(worth about 96c\).*\(Free electricity\)/)
  assert.equal(billed[4], '—')
  assert.match(html, /plan-billed has-billing-event/)
  const diffs = [...html.matchAll(/<td class="plan-number plan-billed-diff([^"]*)">(.*?)<\/td>/g)].map(match => [match[1].trim(), match[2].replace(/<!-- -->/g, '')])
  assert.deepEqual(diffs, [['is-more', '+3c'], ['is-less', '-2c'], ['', '—'], ['', '0c'], ['', '—']])
  // The totals row gains a cell per billing column, so it still lines up
  const totals = html.match(/<tr class="plan-totals-row">(.*?)<\/tr>/)[1]
  assert.equal([...totals.matchAll(/<td/g)].length, 9)
})

test('plans without billing keep the table unchanged', () => {
  const html = renderPlanTable(false)
  assert.doesNotMatch(html, /plan-billed|>Billed<|>Diff</)
  assert.equal([...html.match(/<tr class="plan-totals-row">(.*?)<\/tr>/)[1].matchAll(/<td/g)].length, 7)
})

test('a smart-charge dispatch marks the import rate, unless the rate already has a marker (#5567)', () => {
  const render = extra => renderPlanTable(false, { ...plan, rows: [{ ...row, import_rate_adjust_type: undefined, export_rate_adjust_type: undefined, ...extra }] })
  assert.equal([...render({ import_rate_dispatch: true }).matchAll(/plan-rate-source is-adjusted plan-tooltip-trigger"[^>]*>D</g)].length, 1)
  assert.doesNotMatch(render({}), /plan-rate-source/)
  assert.doesNotMatch(render({ import_rate_dispatch: true, import_rate_adjust_type: 'user' }), />D</)
})

test('slow charge and export slots carry the snail (#5352)', () => {
  const render = extra => renderPlanTable(false, { ...plan, rows: [{ ...row, ...extra }] })
  assert.match(render({ state: 'Exp', state_text: 'Exp&searr;&#x1F40C;' }), /aria-label="Slow: less than full power"><svg data-icon="snail"/)
  assert.match(render({ state: 'Chrg', state_text: 'Chrg&nearr;&#x1F40C;' }), /aria-label="Slow: less than full power"><svg data-icon="snail"/)
  assert.doesNotMatch(render({ state: 'Exp', state_text: 'Exp&searr;' }), /Slow: less than full power/)
})

test('the units under the table on phones follow the Visible columns choices', () => {
  const window = { matchMedia: () => ({ matches: true, addEventListener() {}, removeEventListener() {} }) }
  const units = choices => {
    const stored = { 'predbat-plan-columns': JSON.stringify(choices) }
    const html = renderPlanTable(false, { ...plan, rows: [{ ...row, battery_power: -2.6, grid_power: 3.15 }] }, { window, localStorage: { getItem: key => stored[key] ?? null, setItem() {} } })
    return html.match(/<p class="plan-units">(.*?)<\/p>/)[1].replace(/<\/strong>/g, '; ').replace(/<[^>]+>/g, '')
  }
  assert.equal(units({ pv: true, 'battery-power': true, 'grid-power': true }), 'Import, Export: c/kWh; PV, Load: kWh; Battery, Grid: kW; Target, SOC: %; Cost: c; Total: €; ')
  assert.equal(units({ export: false, pv: false, cost: false, 'grid-power': true }), 'Import: c/kWh; Load: kWh; Grid: kW; Target, SOC: %; Total: €; ', 'a unit with no columns is left out')
})

test('the Detailed Plan hides the columns unticked on the Theme & UI page (#6715)', () => {
  const stored = choices => ({ getItem: key => (key === 'predbat-plan-columns' ? choices : null), setItem() {} })
  const powered = { ...plan, rows: [{ ...row, battery_power: -2.6, grid_power: 3.15 }] }
  const render = (choices, extra) => {
    const html = renderPlanTable(false, powered, { localStorage: stored(choices), ...extra })
    const headings = [...html.match(/<thead>(.*?)<\/thead>/s)[1].matchAll(/<th[ >]/g)].length
    const hidden = [...html.matchAll(/:is\(thead, tbody\) > tr > :nth-child\((\d+)\)/g)].map(match => Number(match[1]))
    assert.equal([...html.match(/<colgroup>(.*?)<\/colgroup>/)[1].matchAll(/<col/g)].length, headings - hidden.length)
    return { html, hidden, totals: [...html.matchAll(/> tfoot > tr > :nth-child\((-?\d+)\)/g)].map(match => Number(match[1])) }
  }
  // Time, Action, Import, Export, PV, Load, Battery kW, Grid kW, Target, SOC, Cost, Total. The power columns are off by default
  for (const choices of [null, 'not json', '[]', '{"pv":"no"}']) assert.deepEqual(render(choices).hidden, [7, 8])
  const shown = render('{"battery-power":true,"grid-power":true}')
  assert.deepEqual(shown.hidden, [])
  assert.match(shown.html, /<td class="plan-number">-2\.60<\/td><td class="plan-number">3\.15<\/td>/)
  // The totals row's first cell covers Time to Export, so it narrows rather than disappears
  const hidden = render('{"export":false,"pv":false,"cost":false,"load":false}')
  assert.deepEqual(hidden.hidden, [4, 5, 7, 8, 11], 'an always-on column cannot be hidden')
  assert.deepEqual(hidden.totals, [2, 4, 5, 8])
  assert.match(shown.html, /data-plan-table="([^"]+)"/)
  // Phones start without PV, but a saved choice wins
  const phone = { matchMedia: () => ({ matches: true, addEventListener() {}, removeEventListener() {} }) }
  assert.deepEqual(render(null, { window: phone }).hidden, [5, 7, 8])
  assert.deepEqual(render('{"pv":true}', { window: phone }).hidden, [7, 8])
  // Billed stays, but the debug columns and Diff would only shrink the text
  const units = localStorage => renderPlanTable(true, { ...plan, rows: [{ ...row, billed: 0.1, billing_diff: 0 }] }, { window: phone, localStorage }).match(/<p class="plan-units">[^]*?<\/p>/)[0]
  assert.match(units(stored(null)), /Cost, Billed: /)
  assert.doesNotMatch(units(stored(null)), /Clip|XLoad|Diff/)
  // Scroll keeps the text at full size, so it has room for them
  assert.match(units({ getItem: key => key === 'predbat-plan-phone-layout' ? 'scroll' : null, setItem() {} }), /Clip[^]*Cost, Billed, Diff: /)
})
