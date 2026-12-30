export type HousePoint = { x: number; y: number }
export type HousePositions = Record<'cardGrid' | 'cardSolar' | 'cardHome' | 'cardBattery' | 'cardCar' | 'cardHeatPump' | 'solarStart' | 'solarBend' | 'solarEnd' | 'homeStart' | 'homeBend' | 'homeEnd' | 'gridStart' | 'gridBend' | 'gridEnd' | 'carStart' | 'carBend' | 'carEnd', HousePoint>
export type HouseSettings = { images: string[]; positions: HousePositions | null }

export const DEFAULT_HOUSE_POSITIONS: HousePositions = {
  cardGrid: { x: 1430, y: 480 }, cardSolar: { x: 920, y: 355 }, cardHome: { x: 765, y: 690 },
  cardBattery: { x: 1188, y: 680 }, cardCar: { x: 792, y: 705 }, cardHeatPump: { x: 1125, y: 760 },
  solarStart: { x: 920, y: 355 }, solarBend: { x: 1180, y: 500 }, solarEnd: { x: 1180, y: 663 },
  homeStart: { x: 1180, y: 690 }, homeBend: { x: 1026, y: 515 }, homeEnd: { x: 775, y: 680 },
  gridStart: { x: 1200, y: 700 }, gridBend: { x: 1430, y: 700 }, gridEnd: { x: 1430, y: 480 },
  carStart: { x: 1180, y: 690 }, carBend: { x: 792, y: 705 }, carEnd: { x: 792, y: 870 }
}

export const HOUSE_VARIANTS = ['day-house', 'day-car', 'day-heat-pump', 'day-car-heat-pump', 'day-house-snow', 'day-car-snow', 'day-heat-pump-snow', 'day-car-heat-pump-snow', 'night-house', 'night-car', 'night-heat-pump', 'night-car-heat-pump', 'night-house-snow', 'night-car-snow', 'night-heat-pump-snow', 'night-car-heat-pump-snow'] as const
// Saved positions apply to the built-in artwork only while no image is uploaded, as they were fitted to the uploads otherwise (#6786)
export const activeHousePositions = (positions: HousePositions | null, customImage: boolean, anyCustomImage: boolean) =>
  customImage ? positions ?? DEFAULT_HOUSE_POSITIONS : anyCustomImage ? null : positions
// Only the variations Overview can pick for this system (getOverviewSceneKey); an unknown (undefined) feature keeps both, and uploaded variations always stay
export const availableHouseVariants = (images: string[], hasCar?: boolean, hasHeatPump?: boolean) =>
  (HOUSE_VARIANTS as readonly string[]).filter(name => images.includes(name) || ((hasCar === undefined || name.includes('car') === hasCar) && (hasHeatPump === undefined || name.includes('heat-pump') === hasHeatPump)))
export const HOUSE_SETTINGS_EVENT = 'predbat-house-settings-changed'
export const houseImageUrl = (variant: string) => `../api/house/image/${encodeURIComponent(variant)}`
export function housePointFromPointer(x: number, y: number, bounds: { left: number; top: number; width: number; height: number }): HousePoint {
  return {
    x: Math.max(0, Math.min(1500, Math.round((x - bounds.left) / bounds.width * 1500))),
    y: Math.max(0, Math.min(1200, Math.round((y - bounds.top) / bounds.height * 1200)))
  }
}
export async function loadHouseSettings(): Promise<HouseSettings> {
  const response = await fetch('../api/house', { cache: 'no-store' })
  if (!response.ok) throw new Error(`HTTP ${response.status}`)
  return response.json() as Promise<HouseSettings>
}
