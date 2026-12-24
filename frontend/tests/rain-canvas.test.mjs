import assert from 'node:assert/strict'
import { test } from 'node:test'

import { fakeHooks, loadTs } from './load-ts.mjs'

/** The rain on a 1000 x 800 canvas, with its frames run by hand. */
function rain({ angle = 90, speed = 1, small = false, reduced = false } = {}) {
  const frames = new Map()
  const drops = []
  let id = 0, changed, resized, observed = true
  const context = { setTransform: (...matrix) => { context.matrix = matrix }, clearRect() { drops.length = 0 }, beginPath() {}, moveTo() {}, lineTo() {}, fill() { drops.push({ x: context.matrix[4], y: context.matrix[5], colour: context.fillStyle }) } }
  const canvas = { getContext: () => context }
  const motion = { matches: reduced, addEventListener: (_, listener) => { changed = listener }, removeEventListener: () => { changed = null } }
  const style = { color: 'day' }
  const hooks = fakeHooks()
  const { default: RainCanvas } = loadTs(new URL('../src/components/RainCanvas.tsx', import.meta.url), {
    mocks: { react: { ...hooks.react, useRef: () => ({ current: canvas }) }, '/overview': { rainSpread: (index, salt) => (index * salt * 0.618) % 1 }, 'jsx-runtime': { jsx: () => null } },
    window: { innerWidth: 1000, innerHeight: 800, devicePixelRatio: 2, matchMedia: query => query.includes('reduced') ? motion : { matches: small } },
    getComputedStyle: () => style,
    requestAnimationFrame: callback => { frames.set(++id, callback); return id },
    cancelAnimationFrame: frame => frames.delete(frame),
    ResizeObserver: class { constructor(callback) { resized = (width, height) => callback([{ contentRect: { width, height } }]) } observe() { resized(1000, 800) } disconnect() { observed = false } }
  })
  hooks.begin()
  RainCanvas({ angle, speed })
  hooks.flush()
  return { canvas, drops, frames, motion, style, unmount: hooks.unmount, change: () => changed(), resize: (...size) => resized(...size), observed: () => observed, draw(now) { const [frame] = frames; frames.delete(frame[0]); frame[1](now); return drops.map(drop => ({ ...drop })) } }
}

test('rain draws every drop at the screen resolution, and fewer on a small screen', () => {
  const full = rain()
  assert.equal(full.draw(0).length, 500)
  assert.deepEqual([full.canvas.width, full.canvas.height], [2000, 1600])
  assert.equal(rain({ small: true }).draw(0).length, 200)
})

test('a resize leaves the drawn rain alone until the next frame, as setting the size wipes a canvas', () => {
  const view = rain()
  view.draw(0)
  view.resize(500, 400)
  assert.deepEqual([view.canvas.width, view.canvas.height], [2000, 1600])
  view.draw(20)
  assert.deepEqual([view.canvas.width, view.canvas.height], [1000, 800])
})

test('drops fall along the angle, faster in heavier rain, in the current theme colour', () => {
  const moved = (options) => {
    const view = rain(options)
    const [before, after] = [view.draw(0), view.draw(20)]
    // Leaves out the drops that started again from the top
    return before.map((drop, index) => [after[index].x - drop.x, after[index].y - drop.y]).filter(([, down]) => down > 0)
  }
  const total = (drops) => drops.reduce((sum, [, down]) => sum + down, 0) / drops.length
  const straight = moved()
  assert.ok(straight.length > 400)
  assert.ok(straight.every(([across]) => Math.abs(across) < 0.001))
  assert.ok(moved({ angle: 110 }).every(([across]) => across < 0))
  assert.ok(total(moved({ speed: 2 })) > total(straight) * 1.5)
  const view = rain()
  view.style.color = 'night'
  assert.equal(view.draw(0)[0].colour, 'night')
})

test('rain stops for reduced motion and when it leaves the page', () => {
  const still = rain({ reduced: true })
  assert.equal(still.frames.size, 0)
  still.motion.matches = false
  still.change()
  assert.equal(still.frames.size, 1)
  still.unmount()
  assert.equal(still.frames.size, 0)
  assert.equal(still.observed(), false)
})
