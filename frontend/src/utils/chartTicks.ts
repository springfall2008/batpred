import type { Scale } from 'chart.js'

import { formatPlanTime, planDateKey, planMidnight } from './planTime'

const MINUTE = 60_000
const DAY = 24 * 60 * MINUTE
const STEPS = [1, 5, 10, 15, 30, 60, 120, 180, 360, 720].map((minutes) => minutes * MINUTE)
  .concat([1, 2, 5, 7, 14, 30, 60, 90, 180, 365].map((days) => days * DAY))
const MOST_TICKS = 9
const LABEL_WIDTH = 55

/** The round clock times between two instants, in the given time zone: whole hours where they fit, or whole days. */
export function timeTicks(min: number, max: number, timezone?: string, smallest = 0, most = MOST_TICKS): number[] {
  if (!(max > min)) return []
  const step = STEPS.find((candidate) => candidate >= smallest && Math.floor((max - min) / candidate) < most) ?? STEPS[STEPS.length - 1]
  const ticks: number[] = []
  if (step >= DAY) {
    const days = step / DAY
    // Counted from a fixed day, so the marks stay put while the chart is panned
    const first = Date.parse(planDateKey(min, timezone)) / DAY
    for (let day = Math.ceil(first / days) * days; ; day += days) {
      const midnight = planMidnight(min, timezone, day - first)
      if (midnight > max) return ticks
      if (midnight >= min) ticks.push(midnight)
    }
  }
  // Read off the local clock, so the marks stay on whole hours after the clocks change
  const every = Math.min(step, 15 * MINUTE)
  for (let time = Math.ceil(min / every) * every; time <= max; time += every) {
    const [hour, minute] = formatPlanTime(time, timezone, { hour: '2-digit', minute: '2-digit', hourCycle: 'h23' }).split(':').map(Number)
    if ((hour * 60 + minute) % (step / MINUTE) === 0) ticks.push(time)
  }
  return ticks
}

/** A time axis's afterBuildTicks: puts its marks on round clock times, also while zoomed, with fewer on a narrow chart. */
export function roundTimeTicks(timezone?: string, wholeDays = false) {
  return (scale: Scale) => {
    const most = Math.min(MOST_TICKS, Math.max(3, Math.floor(scale.width / LABEL_WIDTH)))
    scale.ticks = timeTicks(scale.min, scale.max, timezone, wholeDays ? DAY : 0, most).map((value) => ({ value }))
  }
}
