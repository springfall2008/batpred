import type { PlanData } from '../types/plan'

export type PlanDataResponse = Partial<PlanData> & Pick<PlanData, 'unchanged' | 'overrides_hash'>

/** Keep the last complete plan when Predbat returns its compact unchanged response. */
export function resolvePlanData(response: PlanDataResponse, cached: PlanData | null): PlanData | null {
  if (response.unchanged) return cached?.plan ? cached : null
  return response.plan ? response as PlanData : null
}

/** Query for /api/plan_data that lets Predbat answer "unchanged" when the cached plan is still current. */
export function planDataQuery(cached: PlanData | null): string {
  if (!cached?.plan) return ''
  // Same rule as the server: the newest of the three snapshots by time, as text would sort wrongly when the clocks go back.
  const newest = [cached.plan.timestamp, cached.yesterday?.timestamp, cached.baseline?.timestamp]
    .filter((value): value is string => Boolean(value))
    .reduce<string | null>((latest, value) => latest === null || Date.parse(value) > Date.parse(latest) ? value : latest, null)
  if (!newest) return ''
  return '?' + new URLSearchParams({ newest_timestamp: newest, overrides_hash: cached.overrides_hash ?? '' })
}
