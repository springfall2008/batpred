import assert from 'node:assert/strict'
import { createRequire } from 'node:module'
import { readFileSync } from 'node:fs'
import test from 'node:test'
import vm from 'node:vm'
import ts from 'typescript'

const require = createRequire(import.meta.url)
const source = readFileSync(new URL('../src/components/PlanVisual.tsx', import.meta.url), 'utf8')
const currencySource = readFileSync(new URL('../src/utils/currency.ts', import.meta.url), 'utf8')
const planSource = readFileSync(new URL('../src/utils/plan.ts', import.meta.url), 'utf8')
const planTimeSource = readFileSync(new URL('../src/utils/planTime.ts', import.meta.url), 'utf8')
const iconSource = readFileSync(new URL('../src/components/planActionIcon.tsx', import.meta.url), 'utf8')

function compile(value) {
  return ts.transpileModule(value, { compilerOptions: { jsx: ts.JsxEmit.ReactJSX, module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2023 } }).outputText
}

const currencyModule = { exports: {} }
vm.runInNewContext(compile(currencySource), { module: currencyModule, exports: currencyModule.exports })

const planModule = { exports: {} }
vm.runInNewContext(compile(planSource), { module: planModule, exports: planModule.exports })

const planTimeModule = { exports: {} }
vm.runInNewContext(compile(planTimeSource), { module: planTimeModule, exports: planTimeModule.exports })

const iconModule = { exports: {} }
vm.runInNewContext(compile(iconSource), { module: iconModule, exports: iconModule.exports, require })

