import type { PowerFlowData } from '../types/powerFlow'

/** Derive display totals and estimated routes from measured node totals. */
export function resolvePowerFlow(data: PowerFlowData, subtractDevices: boolean) {
  const car = data.car.configured ? Math.max(0, data.car.power) : 0
  const heatPump = Math.max(0, data.ashp?.power ?? 0)
  const totalHome = Math.max(0, data.load_power)
  const home = Math.max(0, data.house_power - (subtractDevices ? heatPump : 0))
  const solar = Math.max(0, data.pv_power)
  const charging = data.battery_charging ? Math.abs(data.battery_power) : 0
  const discharging = data.battery_discharging ? Math.abs(data.battery_power) : 0
  const gridCar = data.car.inside_clamp ? 0 : car
  // Separate the outside charger from net grid power, including when solar supplies it.
  const netImport = (data.grid_importing ? 1 : -1) * Math.abs(data.grid_power) - gridCar
  const exporting = Math.max(0, -netImport)
  // shortcut: route splits are inferred with household demand served first; use measured routes if the API gains them.
  const solarHome = Math.min(solar, totalHome)
  const solarBattery = Math.min(Math.max(0, solar - solarHome), charging)
  const solarGrid = Math.min(Math.max(0, solar - solarHome - solarBattery), exporting)
  const batteryHome = Math.min(discharging, Math.max(0, totalHome - solarHome))
  const batteryGrid = Math.min(Math.max(0, discharging - batteryHome), Math.max(0, exporting - solarGrid))
  const gridBattery = Math.min(Math.max(0, netImport), Math.max(0, charging - solarBattery))
  const gridHome = Math.max(0, netImport - gridBattery)
  // What the readings leave over: conversion losses, plus any lag between sensors
  const losses = solar + discharging - charging + netImport - totalHome
  return { losses, home, car, heatPump, solarHome, solarBattery, solarGrid, batteryHome, batteryGrid, gridBattery, gridHome, gridCar }
}

type Point = { x: number; y: number }

/** Route the outside-clamp charger below the car, clear of the grid wire (grid -> gridBend -> battery). */
export function gridToCarPath(grid: Point, carEnd: Point, battery: Point, gridBend: Point = grid) {
  // Step sideways away from where the grid wire leaves the grid point, so the two never share a leg
  const awayFrom = gridBend.x !== grid.x ? gridBend.x : battery.x
  const sideX = Math.min(1490, Math.max(10, grid.x + (grid.x >= awayFrom ? 40 : -40)))
  // Run across below the whole grid wire and the car; if that leaves the diagram, run above the car instead
  const lowest = Math.max(carEnd.y, gridBend.y, battery.y) + 100
  const bendY = lowest <= 1190 ? lowest : carEnd.y - 100
  return `M ${grid.x} ${grid.y} L ${sideX} ${grid.y} L ${sideX} ${bendY} L ${carEnd.x} ${bendY} L ${carEnd.x} ${carEnd.y}`
}

/** The last point of an absolute M/L-only SVG path; undefined for any other command so callers use their default. */
export function pathEndPoint(d: string) {
  if (!/^\s*M[\sML\d.,+-]*$/.test(d)) return undefined
  const numbers = d.match(/[+-]?(?:\d+\.?\d*|\.\d+)/g)
  return numbers && numbers.length >= 2 ? { x: Number(numbers[numbers.length - 2]), y: Number(numbers[numbers.length - 1]) } : undefined
}

/** Cap particle speed while making higher power visibly faster. */
export function getFlowDuration(power: number) {
  return `${Math.max(0.8, 2.8 - Math.min(Math.abs(power), 3000) / 1500).toFixed(2)}s`
}
