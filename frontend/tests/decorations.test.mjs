import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import { test } from 'node:test'

import { runTs } from './load-ts.mjs'

const { getDecorationSeason, lightsAlong } = runTs(await readFile(new URL('../src/utils/decorations.ts', import.meta.url), 'utf8'))

test('the Christmas decorations are up from 1 to 31 December every year', () => {
  for (const year of [2026, 2027, 2030]) {
    assert.equal(getDecorationSeason(new Date(year, 10, 30, 23, 59, 59)), null)
    assert.equal(getDecorationSeason(new Date(year, 11, 1)), 'christmas')
    assert.equal(getDecorationSeason(new Date(year, 11, 31, 23, 59, 59)), 'christmas')
    assert.equal(getDecorationSeason(new Date(year + 1, 0, 1)), null)
  }
})

test('bulbs are evenly spaced along each run, with one at every corner', () => {
  const plain = (points) => points.map(({ x, y }) => [x, y])
  assert.deepEqual(plain(lightsAlong([{ x: 0, y: 0 }, { x: 100, y: 0 }, { x: 100, y: 50 }], 25)), [[0, 0], [25, 0], [50, 0], [75, 0], [100, 0], [100, 25], [100, 50]])
  // A run shorter than the spacing still gets a bulb at each end
  assert.deepEqual(plain(lightsAlong([{ x: 0, y: 0 }, { x: 5, y: 0 }], 25)), [[0, 0], [5, 0]])
})

test('only the built-in house is decorated, and only while the switch is on', async () => {
  const page = await readFile(new URL('../src/pages/OverviewPage.tsx', import.meta.url), 'utf8')
  assert.match(page, /const season = options\.decorations\.enabled && !customImage \? getDecorationSeason\(now\) : null/)
  assert.match(page, /\{season === 'christmas' && <ChristmasDecorations /)
  const hook = await readFile(new URL('../src/hooks/useOverviewOptions.ts', import.meta.url), 'utf8')
  assert.match(hook, /'predbat-overview-decorations', 'on', ON_OFF/)
})
