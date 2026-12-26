type Point = { x: number; y: number }

export type DecorationSeason = 'christmas' | 'halloween' | 'two-moons'

/** Which decorations the Overview house wears, by the browser's clock: a second moon on 4 May, Halloween from 27 to 31 October and Christmas from 1 to 31 December each year, otherwise none. */
export function getDecorationSeason(now: Date): DecorationSeason | null {
  if (now.getMonth() === 4 && now.getDate() === 4) return 'two-moons'
  if (now.getMonth() === 9 && now.getDate() >= 27) return 'halloween'
  return now.getMonth() === 11 ? 'christmas' : null
}

/** The evening the fireworks belong to, by the browser's clock: 31 October, 5 November or 31 December, from the afternoon to 1am the next day, otherwise null. The caller checks that it is dark. */
export function getFireworkEvening(now: Date): Date | null {
  const evening = new Date(now.getTime() - 60 * 60 * 1000)
  return evening.getHours() >= 12 && ['10-31', '11-5', '12-31'].includes(`${evening.getMonth() + 1}-${evening.getDate()}`) ? evening : null
}

/** Bulb positions evenly spaced along each straight run of a wire, with one at every corner. */
export function lightsAlong(corners: Point[], spacing: number): Point[] {
  return corners.flatMap((start, index) => {
    const end = corners[index + 1]
    if (!end) return [start]
    const count = Math.max(1, Math.round(Math.hypot(end.x - start.x, end.y - start.y) / spacing))
    return Array.from({ length: count }, (_, step) => ({
      x: Math.round(start.x + (end.x - start.x) * step / count),
      y: Math.round(start.y + (end.y - start.y) * step / count)
    }))
  })
}
