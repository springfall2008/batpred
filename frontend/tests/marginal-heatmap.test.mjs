import assert from 'node:assert/strict'
import { test } from 'node:test'

import { loadTs, nodes, text } from './load-ts.mjs'

const { heatColour } = loadTs(new URL('../src/utils/marginalHeatmap.ts', import.meta.url))
const { default: MarginalHeatmap } = loadTs(new URL('../src/components/MarginalHeatmap.tsx', import.meta.url), { Intl })

const data = {
  currency_unit: 'p',
  levels: [{ kwh: 1, forecast: [0, 25] }, { kwh: 8, forecast: [50, null] }],
  windows: { times: ['23:00', '01:00'], grid_import: [12.345, 30], grid_export: [-0.001, 15], range_min: 0, range_max: 50 }
}

test('rates are coloured in five equal bands from green to red, and clamped to the range', () => {
  const [green, , yellow, , red] = [0, 10, 20, 30, 40].map(value => heatColour(value, 0, 50))
  assert.equal(new Set([0, 10, 20, 30, 40].map(value => heatColour(value, 0, 50))).size, 5)
  assert.deepEqual([green, yellow, red], ['#00b050', '#ffff00', '#ff0000'])
  assert.equal(heatColour(9.99, 0, 50), green)
  assert.equal(heatColour(-5, 0, 50), green)
  assert.equal(heatColour(50, 0, 50), red)
  assert.equal(heatColour(60, 0, 50), red)
  assert.equal(heatColour(7, 7, 7), green, 'a flat rate has nothing dearer in it')
})

test('the table has a column for each window and a row for each load level and grid rate', () => {
  const tree = MarginalHeatmap({ data })
  const rows = nodes(tree).filter(node => node.type === 'tr').map(row => Array.from(nodes(row).filter(node => ['th', 'td'].includes(node.type)), text))
  assert.deepEqual(rows, [
    ['', '23:00', '01:00'],
    ['Marginal energy cost'],
    ['+1 kWh', '0.00', '25.00'],
    ['+8 kWh', '50.00', '—'],
    ['Grid rates'],
    ['Import', '12.35', '30.00'],
    ['Export', '0.00', '15.00']
  ])
  const coloured = nodes(tree).filter(node => node.props?.className === 'is-rated')
  assert.equal(coloured.length, 7)
  assert.equal(coloured[0].props.style.background, '#00b050')
  assert.match(text(tree), /p\/kWh in the hour from each time/)
})

test('nothing is shown without forecast windows', () => {
  assert.equal(MarginalHeatmap({ data: { ...data, windows: undefined } }), null)
  assert.equal(MarginalHeatmap({ data: { ...data, windows: { ...data.windows, times: [] } } }), null)
})
