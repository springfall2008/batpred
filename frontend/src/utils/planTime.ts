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

export function formatPlanTime(value: string | number | Date, timezone: string | undefined, options: Intl.DateTimeFormatOptions) {
  return new Intl.DateTimeFormat('en-GB', { ...options, timeZone: resolvePlanTimeZone(timezone) }).format(new Date(value))
}

export function planDateKey(value: string | number | Date, timezone?: string) {
  const parts = new Intl.DateTimeFormat('en-GB', { year: 'numeric', month: '2-digit', day: '2-digit', timeZone: resolvePlanTimeZone(timezone) }).formatToParts(new Date(value))
  const part = (type: string) => parts.find((item) => item.type === type)?.value
  return `${part('year')}-${part('month')}-${part('day')}`
}

export function planHour(value: string | number | Date, timezone?: string) {
  return Number(new Intl.DateTimeFormat('en-GB', { hour: '2-digit', hourCycle: 'h23', timeZone: resolvePlanTimeZone(timezone) }).format(new Date(value)))
}
