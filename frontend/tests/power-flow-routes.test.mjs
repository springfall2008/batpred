import assert from 'node:assert/strict'
import fs from 'node:fs'
import { test } from 'node:test'
import path from 'node:path'
import { createRequire } from 'node:module'
import React from 'react'
import { renderToStaticMarkup } from 'react-dom/server'

import { runTs } from './load-ts.mjs'

const source = fs.readFileSync(new URL('../src/utils/powerFlow.ts', import.meta.url), 'utf8')
const { resolvePowerFlow, getFlowDuration, gridToCarPath, pathEndPoint } = runTs(source)

test('outside-clamp overview route uses the configured grid and car points', () => {
  assert.equal(gridToCarPath({ x: 1430, y: 480 }, { x: 792, y: 870 }, { x: 1200, y: 700 }), 'M 1430 480 L 1470 480 L 1470 970 L 792 970 L 792 870')
  assert.equal(gridToCarPath({ x: 1400, y: 480 }, { x: 800, y: 1150 }, { x: 1200, y: 700 }), 'M 1400 480 L 1440 480 L 1440 1050 L 800 1050 L 800 1150')
  // Grid left of the battery steps left instead, and the step stays inside the diagram
  assert.equal(gridToCarPath({ x: 30, y: 480 }, { x: 792, y: 870 }, { x: 1200, y: 700 }), 'M 30 480 L 10 480 L 10 970 L 792 970 L 792 870')
})

test('outside-clamp route never runs along the grid-to-battery wire below the grid point', () => {
  // Default image: grid (1430,480) runs straight down to its bend (1430,700) before turning to the battery
  const d = gridToCarPath({ x: 1430, y: 480 }, { x: 792, y: 870 }, { x: 1165, y: 745 })
  const points = d.match(/-?\d+(?:\.\d+)?/g).map(Number)
  for (let i = 2; i + 3 < points.length; i += 2) {
    const vertical = points[i] === points[i + 2]
    assert.ok(!(vertical && points[i] === 1430), `segment ${i / 2} runs down x=1430: ${d}`)
  }
})

test('outside-clamp route keeps clear of a custom grid wire', () => {
  // Grid wire leaves right then down at x=1440: stepping right would run on it, so step left; battery low at y=1000
  const d = gridToCarPath({ x: 1400, y: 480 }, { x: 792, y: 870 }, { x: 1200, y: 1000 }, { x: 1440, y: 480 })
  assert.equal(d, 'M 1400 480 L 1360 480 L 1360 1100 L 792 1100 L 792 870')
})

test('car end point comes from the resolved car path', () => {
  const end = pathEndPoint('M 1180 690 L 792 705 L 800 900')
  assert.deepEqual([end.x, end.y], [800, 900])
  const decimal = pathEndPoint('M 1180,690 L 792.5 .5')
  assert.deepEqual([decimal.x, decimal.y], [792.5, 0.5])
  // Other commands (V, H, relative) fall back to the caller's default rather than a wrong point
  assert.equal(pathEndPoint('M 1180 690 L 792 705 V 870'), undefined)
  assert.equal(pathEndPoint('M 1180 690 l 0 165'), undefined)
  assert.equal(pathEndPoint(''), undefined)
})
const data = {
  load_power: 1600, house_power: 1100, pv_power: 3000, battery_power: 1000, grid_power: 400,
  battery_charging: true, battery_discharging: false, grid_importing: false,
  car: { configured: true, inside_clamp: true, power: 500 }, ashp: { power: 200 }
}