const module = { exports: {} }
vm.runInNewContext(compile(source.replace(/function (buildTimelineEvents|buildSocPoints|inferSlotDuration)\(/g, 'export function $1(')), {
  module,
  exports: module.exports,
  require(specifier) {
    if (specifier.endsWith('.css')) return {}
    if (specifier.endsWith('/utils/currency')) return currencyModule.exports
    if (specifier.endsWith('/utils/plan')) return planModule.exports
    if (specifier.endsWith('/utils/planTime')) return planTimeModule.exports
    if (specifier === './planActionIcon') return iconModule.exports
    return require(specifier)
  }
})

test('timeline uses separate date labels and three-hour time ticks', () => {
  const start = new Date(2026, 0, 1, 0, 0).getTime()
  const ticks = module.exports.buildTimeTicks(start, start + 6 * 60 * 60 * 1000)

  assert.equal(ticks.length, 3)
  assert.equal(ticks[0].label, '00:00')
  assert.match(ticks[0].dateLabel, /1 Jan/)
  assert.equal(ticks[1].label, '03:00')
  assert.equal(ticks[1].dateLabel, undefined)
  assert.equal(ticks[2].label, '06:00')
})

test('timeline keeps nearby date labels from overlapping around midnight', () => {
  const start = new Date(2026, 9, 11, 23, 30).getTime()
  const ticks = module.exports.buildTimeTicks(start, start + 6 * 60 * 60 * 1000)
  const dateLabels = ticks.filter((tick) => tick.dateLabel)

  assert.equal(dateLabels.length, 1)
  assert.match(dateLabels[0].dateLabel, /12 Oct/)
})

test('timeline labels use the plan timezone when the browser is elsewhere', () => {
  const previousTimezone = process.env.TZ
  process.env.TZ = 'Europe/Madrid'
  try {
    const start = Date.parse('2026-12-07T22:18:00Z')
    const ticks = module.exports.buildTimeTicks(start, start + 6 * 60 * 60 * 1000, 'Europe/London')
    assert.equal(ticks[0].label, '22:18')
    assert.equal(ticks[1].label, '00:00')
    assert.equal(ticks[1].dateLabel?.includes('8 Dec'), true)
  } finally {
    if (previousTimezone === undefined) delete process.env.TZ
    else process.env.TZ = previousTimezone
  }
})

test('timeline places three-hour ticks correctly across the UK clock change', () => {
  const start = Date.parse('2026-03-29T00:30:00Z')
  const ticks = module.exports.buildTimeTicks(start, start + 4 * 60 * 60 * 1000, 'Europe/London')
  assert.equal(ticks[0].label, '00:30')
  assert.equal(ticks[1].label, '03:00')
  assert.equal(ticks[1].time, Date.parse('2026-03-29T02:00:00Z'))
})

test('timeline stays on the hour across a 30-minute clock change', () => {
  const start = Date.parse('2026-10-03T14:00:00Z')
  const ticks = module.exports.buildTimeTicks(start, start + 6 * 60 * 60 * 1000, 'Australia/Lord_Howe')
  assert.equal(ticks[0].label, '00:30')
  assert.equal(ticks[1].label, '03:00')
  assert.equal(ticks[1].time, Date.parse('2026-10-03T16:00:00Z'))
})

test('timeline shows a repeated midnight once when the clock goes back onto it', () => {
  const start = Date.parse('2026-11-01T02:00:00Z')
  const ticks = module.exports.buildTimeTicks(start, start + 9 * 60 * 60 * 1000, 'America/Havana')
  assert.equal(ticks.slice(1, 4).map((tick) => tick.label).join(' '), '00:00 03:00 06:00')
})

test('timeline drops a landmark too close to the start label to fit', () => {
  const start = new Date(2026, 0, 1, 17, 0).getTime()
  const ticks = module.exports.buildTimeTicks(start, start + 24 * 60 * 60 * 1000, undefined, 2 * 60 * 60 * 1000)

  assert.equal(ticks[0].label, '17:00')
  // 18:00 is only an hour after the start, so the first landmark is 21:00
  assert.equal(ticks[1].label, '21:00')
})

test('SOC hover interpolates the plotted value at the pointer time', () => {
  const points = [{ time: 0, soc: 20 }, { time: 30, soc: 50 }, { time: 60, soc: 40 }]

  assert.equal(module.exports.interpolateSoc(points, 15), 35)
  assert.equal(module.exports.interpolateSoc(points, 45), 45)
  assert.equal(module.exports.interpolateSoc(points, 90), 40)
})

test('timeline splits a continuous charge action around a Power Up session', () => {
  const row = (time, rateEventType) => ({
    time,
    state: 'Chrg',
    state_target: 80,
    soc_percent: 50,
    import_rate: 0,
    export_rate: 12,
    car_charging: 0,
    carbon_change: 0,
    reasons: [],
    import_rate_adjust_type: rateEventType ? 'saving' : undefined,
    rate_event_type: rateEventType
  })

  const events = module.exports.buildTimelineEvents({
    rows: [
      row('2026-10-11T10:30:00+01:00'),
      row('2026-10-11T11:00:00+01:00', 'octopus_power_up'),
      row('2026-10-11T11:30:00+01:00', 'octopus_power_up'),
      row('2026-10-11T12:00:00+01:00')
    ],
    currency_symbols: ['£', 'p'],
    reason_templates: {}
  }, 30 * 60 * 1000)

  assert.equal(events.length, 3)
  assert.equal(events[1].rateEventType, 'octopus_power_up')
  assert.equal(events[1].start.toISOString(), '2026-10-11T10:00:00.000Z')
  assert.equal(events[1].end.toISOString(), '2026-10-11T11:00:00.000Z')
})

test('timeline events total solar generation across their plan slots', () => {
  const row = (time, pv_forecast) => ({
    time,
    state: 'Demand',
    state_target: '',
    soc_percent: 50,
    import_rate: 20,
    export_rate: 12,
    pv_forecast,
    car_charging: 0,
    carbon_change: 0,
    reasons: []
  })

  const events = module.exports.buildTimelineEvents({
    rows: [
      row('2026-10-11T10:30:00+01:00', 0.35),
      row('2026-10-11T11:00:00+01:00', 0.45)
    ],
    currency_symbols: ['£', 'p'],
    reason_templates: {}
  }, 30 * 60 * 1000)

  assert.equal(events[0].solarGeneration, 0.8)
  // A plan from a Predbat that does not publish export_kwh hides the export summary rather than showing zero
  assert.equal(events[0].exportedKwh, null)
})

test('export events total grid export, income and battery cycle cost per slot', () => {
  const row = (time, export_kwh, export_rate, soc_change) => ({
    time,
    state: 'Exp',
    state_target: '43',
    soc_percent: 60,
    soc_change,
    import_rate: 20,
    export_rate,
    export_kwh,
    pv_forecast: 0,
    car_charging: 0,
    carbon_change: 0,
    reasons: []
  })

  const events = module.exports.buildTimelineEvents({
    rows: [
      row('2026-10-11T16:00:00+01:00', 1.5, 20, -1.6),
      row('2026-10-11T16:30:00+01:00', 1.57, 27.5, -1.8)
    ],
    currency_symbols: ['£', 'p'],
    reason_templates: {},
    metric_battery_cycle: 5
  }, 30 * 60 * 1000)

  assert.equal(events[0].action, 'export')
  assert.ok(Math.abs(events[0].exportedKwh - 3.07) < 1e-9)
  // 1.5 x 20p + 1.57 x 27.5p = 73.175p
  assert.ok(Math.abs(events[0].exportIncome - 0.73175) < 1e-9)
  // Wear on the 3.07 kWh exported, not the 3.4 kWh the battery gave up (the rest fed the house),
  // charged going in and coming out: 2 x 3.07 x 5p
  assert.ok(Math.abs(events[0].batteryCycleCost - 0.307) < 1e-9)
})

test('freeze export events charge no battery cycle cost for battery energy that fed the house', () => {
  const row = (time, export_kwh, soc_change) => ({
    time,
    state: 'FrzExp',
    state_target: '60',
    soc_percent: 60,
    soc_change,
    import_rate: 20,
    export_rate: 15,
    export_kwh,
    pv_forecast: 1,
    car_charging: 0,
    carbon_change: 0,
    reasons: []
  })

  const events = module.exports.buildTimelineEvents({
    rows: [
      row('2026-10-11T16:00:00+01:00', 0.8, 0),
      row('2026-10-11T16:30:00+01:00', 0, -0.5)
    ],
    currency_symbols: ['£', 'p'],
    reason_templates: {},
    metric_battery_cycle: 5
  }, 30 * 60 * 1000)

  assert.equal(events[0].action, 'freeze-export')
  assert.ok(Math.abs(events[0].exportedKwh - 0.8) < 1e-9)
  assert.equal(events[0].batteryCycleCost, 0)
})

test('held export events total the solar they export with no battery cycle cost', () => {
  const events = module.exports.buildTimelineEvents({
    rows: [{
      time: '2026-10-11T16:00:00+01:00',
      state: 'HoldExp',
      state_target: '95',
      soc_percent: 60,
      soc_change: -0.3,
      import_rate: 20,
      export_rate: 15,
      export_kwh: 0.4,
      pv_forecast: 1,
      car_charging: 0,
      carbon_change: 0,
      reasons: []
    }],
    currency_symbols: ['£', 'p'],
    reason_templates: {},
    metric_battery_cycle: 5
  }, 30 * 60 * 1000)

  assert.equal(events[0].action, 'hold-export')
  assert.ok(Math.abs(events[0].exportedKwh - 0.4) < 1e-9)
  assert.ok(Math.abs(events[0].exportIncome - 0.06) < 1e-9)
  assert.equal(events[0].batteryCycleCost, 0)
})

test('timeline identifies a demand row held for a charging car', () => {
  const row = (time, reasons = []) => ({
    time,
    state: 'Demand',
    state_target: '',
    soc_percent: 50,
    import_rate: 20,
    export_rate: 12,
    car_charging: 0,
    carbon_change: 0,
    reasons
  })

  const events = module.exports.buildTimelineEvents({
    rows: [
      row('2026-10-11T10:30:00+01:00', [{ code: 'hold_for_car', params: {} }]),
      row('2026-10-11T11:00:00+01:00')
    ],
    currency_symbols: ['£', 'p'],
    reason_templates: {}
  }, 30 * 60 * 1000)

  assert.equal(events[0].action, 'hold-car')
})

test('timeline preserves a car hold before an export within one slot', () => {
  const row = (time, reasons = []) => ({
    time,
    state: 'Exp',
    state_target: '',
    soc_percent: 50,
    import_rate: 20,
    export_rate: 12,
    car_charging: 0,
    carbon_change: 0,
    reasons
  })

  const events = module.exports.buildTimelineEvents({
    rows: [
      row('2026-10-11T10:30:00+01:00', [{ code: 'hold_for_car_before_export', params: { split_time: '10:45' } }]),
      row('2026-10-11T11:00:00+01:00')
    ],
    currency_symbols: ['£', 'p'],
    reason_templates: {}
  }, 30 * 60 * 1000)

  assert.equal(events[0].action, 'hold-car-export')
})

function socPlan(times, states, percentages, finalSoc) {
  return {
    currency_symbols: ['£', 'p'],
    reason_templates: {},
    totals: { soc_percent: finalSoc },
    rows: times.map((time, i) => ({
      time: `2026-12-${time}`,
      state: states[i],
      soc_percent: percentages[i],
      import_rate: 20,
      export_rate: 10,
      reasons: []
    }))
  }
}

test('SOC timeline uses slot starts across midnight and the explicit final SOC', () => {
  const plan = socPlan(
    ['07T23:30:00Z', '08T00:00:00Z', '08T00:30:00Z'],
    ['Chrg', 'Chrg', 'Demand'], [4, 16, 28], 26
  )
  const end = Date.parse('2026-12-08T01:00:00Z')
  const points = module.exports.buildSocPoints(plan, end)
  assert.equal(points.length, 4)
  for (const [index, row] of plan.rows.entries()) {
    assert.equal(points[index].time, Date.parse(row.time))
    assert.equal(points[index].soc, row.soc_percent)
  }
  assert.equal(module.exports.interpolateSoc(points, Date.parse('2026-12-08T00:00:00Z')), 16)
  assert.equal(points.at(-1).time, end)
  assert.equal(points.at(-1).soc, 26)
})

test('event tooltips use SOC at both actual boundaries, including a short first slot', () => {
  const plan = socPlan(
    ['07T23:20:00Z', '07T23:30:00Z', '08T00:00:00Z', '08T00:30:00Z'],
    ['Demand', 'Chrg', 'Chrg', 'Demand'], [5, 4, 16, 28], 0
  )
  const slot = module.exports.inferSlotDuration(plan.rows)
  assert.equal(slot, 30 * 60 * 1000)
  const [first, charge, last] = module.exports.buildTimelineEvents(plan, slot)
  assert.equal(first.end.getTime() - first.start.getTime(), 10 * 60 * 1000)
  assert.equal(first.startSoc, 5)
  assert.equal(first.endSoc, 4)
  assert.equal(charge.startSoc, 4)
  assert.equal(charge.endSoc, 28)
  assert.equal(last.startSoc, 28)
  assert.equal(last.endSoc, 0)
})

test('curtailment periods merge consecutive rows with the same call', () => {
  const row = (time, curtail_export, curtail_solar = 'off') => ({ time, curtail_export, curtail_solar })
  const periods = planModule.exports.getCurtailPeriods([
    row('2026-12-11T11:00:00+11:00', 'filling'),
    row('2026-12-11T11:30:00+11:00', 'block'),
    row('2026-12-11T12:00:00+11:00', 'block'),
    row('2026-12-11T12:30:00+11:00', 'block', 'off_full'),
    row('2026-12-11T13:00:00+11:00', 'off'),
    row('2026-12-11T13:30:00+11:00', 'block')
  ], 30 * 60 * 1000)
  assert.deepEqual(JSON.parse(JSON.stringify(periods.map(period => [period.label, period.start.toISOString(), period.end.toISOString()]))), [
    ['Fill, then curtail', '2026-12-11T00:00:00.000Z', '2026-12-11T00:30:00.000Z'],
    ['Curtail export', '2026-12-11T00:30:00.000Z', '2026-12-11T01:30:00.000Z'],
    ['Solar off', '2026-12-11T01:30:00.000Z', '2026-12-11T02:00:00.000Z'],
    ['Curtail export', '2026-12-11T02:30:00.000Z', '2026-12-11T03:00:00.000Z']
  ])
  assert.match(source, /className="plan-timeline-curtail"/)
})
