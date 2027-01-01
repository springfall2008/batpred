import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import { test } from 'node:test'

import { loadTs, nodes, runTs } from './load-ts.mjs'

const { getDecorationSeason, getFireworkEvening, lightsAlong } = runTs(await readFile(new URL('../src/utils/decorations.ts', import.meta.url), 'utf8'))

test('the Christmas decorations are up from 1 to 31 December every year', () => {
  for (const year of [2026, 2027, 2030]) {
    assert.equal(getDecorationSeason(new Date(year, 10, 30, 23, 59, 59)), null)
    assert.equal(getDecorationSeason(new Date(year, 11, 1)), 'christmas')
    assert.equal(getDecorationSeason(new Date(year, 11, 31, 23, 59, 59)), 'christmas')
    assert.equal(getDecorationSeason(new Date(year + 1, 0, 1)), null)
  }
})

test('the second moon is up on 4 May only', () => {
  for (const year of [2027, 2030]) {
    assert.equal(getDecorationSeason(new Date(year, 4, 3, 23, 59, 59)), null)
    assert.equal(getDecorationSeason(new Date(year, 4, 4)), 'two-moons')
    assert.equal(getDecorationSeason(new Date(year, 4, 4, 23, 59, 59)), 'two-moons')
    assert.equal(getDecorationSeason(new Date(year, 4, 5)), null)
  }
})

test('the Halloween decorations are up from 27 to 31 October every year', () => {
  for (const year of [2026, 2027, 2030]) {
    assert.equal(getDecorationSeason(new Date(year, 9, 26, 23, 59, 59)), null)
    assert.equal(getDecorationSeason(new Date(year, 9, 27)), 'halloween')
    assert.equal(getDecorationSeason(new Date(year, 9, 31, 23, 59, 59)), 'halloween')
    assert.equal(getDecorationSeason(new Date(year, 10, 1)), null)
    assert.equal(getDecorationSeason(new Date(year, 8, 27)), null)
  }
})

test('fireworks go off on 31 October, 5 November and 31 December, until 1am', () => {
  for (const [month, date] of [[9, 31], [10, 5], [11, 31]]) {
    const at = (days, hours, minutes = 0) => getFireworkEvening(new Date(2026, month, date + days, hours, minutes)) !== null
    assert.equal(at(0, 17), true)
    assert.equal(at(0, 23, 59), true)
    assert.equal(at(1, 0, 59), true)
    assert.equal(at(1, 1), false)
    // Not before dawn that day, nor on the evenings either side
    assert.equal(at(0, 0, 30), false)
    assert.equal(at(0, 6), false)
    assert.equal(at(-1, 21), false)
    assert.equal(at(1, 21), false)
  }
})

test('until 1am the house keeps the decorations of the evening before', () => {
  const afterMidnight = (month, date) => getFireworkEvening(new Date(2026, month, date, 0, 30))
  assert.equal(getDecorationSeason(afterMidnight(10, 1)), 'halloween')
  assert.equal(getDecorationSeason(afterMidnight(12, 1)), 'christmas')
  // The bonfire goes by the month, so Halloween's fireworks must not count as November's
  assert.equal(afterMidnight(10, 1).getMonth(), 9)
  assert.equal(afterMidnight(10, 6).getMonth(), 10)
})

test('every firework has its own colour gradient and two rings of sparks', () => {
  const { default: Fireworks } = loadTs(new URL('../src/components/Fireworks.tsx', import.meta.url))
  const all = nodes(Fireworks())
  const ids = all.filter(({ type }) => type === 'radialGradient').map(({ props }) => props.id)
  assert.equal(new Set(ids).size, 6)
  assert.deepEqual(all.filter(({ type }) => type === 'path').map(({ props }) => props.stroke), ids.flatMap((id) => [`url(#${id})`, `url(#${id})`]))
})

test('bulbs are evenly spaced along each run, with one at every corner', () => {
  const plain = (points) => points.map(({ x, y }) => [x, y])
  assert.deepEqual(plain(lightsAlong([{ x: 0, y: 0 }, { x: 100, y: 0 }, { x: 100, y: 50 }], 25)), [[0, 0], [25, 0], [50, 0], [75, 0], [100, 0], [100, 25], [100, 50]])
  // A run shorter than the spacing still gets a bulb at each end
  assert.deepEqual(plain(lightsAlong([{ x: 0, y: 0 }, { x: 5, y: 0 }], 25)), [[0, 0], [5, 0]])
})

test('the decorations are a tree, a wreath and four colours of bulb, dimmed at night', () => {
  const { default: ChristmasDecorations } = loadTs(new URL('../src/components/ChristmasDecorations.tsx', import.meta.url), {
    mocks: { 'christmas-tree.webp': 'tree.webp', 'christmas-wreath.webp': 'wreath.webp' }
  })
  const day = nodes(ChristmasDecorations({ night: false }))
  assert.equal(day.filter(({ type }) => type === 'image').map(({ props }) => props.href).join(), 'tree.webp,wreath.webp')
  const groups = day.filter(({ props }) => props.className?.startsWith('overview-christmas-lights'))
  assert.equal(groups.map(({ props }) => props.className.split(' ')[1]).join(), 'is-red,is-gold,is-green,is-blue')
  for (const group of groups) assert.ok(nodes(group).some(({ type }) => type === 'circle'), `${group.props.className} has no bulbs`)

  const isNight = ([svg]) => svg.props.className.split(' ').includes('is-night')
  assert.equal(isNight(day), false)
  assert.equal(isNight(nodes(ChristmasDecorations({ night: true }))), true)
})

test('the switch is on until it is turned off', () => {
  const decorations = (stored = {}) => loadTs(new URL('../src/hooks/useOverviewOptions.ts', import.meta.url), {
    mocks: { '/useStoredState': { useStoredState: (key, initial) => [stored[key] ?? initial, () => {}] } }
  }).useOverviewOptions().decorations
  assert.equal(decorations().enabled, true)
  assert.equal(decorations({ 'predbat-overview-decorations': 'off' }).enabled, false)
})

test('only the built-in house is decorated, and only while the switch is on', async () => {
  const page = await readFile(new URL('../src/pages/OverviewPage.tsx', import.meta.url), 'utf8')
  assert.match(page, /const decorated = options\.decorations\.enabled && !customImage\n/)
  assert.match(page, /<ChristmasDecorations\b/)
  assert.match(page, /season === 'two-moons' && <span className="overview-red-moon"/)
  assert.match(page, /const fireworks = decorated && isNight \? getFireworkEvening\(now\) : null/)
  assert.match(page, /const season = decorated \? getDecorationSeason\(fireworks \?\? now\) : null/)
  assert.match(page, /fireworks && <Fireworks \/>/)
  assert.match(page, /fireworks\?\.getMonth\(\) === 10 && <span className="overview-bonfire"/)
  assert.match(page, /season === 'halloween' && <img className="overview-halloween" src=\{isNight \? halloweenNight : halloweenDay\}/)
  assert.match(page, /season === 'two-moons' \? 'has-two-moons' : ''/)
  const css = await readFile(new URL('../src/components/Fireworks.css', import.meta.url), 'utf8')
  assert.match(css.split('prefers-reduced-motion: reduce')[1], /svg \{ opacity: 0\.85; animation: none; \}/)
})
