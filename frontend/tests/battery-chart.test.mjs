import assert from 'node:assert/strict'
import fs from 'node:fs'
import vm from 'node:vm'
import { test } from 'node:test'
import { fileURLToPath } from 'node:url'

import ts from 'typescript'

const utilityPath = fileURLToPath(new URL('../src/utils/batteryChart.ts', import.meta.url))
const powerUtilityPath = fileURLToPath(new URL('../src/utils/powerChart.ts', import.meta.url))
const costUtilityPath = fileURLToPath(new URL('../src/utils/costChart.ts', import.meta.url))
const currencyUtilityPath = fileURLToPath(new URL('../src/utils/currency.ts', import.meta.url))

function loadBatteryChartUtilities() {
  const source = fs.readFileSync(utilityPath, 'utf8')
  const compiled = ts.transpileModule(source, {
    compilerOptions: {
      module: ts.ModuleKind.CommonJS,
      target: ts.ScriptTarget.ES2023
    }
  }).outputText
  const module = { exports: {} }

  vm.runInNewContext(compiled, {
    module,
    exports: module.exports
  })

  return module.exports
}

function loadPowerChartUtilities() {
  const source = fs.readFileSync(powerUtilityPath, 'utf8')
  const compiled = ts.transpileModule(source, {
    compilerOptions: {
      module: ts.ModuleKind.CommonJS,
      target: ts.ScriptTarget.ES2023
    }
  }).outputText
  const module = { exports: {} }

  vm.runInNewContext(compiled, {
    module,
    exports: module.exports,
    require() {
      return {}
    }
  })

  return module.exports
}

function loadTypeScriptModule(path, require) {
  const source = fs.readFileSync(path, 'utf8')
  const compiled = ts.transpileModule(source, {
    compilerOptions: {
      module: ts.ModuleKind.CommonJS,
      target: ts.ScriptTarget.ES2023
    }
  }).outputText
  const module = { exports: {} }

  vm.runInNewContext(compiled, {
    module,
    exports: module.exports,
    require
  })

  return module.exports
}

function loadCostChartUtilities() {
  const currency = loadTypeScriptModule(currencyUtilityPath)
  return loadTypeScriptModule(costUtilityPath, () => currency)
}

test('battery series conversion sorts points and drops invalid values', () => {
  const { toChartPoints } = loadBatteryChartUtilities()
  const points = toChartPoints({
    '2026-09-18T12:00:00Z': 7.5,
    invalid: 10,
    '2026-09-18T10:00:00Z': 6.25
  })

  assert.deepEqual(Array.from(points, (point) => point.y), [6.25, 7.5])
})

test('plan action lookup returns the action in force at the tooltip time', () => {
  const { actionAtTime } = loadBatteryChartUtilities()
  const rows = [
    { time: '2026-09-18T10:00:00Z', state: 'Demand' },
    { time: '2026-09-18T10:30:00Z', state: 'Charge' },
    { time: '2026-09-18T11:00:00Z', state: 'Demand' }
  ]

  assert.equal(actionAtTime(rows, Date.parse('2026-09-18T10:45:00Z')), 'Charge')
  assert.equal(actionAtTime(rows, Date.parse('2026-09-18T09:45:00Z')), null)
})

test('compact Predbat plan actions are expanded for display', () => {
  const { formatPlanAction } = loadBatteryChartUtilities()

  assert.equal(formatPlanAction('Chrg'), 'Charge')
  assert.equal(formatPlanAction('HoldChrg'), 'Hold Charge')
  assert.equal(formatPlanAction('FrzExp'), 'Freeze Export')
  assert.equal(formatPlanAction('Demand'), 'Demand')
})

