import assert from 'node:assert/strict'
import { test } from 'node:test'

import { loadTs } from './load-ts.mjs'

const { chartTable } = loadTs(new URL('../src/utils/chartTable.ts', import.meta.url))

function chart(datasets, options = {}, hidden = []) {
  return {
    data: { datasets },
    options: { ...options, plugins: { tooltip: { callbacks: { title: ([item]) => `at ${item.parsed.x}`, label: item => item.dataset.silent ? '' : `${item.dataset.label}: ${item.parsed.y} kW` } } } },
    isDatasetVisible: index => !hidden.includes(index),
    getDatasetMeta: index => ({ controller: { getLabelAndValue: () => ({ label: '', value: '' }), getParsed: i => datasets[index].data[i] } })
  }
}
const plain = value => JSON.parse(JSON.stringify(value))

test('a chart table has a row for each time and a column for each shown line', () => {
  const lines = [
    { label: 'Solar', data: [{ x: 2, y: 5 }, { x: 1, y: 4 }] },
    { label: 'Load', data: [{ x: 2, y: 7 }, { x: 3, y: null }] },
    { label: 'Hidden', data: [{ x: 1, y: 1 }] },
    { label: 'Shading', silent: true, data: [{ x: 9, y: 1 }] }
  ]
  assert.deepEqual(plain(chartTable(chart(lines, {}, [2]))), { headings: ['When', 'Solar', 'Load'], rows: [['at 1', '4 kW', '—'], ['at 2', '5 kW', '7 kW']] })
})

test('points of one line at the same time each keep a row', () => {
  assert.deepEqual(plain(chartTable(chart([{ label: 'Day', data: [{ x: 1, y: 1 }, { x: 1, y: 2 }, { x: 1, y: 2 }] }])).rows), [['at 1', '1 kW'], ['at 1', '2 kW']])
})

test('a steady stretch sent as its two ends is filled in, but a gap between different values is not', () => {
  const lines = [{ label: 'Solar', data: [{ x: 1, y: 0 }, { x: 3, y: 0 }, { x: 5, y: 4 }] }, { label: 'Load', data: [1, 2, 3, 4, 5].map(x => ({ x, y: x })) }]
  assert.deepEqual(plain(chartTable(chart(lines)).rows.map(row => row[1])), ['0 kW', '0 kW', '0 kW', '—', '4 kW'])
})
