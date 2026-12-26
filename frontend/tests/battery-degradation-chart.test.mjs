import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { test } from 'node:test'
import { runInNewContext } from 'node:vm'
import { LinearScale, Ticks } from 'chart.js'
import ts from 'typescript'

const source = readFileSync(new URL('../src/components/BatteryDegradationChart.tsx', import.meta.url), 'utf8')
const parsed = ts.createSourceFile('BatteryDegradationChart.tsx', source, ts.ScriptTarget.Latest, true, ts.ScriptKind.TSX)

/** Find a named object property nested in the component's Chart.js configuration. */
function objectProperty(node, name) {
  if (ts.isPropertyAssignment(node) && node.name.getText(parsed) === name) return node.initializer
  return node.forEachChild((child) => objectProperty(child, name))
}

const scales = runInNewContext(`(${objectProperty(parsed, 'scales').getText(parsed)})`, { Ticks, roundTimeTicks() {}, window: {}, textColour: '', gridColour: '' })

/** Run Chart.js's tick generator and the real axis callback at a fixed layout size. */
function axisLabels(axis, min, max, tickLimit = 9) {
  const scale = {
    min,
    max,
    options: { bounds: 'ticks', ...scales[axis] },
    chart: { options: { locale: 'en-GB' } },
    getTickLimit: () => tickLimit,
    _maxDigits: () => 8,
    isHorizontal: () => false
  }
  const ticks = LinearScale.prototype.buildTicks.call(scale)
  return ticks.map(({ value }, index) => scale.options.ticks.callback.call(scale, value, index, ticks))
}

test('capacity shows distinct labels for the reported 0.05 kWh interval', () => {
  assert.deepEqual(axisLabels('y', 5.45, 5.8), [
    '5.45 kWh', '5.5 kWh', '5.55 kWh', '5.6 kWh', '5.65 kWh', '5.7 kWh', '5.75 kWh', '5.8 kWh'
  ])
})

test('degradation shows distinct labels for a narrow range starting at zero', () => {
  assert.deepEqual(axisLabels('y1', 0, 0.35), ['0%', '0.05%', '0.1%', '0.15%', '0.2%', '0.25%', '0.3%', '0.35%'])
})

test('both axes show the precision needed for narrower ranges', () => {
  assert.deepEqual(axisLabels('y', 5.472, 5.476, 6), ['5.472 kWh', '5.473 kWh', '5.474 kWh', '5.475 kWh', '5.476 kWh'])
  assert.deepEqual(axisLabels('y1', 0, 0.032), ['0%', '0.005%', '0.01%', '0.015%', '0.02%', '0.025%', '0.03%', '0.035%'])
})

test('coarser tick intervals avoid unnecessary decimal places', () => {
  assert.deepEqual(axisLabels('y1', 0, 6, 7), ['0%', '1%', '2%', '3%', '4%', '5%', '6%'])
})
