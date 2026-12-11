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
  return { home, car, heatPump, solarHome, solarBattery, solarGrid, batteryHome, batteryGrid, gridBattery, gridHome, gridCar }
}

/** Route the outside-clamp charger below the car, clear of the battery connection. */
export function gridToCarPath(grid: { x: number; y: number }, carEnd: { x: number; y: number }) {
  const bendY = carEnd.y <= 1100 ? carEnd.y + 100 : carEnd.y - 100
  return `M ${grid.x} ${grid.y} L ${grid.x} ${bendY} L ${carEnd.x} ${bendY} L ${carEnd.x} ${carEnd.y}`
}

/** Cap particle speed while making higher power visibly faster. */
export function getFlowDuration(power: number) {
  return `${Math.max(0.8, 2.8 - Math.min(Math.abs(power), 3000) / 1500).toFixed(2)}s`
}
