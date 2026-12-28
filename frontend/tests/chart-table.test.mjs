import assert from 'node:assert/strict'
import { test } from 'node:test'

import { loadTs } from './load-ts.mjs'

const elements = tag => {
  const element = {
    tagName: tag.toUpperCase(), children: [], attributes: {}, className: '',
    setAttribute(name, value) { this.attributes[name] = value },
    append(...added) { for (const child of added) { child.parent = this; this.children.push(child) } },
    replaceChildren(...added) { this.children = []; this.append(...added) },
    remove() { this.parent.children = this.parent.children.filter(child => child !== this) },
    querySelector(selector) { return this.children.find(child => `.${child.className}` === selector) ?? null }
  }
  const make = name => () => { const child = elements(name); element.append(child); return child }
  return Object.assign(element, { createTHead: make('thead'), createTBody: make('tbody'), insertRow: make('tr') })
}
const { chartTable, refreshChartTable, toggleChartTable } = loadTs(new URL('../src/utils/chartTable.ts', import.meta.url), { document: { createElement: elements } })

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

test('a stepped line holds its value until its next point, and not after its last', () => {
  const lines = [{ label: 'SOC', stepped: true, data: [{ x: 2, y: 5 }, { x: 4, y: 6 }] }, { label: 'Load', data: [1, 2, 3, 4, 5].map(x => ({ x, y: x })) }]
  assert.deepEqual(plain(chartTable(chart(lines)).rows.map(row => row[1])), ['—', '5 kW', '5 kW', '6 kW', '—'])
})

test('a value is not carried over a gap in its line', () => {
  const every = { label: 'Load', data: [1, 2, 3, 4, 5].map(x => ({ x, y: x })) }
  const soc = extra => ({ label: 'SOC', data: [{ x: 1, y: 5 }, { x: 3, y: NaN }, { x: 5, y: 5 }], ...extra })
  const column = extra => plain(chartTable(chart([soc(extra), every])).rows.map(row => row[1]))
  assert.deepEqual(column({ stepped: true }), ['5 kW', '5 kW', '—', '—', '5 kW'])
  assert.deepEqual(column({ stepped: true, spanGaps: true }), ['5 kW', '5 kW', '5 kW', '5 kW', '5 kW'])
})

test('an open table takes the values and name of the chart that replaces its own', () => {
  const container = elements('div')
  const drawn = (id, name, y) => ({ ...chart([{ label: 'Solar', data: [{ x: 1, y }] }]), id, canvas: { parentElement: container, getAttribute: () => name } })
  const texts = element => element.textContent ?? element.children.flatMap(texts)
  assert.equal(toggleChartTable(drawn('1', 'Solar power', 4)), true)
  refreshChartTable(drawn('2', 'Solar energy', 9))
  const [table] = container.children
  assert.equal(table.attributes['aria-label'], 'Solar energy, as a table')
  assert.deepEqual(plain(texts(table)), ['When', 'Solar', 'at 1', '9 kW'])
  assert.equal(toggleChartTable(drawn('2', 'Solar energy', 9)), false)
  assert.equal(container.children.length, 0)
  refreshChartTable(drawn('3', 'Solar energy', 1))
  assert.equal(container.children.length, 0, 'a closed table stays closed')
})
