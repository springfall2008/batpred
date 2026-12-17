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

/**
 * Debug columns follow switch.predbat_plan_debug (HTML Plan Debug), as the classic plan does,
 * not the developer switch.predbat_debug_enable.
 */
export function shouldShowPlanDebug(view: PlanView, plan: Plan) {
  return view === 'plan' && plan.plan_debug === true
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
