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

/**
 * Zooms the Detailed Plan table so it fits its scroll box (Fit to width), and returns the zoom used.
 */
export function fitTableToWidth(scroll: Pick<HTMLElement, 'clientWidth' | 'scrollWidth'>, table: Pick<HTMLElement, 'offsetWidth' | 'style'>): number {
  table.style.zoom = '1'
  let zoom = Math.min(1, scroll.clientWidth / table.offsetWidth)
  table.style.zoom = String(zoom)
  // Safari doesn't shrink text exactly in proportion, so correct from the measured overflow
  for (let step = 0; step < 3 && scroll.scrollWidth > scroll.clientWidth; step++) {
    // A pixel to spare, so a rounded-up scrollWidth can't leave the last step a pixel over
    zoom *= (scroll.clientWidth - 1) / scroll.scrollWidth
    table.style.zoom = String(zoom)
  }
  // The action menu and pop-ups sit inside the table, so they undo the zoom to stay readable
  table.style.setProperty('--plan-fit-zoom', String(zoom))
  return zoom
}
