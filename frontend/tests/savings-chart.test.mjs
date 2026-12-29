import assert from 'node:assert/strict'
import fs from 'node:fs'
import { test } from 'node:test'
import { fileURLToPath } from 'node:url'

import { runTs } from './load-ts.mjs'

const utilityPath = fileURLToPath(new URL('../src/utils/savingsChart.ts', import.meta.url))

function loadSavingsChartUtilities() {
  const source = fs.readFileSync(utilityPath, 'utf8')
  return runTs(source)
}

function zeroPosition(bounds) {
  return bounds.max / (bounds.max - bounds.min)
}

test('savings axes place zero at the same height with independent scales', () => {
  const { alignedSavingsAxisBounds } = loadSavingsChartUtilities()
  const bounds = alignedSavingsAxisBounds([-2, 1, 6], [0, 3, 20])

  assert.ok(bounds.total.min < 0)
  assert.ok(Math.abs(zeroPosition(bounds.daily) - zeroPosition(bounds.total)) < 1e-12)
  assert.ok(bounds.daily.max >= 6)
  assert.ok(bounds.total.max >= 20)
})

test('positive savings axes share a bottom baseline', () => {
  const { alignedSavingsAxisBounds } = loadSavingsChartUtilities()
  const bounds = alignedSavingsAxisBounds([1, 2], [10, 20])

  assert.equal(bounds.daily.min, 0)
  assert.equal(bounds.total.min, 0)
})

test('the savings chart starts at the first recorded day when the history is shorter than the range', () => {
  const { savingsWindow } = loadSavingsChartUtilities()
  const day = 24 * 60 * 60 * 1000
  const end = Date.parse('2026-12-26T20:11:00Z')
  const daily = Array.from({ length: 11 }, (_, index) => ({ x: Date.parse('2026-12-15') + index * day, y: 1 }))
  const total = daily.slice(2)

  const short = savingsWindow([total, daily], end, 28)
  assert.equal(short.start, Date.parse('2026-12-15'))
  assert.equal(short.end, end)
  assert.equal(short.historyStart, Date.parse('2026-12-15'))

  for (const [series, days] of [[[daily], 7], [[daily], 11], [[[]], 28]]) {
    const full = savingsWindow(series, end, days)
    assert.equal(full.start, end - days * day)
    assert.equal(full.historyStart, null)
  }

  // A single day still gets a day's width
  assert.equal(savingsWindow([[{ x: end, y: 1 }]], end, 28).start, end - day)
})
