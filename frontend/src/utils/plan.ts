import type { DebugSnapshot, Plan, PlanOverrides, PlanRow } from '../types/plan'

/** For plans that can only be read. */
export const EMPTY_OVERRIDES: PlanOverrides = {
  manual_charge_times: [], manual_export_times: [], manual_freeze_charge_times: [],
  manual_freeze_export_times: [], manual_demand_times: [], manual_import_rates: [],
  manual_export_rates: [], manual_load_adjust: [], manual_soc: [], manual_soc_max: []
}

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
 * Debug columns show when Show debug is on in this browser, or for everyone while switch.predbat_plan_debug
 * (HTML Plan Debug) is on. The developer switch.predbat_debug_enable has no effect on them.
 */
export function shouldShowPlanDebug(view: PlanView, plan: Plan) {
  return view === 'plan' && (plan.plan_debug === true || storedPlanOption('predbat-plan-debug') === 'on')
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

/** How far ahead of the current slot the server accepts overrides (MANUAL_TIME_MAX_MINUTES in const.py). */
export const OVERRIDE_LIMIT_MS = 48 * 60 * 60 * 1000

/**
 * When each slot starts, which identifies it from one plan to the next. The current slot's `time` can't: it is the time the plan was made,
 * so it moves every 5 minutes. `slot_minute` is always the slot's start, and the last row's `time` says when that is.
 */
export function slotStarts(rows: Pick<PlanRow, 'time' | 'slot_minute'>[]): number[] {
  const last = rows.at(-1)
  return last ? rows.map((row) => Date.parse(last.time) + (row.slot_minute - last.slot_minute) * 60 * 1000) : []
}

/** Slots being batch selected, by slotStarts() value. While `period` is set, the next slot picked ends a period that starts at `anchor`. */
export type SlotBatch = { times: number[]; anchor: number; period: boolean }

/**
 * The batch after a slot is picked: `range` (shift-click) or a pending period adds every slot from the last one picked, otherwise the slot toggles.
 * `available` holds the times that can be changed, in plan order; an anchor that has since passed can't start a range.
 */
export function pickBatchSlot(batch: SlotBatch, available: number[], time: number, range: boolean): SlotBatch {
  const from = available.indexOf(batch.anchor)
  const to = available.indexOf(time)
  if ((range || batch.period) && from >= 0 && to >= 0) {
    const span = available.slice(Math.min(from, to), Math.max(from, to) + 1)
    return { times: [...new Set([...batch.times, ...span])], anchor: time, period: false }
  }
  if (batch.times.includes(time)) {
    return { ...batch, times: batch.times.filter((item) => item !== time), period: false }
  }
  return { times: [...batch.times, time], anchor: time, period: false }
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
  setTableZoom(table, zoom)
  return zoom
}

/** Sets the plan table's zoom. The action menu and pop-ups sit inside the table, so they use the variable to undo it and stay readable. */
function setTableZoom(table: Pick<HTMLElement, 'style'>, zoom: number) {
  table.style.zoom = String(zoom)
  table.style.setProperty('--plan-fit-zoom', String(zoom))
}

/** Phones: PlanTable.css hides the action tooltip and shows the action menu as a bottom sheet. Keep the two in step. */
export const PHONE_QUERY = '(max-width: 700px)'

/** The choices on the Theme & UI page's Plan section by storage key, with the default first. */
const PLAN_OPTIONS = {
  'predbat-plan-view': ['table', 'cards'],
  // Not the old 'predbat-plan-colour-style' key: opening that page saved its default, dots, there even when nobody chose it
  'predbat-plan-colours': ['cells', 'dots', 'underline'],
  'predbat-plan-row-height': ['comfortable', 'compact'],
  'predbat-plan-table-width': ['content', 'page'],
  'predbat-plan-phone-layout': ['fit', 'scroll'],
  'predbat-plan-debug': ['off', 'on'],
  'predbat-plan-summary': ['on', 'off'],
  'predbat-plan-timeline': ['on', 'off'],
} as const

export type PlanOptionKey = keyof typeof PLAN_OPTIONS
export type PlanOption<K extends PlanOptionKey> = (typeof PLAN_OPTIONS)[K][number]

/** What was chosen for a plan option in this browser, or its default. */
export function storedPlanOption<K extends PlanOptionKey>(key: K): PlanOption<K> {
  const options: readonly PlanOption<K>[] = PLAN_OPTIONS[key]
  try {
    const stored = localStorage.getItem(key)
    return options.find((option) => option === stored) ?? options[0]
  } catch {
    return options[0]
  }
}

/** How far a pinch can enlarge the plan: twice its full size. */
const MAX_PINCH_ZOOM = 2

/**
 * Lets two fingers enlarge a plan shrunk by Fit to width, because Home Assistant's own page turns the browser's pinch zoom off.
 * `pinch` holds how many times larger than its fitted size the table is, so it outlives a refresh of the plan.
 * `onPinched` runs when the fingers lift. Returns a function that fits the table again and keeps the pinch, and one that stops listening.
 */
export function pinchToZoom(scroll: HTMLElement, table: HTMLElement, pinch: { current: number }, onPinched: () => void) {
  let fitted = 1
  let start: { distance: number; zoom: number; x: number; y: number } | null = null

  const fit = () => {
    const { scrollLeft, scrollTop } = scroll
    fitted = fitTableToWidth(scroll, table)
    if (pinch.current > 1) setTableZoom(table, Math.min(MAX_PINCH_ZOOM, fitted * pinch.current))
    scroll.classList.toggle('is-wide', pinch.current > 1)
    scroll.scrollLeft = scrollLeft
    scroll.scrollTop = scrollTop
  }

  const fingers = ({ touches: [one, two] }: TouchEvent) => ({
    distance: Math.hypot(one.clientX - two.clientX, one.clientY - two.clientY),
    x: (one.clientX + two.clientX) / 2,
    y: (one.clientY + two.clientY) / 2,
  })

  const onStart = (event: TouchEvent) => {
    start = null
    // Where the browser has zoomed the whole page itself, leave the pinch to it so the page can be zoomed out again
    if (event.touches.length !== 2 || (window.visualViewport?.scale ?? 1) > 1.01) return
    const { distance, x, y } = fingers(event)
    const box = table.getBoundingClientRect()
    const zoom = Number(table.style.zoom)
    start = { distance, zoom, x: (x - box.left) / zoom, y: (y - box.top) / zoom }
  }

  const onMove = (event: TouchEvent) => {
    if (!start || event.touches.length !== 2) return
    if (event.cancelable) event.preventDefault()
    const { distance, x, y } = fingers(event)
    const zoom = Math.min(MAX_PINCH_ZOOM, (start.zoom * distance) / start.distance)
    // Close to the fitted size counts as fitted, so pinching back in ends without a sliver to scroll
    pinch.current = zoom < fitted * 1.05 ? 1 : zoom / fitted
    const wide = pinch.current > 1
    setTableZoom(table, fitted * pinch.current)
    // The first time, the plan gets a scroll box, which may start off screen
    const wasWide = scroll.classList.contains('is-wide')
    if (scroll.classList.toggle('is-wide', wide) && !wasWide) scroll.scrollIntoView({ block: 'nearest', behavior: 'instant' })
    // Keep the slot that was between the fingers there
    const box = table.getBoundingClientRect()
    const left = box.left + start.x * fitted * pinch.current - x
    const top = box.top + start.y * fitted * pinch.current - y
    if (wide) scroll.scrollBy({ left, top, behavior: 'instant' })
    else window.scrollBy({ top, behavior: 'instant' })
  }

  const onEnd = () => {
    if (start) onPinched()
    start = null
  }

  // Not passive, or the browser scrolls or zooms the page as well
  scroll.addEventListener('touchstart', onStart, { passive: true })
  scroll.addEventListener('touchmove', onMove, { passive: false })
  scroll.addEventListener('touchend', onEnd)
  return {
    fit,
    stop: () => {
      scroll.removeEventListener('touchstart', onStart)
      scroll.removeEventListener('touchmove', onMove)
      scroll.removeEventListener('touchend', onEnd)
    },
  }
}

/**
 * What a plan cell shows in each scenario, one line each starting with the expected one, or '' when they all read the same.
 * valueOf turns a scenario's stored value into the one the cell shows.
 */
export function scenarioText(plan: Pick<Plan, 'scenario_fields' | 'scenario_names'>, row: Pick<PlanRow, 'scenarios'>, field: string, expected: number, format: (value: number) => string, valueOf: (value: number, scenario: string) => number = (value) => value): string {
  const index = plan.scenario_fields?.indexOf(field) ?? -1
  if (!row.scenarios || index < 0) return ''
  const shown = format(expected)
  const others = Object.entries(row.scenarios)
    .sort(([left], [right]) => left.localeCompare(right))
    .map(([scenario, values]) => ({ name: plan.scenario_names?.[scenario] ?? `PV${scenario}`, text: format(valueOf(values[index], scenario)) }))
  if (others.every(({ text }) => text === shown)) return ''
  return [`Expected ${shown}`, ...others.map(({ name, text }) => `${name} ${text}`)].join('\n')
}

/** The debug snapshot taken at a slot's start, if one was kept. Predbat stamps each with the start of its slot, so only an exact match (to the second) belongs to it. */
export function debugSnapshotAt(snapshots: DebugSnapshot[], time: string): DebugSnapshot | null {
  const start = Date.parse(time)
  return snapshots.find((snapshot) => Math.abs(Date.parse(snapshot.timestamp) - start) <= 1000) ?? null
}

/** The Detailed Plan columns that can be hidden, in table order, and whether each shows until the user chooses. */
export const PLAN_COLUMNS = [
  { key: 'export', label: 'Export', shown: true, phone: true },
  { key: 'pv', label: 'PV', shown: true, phone: false },
  { key: 'car', label: 'Car', shown: true, phone: false },
  { key: 'iboost', label: 'iBoost', shown: true, phone: false },
  { key: 'battery-power', label: 'Battery kW', shown: false, phone: false },
  { key: 'grid-power', label: 'Grid kW', shown: false, phone: false },
  { key: 'cost', label: 'Cost', shown: true, phone: true },
  { key: 'co2', label: 'CO₂ intensity', shown: true, phone: false },
  { key: 'co2-total', label: 'CO₂ total', shown: true, phone: false }
] as const

/** Local storage key for the choices, as JSON: { column key: shown }. */
export const PLAN_COLUMNS_KEY = 'predbat-plan-columns'

/** The columns ticked or unticked on the Theme & UI page. Only those that were changed. */
export function savedPlanColumns(): Record<string, unknown> {
  try {
    return { ...JSON.parse(localStorage.getItem(PLAN_COLUMNS_KEY) ?? 'null') }
  } catch {
    // Storage is disabled, or the choices are damaged: use the defaults
    return {}
  }
}

/** Whether each optional column shows: the saved choice, or its default, which is fewer columns on a phone to keep the text large. */
export function planColumnChoices(onPhone: boolean, saved = savedPlanColumns()): Record<string, boolean> {
  return Object.fromEntries(PLAN_COLUMNS.map(({ key, shown, phone }) => {
    const choice = saved[key]
    // A phone's cards have room for PV, over Load
    return [key, typeof choice === 'boolean' ? choice : onPhone ? phone || (key === 'pv' && storedPlanOption('predbat-plan-view') === 'cards') : shown]
  }))
}