test('subtraction uses inclusive load and never subtracts the EV twice', () => {
  assert.equal(resolvePowerFlow(data, false).home, 1100)
  assert.equal(resolvePowerFlow(data, true).home, 900)
  const outside = { ...data, house_power: 1600, car: { ...data.car, inside_clamp: false } }
  assert.equal(resolvePowerFlow(outside, false).home, 1600)
  assert.equal(resolvePowerFlow(outside, true).home, 1400)
  assert.equal(resolvePowerFlow({ ...data, house_power: 10 }, true).home, 0)
})
test('solar supplies household, battery and export without double-counting', () => {
  const flow = resolvePowerFlow(data, false)
  assert.equal(flow.solarHome, 1600)
  assert.equal(flow.solarBattery, 1000)
  assert.equal(flow.solarGrid, 400)
  assert.equal(flow.gridHome, 0)
  assert.equal(flow.batteryHome, 0)
})
test('grid charging and battery export use correct route powers', () => {
  const imported = resolvePowerFlow({ ...data, pv_power: 0, grid_power: 2600, grid_importing: true }, false)
  assert.equal(imported.gridBattery, 1000)
  assert.equal(imported.gridHome, 1600)
  const exported = resolvePowerFlow({ ...data, pv_power: 0, battery_power: 2000, battery_charging: false, battery_discharging: true }, false)
  assert.equal(exported.batteryHome, 1600)
  assert.equal(exported.batteryGrid, 400)
})
test('optional devices and idle routes work without readings', () => {
  const flow = resolvePowerFlow({ ...data, load_power: 0, house_power: 0, pv_power: 0, grid_power: 0, battery_power: 0, car: { configured: false }, ashp: null }, true)
  assert.equal(flow.home, 0)
  assert.equal(flow.car, 0)
  assert.equal(flow.heatPump, 0)
  assert.equal(flow.solarBattery, 0)
})
test('dot speed increases with power and stays capped', () => {
  assert.ok(parseFloat(getFlowDuration(100)) > parseFloat(getFlowDuration(1000)))
  assert.equal(getFlowDuration(3000), '0.80s')
  assert.equal(getFlowDuration(9000), '0.80s')
})

