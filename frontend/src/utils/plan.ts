import type { Plan, PlanRow } from '../types/plan'

export type PlanView = 'plan' | 'yesterday' | 'baseline'

export function selectPlanView(
  view: PlanView,
  plan: Plan,
  yesterday: Plan | null,
  baseline: Plan | null
) {
  return view === 'plan' ? plan : view === 'yesterday' ? yesterday : baseline
}

export function shouldShowPlanDebug(view: PlanView, plan: Plan, dashboardDebugEnabled: boolean) {
  return view === 'plan' && (dashboardDebugEnabled || plan.plan_debug === true)
}

export function isCarCharging(row: PlanRow) {
  return (row.car_charging ?? 0) > 0.001
}

/**
 * Predbat retains "Demand" as the raw state while a charging car protects the
 * battery from discharging. The structured reason is the authoritative
 * user-facing action for that row.
 */
export function getEffectivePlanState(row: PlanRow): string {
  return row.reasons?.some((reason) => reason.code === 'hold_for_car')
    ? 'Hold for car'
    : row.state
}

/**
 * A car-charging hold can occupy the first part of a slot that subsequently
 * exports. The raw state keeps only the final export action, so consumers
 * need the structured reason to preserve both visible actions.
 */
export function hasCarHoldBeforeExport(row: PlanRow) {
  return row.reasons?.some((reason) => reason.code === 'hold_for_car_before_export') ?? false
}

export function isCarBatteryProtected(row: PlanRow, plan: Plan) {
  return isCarCharging(row) && !plan.car_charging_from_battery && plan.car_energy_reported_load
}

/** The slot's solar/export curtailment call (issue #3986) as a short label, or null when there is none. */
export function getCurtailLabel(row: Pick<PlanRow, 'curtail_export' | 'curtail_solar'>): string | null {
  if (row.curtail_solar === 'off_full') return 'Solar off'
  if (row.curtail_solar === 'headroom') return 'Solar limited'
  if (row.curtail_export === 'block') return 'Curtail export'
  if (row.curtail_export === 'filling') return 'Fill, then curtail'
  return null
}

export type CurtailPeriod = { label: string, start: Date, end: Date }

/** Merge consecutive rows with the same curtailment call into periods; each row lasts until the next starts. */
export function getCurtailPeriods(rows: PlanRow[], slotDuration: number): CurtailPeriod[] {
  const periods: CurtailPeriod[] = []
  rows.forEach((row, index) => {
    const label = getCurtailLabel(row)
    if (!label) return
    const start = new Date(row.time)
    const end = index < rows.length - 1 ? new Date(rows[index + 1].time) : new Date(start.getTime() + slotDuration)
    const last = periods[periods.length - 1]
    if (last && last.label === label && last.end.getTime() === start.getTime()) {
      last.end = end
    } else {
      periods.push({ label, start, end })
    }
  })
  return periods
}

export type SocBoundaries = { low: number; medium: number }

/** The theme's default SOC boundaries (DEFAULT_THEME in hooks/useThemeSettings.ts), for tables shown without UI Settings. */
export const DEFAULT_SOC_BOUNDARIES: SocBoundaries = { low: 20, medium: 50 }

/** Theme colour for a state of charge: the user's battery low/medium/high colours and boundaries (UI Settings). */
export function getSocColour(soc: number, boundaries: SocBoundaries) {
  if (soc <= boundaries.low) {
    return 'var(--color-battery-low)'
  }

  if (soc <= boundaries.medium) {
    return 'var(--color-battery-medium)'
  }

  return 'var(--color-battery-high)'
}

/*
 * Whether a click on a past slot opens its explanation. A mouse hover or
 * keyboard focus already shows it in the tooltip, so there a click changes
 * nothing. The sheet layout hides that tooltip, and a finger or pen tap
 * cannot hover (iOS does not even focus a tapped button), so a tap opens the
 * same text in the action menu instead, which hides the tooltip while open.
 * A keyboard click has no pointer (detail 0), whatever pointer came before.
 */
export function pastSlotClickOpensExplanation(sheetLayout: boolean, pointerType: string, clickDetail: number): boolean {
  return sheetLayout || (clickDetail > 0 && pointerType !== '' && pointerType !== 'mouse')
}
