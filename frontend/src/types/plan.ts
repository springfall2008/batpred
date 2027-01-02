export type PlanReason = {
  code: string
  params: Record<string, unknown>
}

export type PlanRow = {
  time: string
  slot_minute: number

  import_rate: number
  export_rate: number

  import_rate_adjusted: number
  export_rate_adjusted: number
  import_rate_adjust_type?: string
  export_rate_adjust_type?: string
  // The import rate is lowered by a planned smart-charge dispatch
  import_rate_dispatch?: boolean
  rate_event_type?: 'octopus_power_down' | 'octopus_power_up' | 'octopus_happy_hour' | 'octopus_free_electricity' | 'axle_import' | 'axle_export' | 'axle_event' | 'energy_event'
  rate_color_import?: string
  rate_color_export?: string
  // Set when the car pays a different import rate from the house in this slot
  rate_split?: boolean
  car_rate?: number | null
  car_rate_color?: string | null

  state: string
  /**
   * Legacy Predbat exposes two state labels when a slot is split between
   * charging and exporting. The modern table uses these to display both
   * planned actions instead of only the final state.
   */
  state_text?: string
  state2_text?: string | null
  state_target: string
  state_override: string

  reasons: PlanReason[]

  pv_forecast: number
  pv_forecast10?: number
  load_forecast: number
  load_forecast10?: number
  load_color?: string
  // White when there is too little solar to mark, lilac when the plan holds solar back
  pv_color?: string
  clipped?: number
  /** Curtailment calls for the slot (curtail_on_negative_export_price), live plan only */
  curtail_export?: 'off' | 'filling' | 'block'
  curtail_solar?: 'off' | 'headroom' | 'off_full'
  // Grid export energy in this slot (kWh)
  export_kwh?: number
  // Average power in this slot (kW): battery is positive when discharging, grid when importing
  battery_power?: number
  grid_power?: number
  extra_load?: string
  show_limit?: string

  car_charging?: number
  car_charging_cancelled?: number

  iboost?: number
  iboost_change?: number
  iboost_color?: string

  soc_percent: number
  soc_change: number
  alert?: boolean

  cost_change: number
  total_cost: number
  cost_color?: string

  carbon_intensity?: number
  carbon_change?: number
  total_carbon?: number
  carbon_intensity_color?: string
  carbon_color?: string

  description: string

  // This slot's values in each other scenario, in Plan.scenario_fields order. A scenario that matches the row throughout is left out.
  scenarios?: Record<string, number[]>

  // Supplier billing, on History views only once Octopus/Kraken has published the half-hourly bill (major currency unit)
  billed?: number | null
  billed_buckets?: Record<string, { kwh: number; cost: number }> | null
  billing_diff?: number | null
  billing_pending_export?: boolean
  billing_event?: string | null
  billing_credit?: 'credited' | 'pending' | null
  billing_axle?: number | null
  billing_saving?: number | null
  billing_saving_value?: number | null
}

export type BillingSummary = {
  predbat_cost: number
  billed_cost: number
  diff: number
  credits: number
  credits_pending: number
  axle: number
  axle_slots: number
  saving_slots: number
  saving_points: number
  saving_value: number
  saving_awarded: number | null
  saving_awarded_value: number | null
  saving_points_valued: boolean
  saving_awarded_pending: number
  standing_predbat: number
  standing_billed: number
  import_kwh: [number | null, number | null]
  export_kwh: [number | null, number | null]
  billed_until: string | null
  missing_slots: number
  export_pending_slots: number
  import_only: boolean
  supplier?: string | null
}

export type Plan = {
  timestamp?: string | null
  timezone?: string
  rows: PlanRow[]
  reason_templates: Record<string, string>
  currency_symbols?: string | string[]
  currency_code?: string | null

  soc: number
  soc_max: number
  mode: string
  plan_debug?: boolean
  plan_daily_cost?: boolean
  // Battery cycle cost per kWh, in the minor currency unit
  metric_battery_cycle?: number
  num_cars: number
  iboost_enable?: boolean
  carbon_enable?: boolean
  car_charging_from_battery: boolean
  car_energy_reported_load: boolean
  description?: string[]
  scenario_fields?: string[]
  scenario_names?: Record<string, string>
  history_events?: string[]
  billing_summary?: BillingSummary
  totals?: {
    total_cost: number
    pv_forecast: number
    load_forecast: number
    soc_percent: number
    clipped?: number
    extra_load?: number
    car_charging?: number
    iboost?: number
    carbon_intensity?: number
    total_carbon?: number
  }
}

export type DebugSnapshot = {
  id: string
  timestamp: string
}

export type PlanData = {
  unchanged: boolean
  plan: Plan
  yesterday: Plan | null
  baseline: Plan | null
  overrides: PlanOverrides
  overrides_hash: string
  history_days?: string[]
  history_day_events?: Record<string, string[]>
}

export type ManualRateOverride = {
  minutes: number
  rate: number
}

export type ManualLoadOverride = {
  minutes: number
  adjustment: number
}

export type ManualSocOverride = {
  minutes: number
  target: number
}

export type PlanOverrides = {
  manual_charge_times: number[]
  manual_export_times: number[]
  manual_freeze_charge_times: number[]
  manual_freeze_export_times: number[]
  manual_demand_times: number[]

  manual_import_rates: ManualRateOverride[]
  manual_export_rates: ManualRateOverride[]
  manual_load_adjust: ManualLoadOverride[]

  manual_soc: ManualSocOverride[]
  // The most charge the battery should hold at the slot, where manual_soc is the least
  manual_soc_max: ManualSocOverride[]
}
