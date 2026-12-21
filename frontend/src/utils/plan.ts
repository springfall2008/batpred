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

export type ActionType = 'charge' | 'hold-charge' | 'freeze-charge' | 'export' | 'hold-export' | 'freeze-export' | 'hold-car' | 'hold-car-export' | 'hold-iboost' | 'no-charge' | 'demand' | 'unknown'

/** Translate Predbat's state names into the actions used by the plan views. */
export function getActionType(state: string): ActionType {
  switch (state) {
    case 'Chrg': return 'charge'
    case 'HoldChrg': return 'hold-charge'
    case 'FrzChrg': return 'freeze-charge'
    case 'Exp': return 'export'
    case 'HoldExp': return 'hold-export'
    case 'FrzExp': return 'freeze-export'
    case 'Hold for car':
    case 'Demand, Hold for car': return 'hold-car'
    case 'Hold for iBoost':
    case 'Demand, Hold for iBoost': return 'hold-iboost'
    case 'No Charge': return 'no-charge'
    case 'Demand': return 'demand'
    default: return 'unknown'
  }
}

/** Return the label for an action, using the caller's unknown-state label. */
export function getActionLabel(action: ActionType, unknown = 'Unknown'): string {
  switch (action) {
    case 'charge': return 'Charge'
    case 'hold-charge': return 'Hold Charge'
    case 'freeze-charge': return 'Freeze Charge'
    case 'export': return 'Export'
    case 'hold-export': return 'Hold Export'
    case 'freeze-export': return 'Freeze Export'
    case 'hold-car': return 'Hold for Car'
    case 'hold-car-export': return 'Hold for Car → Export'
    case 'hold-iboost': return 'Hold for iBoost'
    case 'no-charge': return 'No Charge'
    case 'demand': return 'Demand'
    default: return unknown
  }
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