test('comparison data helpers identify real charge targets and the prediction end', () => {
  const { getChartWindow, hasSeriesData, predictionEndTime } = loadBatteryChartUtilities()
  const window = getChartWindow('2026-09-18T12:00:00Z', 12)
  const noChargeWindow = {
    '2026-09-18T12:00:00Z': 0,
    '2026-09-18T18:00:00Z': 0
  }
  const chargeWindow = {
    ...noChargeWindow,
    '2026-09-18T14:00:00Z': 8.5
  }
  const predictionWindow = {
    '2026-09-18T12:00:00Z': 0,
    '2026-09-18T20:00:00Z': 10
  }

  assert.equal(hasSeriesData(noChargeWindow, window, true), false)
  assert.equal(hasSeriesData(chargeWindow, window, true), true)
  assert.equal(predictionEndTime(predictionWindow), Date.parse('2026-09-18T20:00:00Z'))
})

test('cumulative iBoost energy is converted to interval power', () => {
  const { cumulativeEnergyToPower, getPowerChartWindow, gridPowerPeaks } = loadPowerChartUtilities()
  const points = cumulativeEnergyToPower({
    '2026-09-18T12:00:00Z': 0,
    '2026-09-18T12:30:00Z': 0.75,
    '2026-09-18T13:00:00Z': 1.25
  })

  assert.deepEqual(Array.from(points, (point) => point.y), [1.5, 1])
  assert.equal(
    getPowerChartWindow('2026-09-18T12:00:00Z', 12).start,
    Date.parse('2026-09-18T11:30:00Z')
  )
  assert.deepEqual(
    { ...gridPowerPeaks([{ x: 1, y: -10.5 }, { x: 2, y: 0.01 }]) },
    { import: 10.5, export: 0.01 }
  )
})

test('cost helpers retain today history and format minor currency units', () => {
  const { formatMinorCurrency, getCostChartWindow, plannedSaving } = loadCostChartUtilities()
  const { latestValueAt } = loadBatteryChartUtilities()
  const points = [
    { x: Date.parse('2026-09-18T00:00:00Z'), y: 0 },
    { x: Date.parse('2026-09-18T12:00:00Z'), y: 125 }
  ]
  const window = getCostChartWindow(points, '2026-09-18T12:00:00Z', 24)

  assert.equal(window.start, Date.parse('2026-09-18T00:00:00Z'))
  assert.equal(window.end, Date.parse('2026-09-19T12:00:00Z'))
  assert.equal(latestValueAt(points, Date.parse('2026-09-18T11:00:00Z')), 0)
  assert.equal(latestValueAt(points, Date.parse('2026-09-17T23:59:59Z')), null)
  assert.equal(latestValueAt(points, Date.parse('2026-09-18T12:00:00Z')), 125)
  assert.equal(latestValueAt([], Date.now()), null)
  assert.equal(formatMinorCurrency(125, '£'), '£1.25')
  assert.equal(formatMinorCurrency(-50, '£'), '-£0.50')
  // The test machine's own locale, with the implementation's options, so this passes whatever locale it runs in
  const eur = new Intl.NumberFormat(undefined, { style: 'currency', currency: 'EUR', currencyDisplay: 'narrowSymbol', minimumFractionDigits: 2, maximumFractionDigits: 2 })
  const eurSymbol = eur.formatToParts(0).find((part) => part.type === 'currency').value
  assert.equal(formatMinorCurrency(-0.3, eurSymbol, 'EUR'), eur.format(0))
  assert.equal(formatMinorCurrency(123456, eurSymbol, 'EUR'), eur.format(1234.56))
  assert.equal(formatMinorCurrency(125, '€'), '€1.25')
  assert.equal(plannedSaving(240, 180), 60)
})

for (const chart of ['Battery', 'Rates', 'Cost', 'Power']) {
  test(`${chart} chart axis and tooltip use the plan time zone`, () => {
    const source = fs.readFileSync(new URL(`../src/components/${chart}Chart.tsx`, import.meta.url), 'utf8')
    // Ticks and tooltip title both pass the plan zone, and nothing formats a time in the browser zone.
    assert.equal(source.match(/formatChartTimestamp\([^)]*?\}, plan\.timezone\)/gs)?.length, 2)
    assert.doesNotMatch(source, /Intl\.DateTimeFormat\(undefined/)
    if (chart === 'Battery') assert.match(source, /formatPlanTime\(nextAction.time, plan\.timezone/)
  })
}