const require = createRequire(import.meta.url)
function loadComponent(file, preference = 'off') {
  return runTs(fs.readFileSync(file, 'utf8'), {
    require(specifier) {
      if (specifier.endsWith('.css')) return {}
      if (specifier === '../hooks/useStoredState') return { useStoredState: () => [preference, () => {}] }
      if (specifier.startsWith('.')) {
        const base = path.resolve(path.dirname(file), specifier)
        return loadComponent([`${base}.tsx`, `${base}.ts`].find((candidate) => fs.existsSync(candidate)), preference)
      }
      return require(specifier)
    }
  })
}
const diagramFile = new URL('../src/components/SimplePowerFlow.tsx', import.meta.url).pathname
function renderDiagram(data, preference, socBoundaries = { low: 20, medium: 50 }) {
  const Component = loadComponent(diagramFile, preference).default
  return renderToStaticMarkup(React.createElement(Component, { data: { ...data, soc_percent: 55 }, socBoundaries }))
}
test('battery icon uses configured SOC boundaries', () => {
  assert.match(renderDiagram(data, 'off', { low: 30, medium: 70 }), /simple-node-icon soc-medium/)
  assert.match(renderDiagram(data, 'off', { low: 60, medium: 80 }), /simple-node-icon soc-low/)
})
test('battery node shows a charge bolt instead of an arrow, grid keeps its arrow', () => {
  const charging = renderDiagram({ ...data, grid_importing: true })
  assert.match(charging, /simple-node-badge/)
  assert.doesNotMatch(charging, /<\/tspan>1.0 kW/)
  assert.match(charging, /↓ <\/tspan>400 W/)
  const discharging = renderDiagram({ ...data, battery_charging: false, battery_discharging: true })
  assert.doesNotMatch(discharging, /simple-node-badge/)
  assert.doesNotMatch(discharging, /<\/tspan>1.0 kW/)
  assert.match(discharging, /Battery: Discharging 1.0 kW, 55% full/)
  assert.match(charging, /simple-node-caption" aria-hidden="true">Charging</)
  assert.match(discharging, /simple-node-caption" aria-hidden="true">Discharging</)
  const idle = renderDiagram({ ...data, battery_power: 5, battery_charging: false })
  assert.doesNotMatch(idle, /simple-node-badge/)
  assert.match(idle, /simple-node-caption" aria-hidden="true">Idle</)
  assert.match(idle, /Battery: Idle 5 W/)
})
test('configured devices stay visible below 100 W and their dots stop', () => {
  const html = renderDiagram({ ...data, car: { ...data.car, power: 99 }, ashp: { power: 99 } })
  assert.match(html, /Car:  Idle/)
  assert.match(html, /Heat pump:  Idle/)
  assert.match(html, /flow-car"><path[^>]+is-idle/)
  assert.match(html, /flow-heat-pump"><path[^>]+is-idle/)
  assert.doesNotMatch(html, /type="checkbox"[^>]*checked/)
  const active = renderDiagram({ ...data, car: { ...data.car, power: 100 }, ashp: { power: 100 } })
  assert.match(active, /Car:  100 W/)
  assert.match(active, /flow-car"><path[^>]+is-active/)
})
test('optional nodes disappear and saved subtraction changes the home reading', () => {
  const minimal = renderDiagram({ ...data, car: { ...data.car, configured: false }, ashp: null })
  assert.doesNotMatch(minimal, /aria-label="Car:|aria-label="Heat pump:|Subtract heat pump/)
  const html = renderDiagram(data, 'on')
  assert.match(html, /Home:  900 W/)
  assert.match(html, /type="checkbox" role="switch"[^>]* checked/)
  assert.doesNotMatch(html, /simple-node-label">Home/)
  assert.match(html, /Grid: Exporting 400 W/)
  assert.match(html, /Battery: Charging 1.0 kW, 55% full/)
})

test('outside charging branches at Grid without inflating Home or battery demand', () => {
  const outside = { ...data, house_power: 1600, car: { ...data.car, inside_clamp: false }, ashp: null }
  const flow = resolvePowerFlow({ ...outside, pv_power: 0, grid_importing: true, grid_power: -3100 }, false)
  assert.equal(flow.gridHome, 1600)
  assert.equal(flow.gridBattery, 1000)
  assert.equal(flow.gridCar, 500)
  const sunny = resolvePowerFlow({ ...outside, grid_importing: true, grid_power: -100 }, false)
  assert.equal(sunny.solarHome, 1600)
  assert.equal(sunny.solarGrid, 400)
  assert.equal(sunny.gridHome, 0)
  const html = renderDiagram(outside, 'on')
  assert.match(html, /M 110 233 L 110 283/)
  assert.match(html, /translate\(110 326\)/)
  assert.doesNotMatch(html, /Subtract/)
  assert.equal(resolvePowerFlow(data, false).gridCar, 0)
  assert.match(renderDiagram(data), /M 490 233 L 490 283/)
})

test('losses are what the readings leave over, and stay hidden when they balance (#4789)', () => {
  // The figures from the issue: 4017 W battery + 213 W solar, 3330 W exported and 463 W used
  const exporting = { ...data, losses_available: true, pv_power: 213, battery_power: 4017, battery_charging: false, battery_discharging: true, grid_importing: false, grid_power: 3330, load_power: 463, house_power: 463, car: { ...data.car, configured: false }, ashp: null }
  assert.equal(resolvePowerFlow(exporting, false).losses, 437)
  assert.match(renderDiagram(exporting), /Losses: about 437 W/)
  assert.doesNotMatch(renderDiagram({ ...exporting, grid_power: 3767 }), /Losses/)
  // Sensors read at different moments can add up to more power out than in
  assert.doesNotMatch(renderDiagram({ ...exporting, grid_power: 4000 }), /Losses/)
  // Without a grid sensor the export reads 0, which is not 3767 W of losses
  assert.doesNotMatch(renderDiagram({ ...exporting, losses_available: false, grid_power: 0 }), /Losses/)
  // Charging from the grid, with a charger outside the clamp taking its share of the import
  const charging = { ...exporting, pv_power: 0, battery_power: -1000, battery_charging: true, battery_discharging: false, grid_importing: true, grid_power: -2100, load_power: 500, car: { ...data.car, configured: true, power: 500, inside_clamp: false } }
  assert.equal(resolvePowerFlow(charging, false).losses, 100)
})
