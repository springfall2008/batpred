import assert from 'node:assert/strict'
import fs from 'node:fs'
import vm from 'node:vm'
import { test } from 'node:test'
import ts from 'typescript'

const source = fs.readFileSync(new URL('../src/components/houseSettings.ts', import.meta.url), 'utf8')
const compiled = ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.CommonJS } }).outputText
const module = { exports: {} }
vm.runInNewContext(compiled, { module, exports: module.exports })
const { housePointFromPointer, DEFAULT_HOUSE_POSITIONS, HOUSE_VARIANTS, activeHousePositions, availableHouseVariants } = module.exports

test('pointer coordinates map to the same image-relative point for wide and tall previews', () => {
  for (const bounds of [{ left: 10, top: 20, width: 800, height: 400 }, { left: 30, top: 40, width: 300, height: 700 }]) {
    const point = housePointFromPointer(bounds.left + bounds.width / 4, bounds.top + bounds.height / 2, bounds)
    assert.equal(point.x, 375)
    assert.equal(point.y, 600)
  }
  const clamped = housePointFromPointer(-10, 500, { left: 0, top: 0, width: 100, height: 100 })
  assert.equal(clamped.x, 0)
  assert.equal(clamped.y, 1200)
})

test('defaults cover all supported scenes and stay within the image', () => {
  assert.equal(HOUSE_VARIANTS.length, 16)
  assert.equal(new Set(HOUSE_VARIANTS).size, 16)
  assert.equal(Object.keys(DEFAULT_HOUSE_POSITIONS).length, 18)
  for (const point of Object.values(DEFAULT_HOUSE_POSITIONS)) {
    assert.ok(point.x >= 0 && point.x <= 1500 && point.y >= 0 && point.y <= 1200)
  }
})

test('saved positions apply to the built-in artwork only while no image is uploaded', () => {
  const saved = { ...DEFAULT_HOUSE_POSITIONS, solarEnd: { x: 100, y: 200 } }
  assert.equal(activeHousePositions(saved, false, false), saved)
  assert.equal(activeHousePositions(saved, true, true), saved)
  assert.equal(activeHousePositions(saved, false, true), null)
  assert.equal(activeHousePositions(null, true, true), DEFAULT_HOUSE_POSITIONS)
  assert.equal(activeHousePositions(null, false, false), null)
})

test('the editor offers only the variations the Overview can show, plus any uploaded ones', () => {
  assert.equal(availableHouseVariants([]).length, 16)
  assert.deepEqual([...availableHouseVariants([], false, false)], ['day-house', 'day-house-snow', 'night-house', 'night-house-snow'])
  assert.deepEqual([...availableHouseVariants([], true, true)], ['day-car-heat-pump', 'day-car-heat-pump-snow', 'night-car-heat-pump', 'night-car-heat-pump-snow'])
  assert.equal(availableHouseVariants([], true).length, 8)
  assert.ok(availableHouseVariants(['night-car-snow'], false, false).includes('night-car-snow'))
})
