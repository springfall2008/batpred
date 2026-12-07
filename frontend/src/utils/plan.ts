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
