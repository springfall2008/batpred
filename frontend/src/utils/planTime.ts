let lastZone: string | undefined
let supportedZone: string | undefined

export function resolvePlanTimeZone(timezone?: string) {
  if (!timezone || timezone === lastZone) return timezone ? supportedZone : undefined

  try {
    new Intl.DateTimeFormat('en-GB', { timeZone: timezone })
    supportedZone = timezone
  } catch (error) {
    if (!(error instanceof RangeError)) throw error
    supportedZone = undefined
  }
  lastZone = timezone
  return supportedZone
}

// Building an Intl.DateTimeFormat costs ~80x a format() call, and the plan table formats several times per row.
// shortcut: a cached browser-zone formatter keeps the zone the page loaded with; reload after changing the device's zone.
const formatters = new Map<string, Intl.DateTimeFormat>()

function planFormatter(timezone: string | undefined, options: Intl.DateTimeFormatOptions) {
  const resolved = { ...options, timeZone: resolvePlanTimeZone(timezone) }
  const key = JSON.stringify(resolved)
  let formatter = formatters.get(key)
  if (!formatter) {
    formatter = new Intl.DateTimeFormat('en-GB', resolved)
    formatters.set(key, formatter)
  }
  return formatter
}

export function formatPlanTime(value: string | number | Date, timezone: string | undefined, options: Intl.DateTimeFormatOptions) {
  return planFormatter(timezone, options).format(new Date(value))
}

export function planDateKey(value: string | number | Date, timezone?: string) {
  const parts = planFormatter(timezone, { year: 'numeric', month: '2-digit', day: '2-digit' }).formatToParts(new Date(value))
  const part = (type: string) => parts.find((item) => item.type === type)?.value
  return `${part('year')}-${part('month')}-${part('day')}`
}

/** The instant of midnight in the plan's zone, dayOffset days from the day that holds value. */
export function planMidnight(value: string | number | Date, timezone?: string, dayOffset = 0): number {
  const [year, month, day] = planDateKey(value, timezone).split('-').map(Number)
  const wanted = Date.UTC(year, month - 1, day + dayOffset)
  const wantedDay = new Date(wanted).toISOString().slice(0, 10)
  let instant = wanted
  // Two passes: the zone's offset at the first guess can differ from the one at midnight when the clocks change.
  for (let pass = 0; pass < 2; pass++) {
    const clock = planFormatter(timezone, { hour: '2-digit', minute: '2-digit', second: '2-digit', hourCycle: 'h23' }).format(new Date(instant))
    const next = instant + wanted - Date.parse(`${planDateKey(instant, timezone)}T${clock}Z`)
    // Where the clocks skip midnight itself the day starts at 01:00, which the first pass finds and the second would step back from
    if (pass && planDateKey(next, timezone) < wantedDay) break
    instant = next
  }
  return instant
}

export function planHour(value: string | number | Date, timezone?: string) {
  return Number(planFormatter(timezone, { hour: '2-digit', hourCycle: 'h23' }).format(new Date(value)))
}
