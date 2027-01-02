export type PowerFlowData = {
  updated_at?: number | null
  grid_power: number
  battery_power: number
  pv_power: number
  load_power: number
  house_power: number
  // Load, grid and battery power sensors are all set up
  losses_available?: boolean

  soc_percent: number

  grid_importing: boolean
  battery_charging: boolean
  battery_discharging: boolean
  pv_generating: boolean
  sun_state: string | null
  location?: { latitude: number; longitude: number } | null
  carbon_available?: boolean | null
  currency_symbols?: string | string[]
  currency_code?: string | null
  pv_forecast_today: number | null

  totals: {
    load_today: number | null
    pv_today: number | null
    import_today: number | null
    export_today: number | null
    cost_today: number
  }

  weather: {
    state: string | null
    temperature: number | null
    temperature_unit: string
    cloud_coverage?: number | null
    wind_speed?: number | null
    wind_speed_unit?: string | null
    wind_bearing?: number | null
  } | null

  car: {
    configured: boolean
    power: number
    inside_clamp: boolean
    charging: boolean
    status: string | null
    soc: number | null
    energy_today: number | null
    cars?: { name?: string | null; status: string | null; soc: number | null; charging?: boolean | null; plugged?: boolean | null }[]
  }

  ashp: {
    power: number | null
    status: string | null
    energy_today: number | null
    internal_temperature: number | null
    hot_water_temperature: number | null
  } | null
}
