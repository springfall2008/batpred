export type TimestampSeries = Record<string, number>

/** The low and high forecast around each value. Both are the value itself where there is no range. */
export type TimestampRangeSeries = Record<string, [number, number]>

export type BatteryChartSeries = {
  actual: TimestampSeries
  optimized: TimestampSeries
  base: TimestampSeries
  base10: TimestampSeries
  optimized10: TimestampSeries
  predicted_h1: TimestampSeries
  predicted_h8: TimestampSeries
  charge_limit_base: TimestampSeries
  charge_limit_optimized: TimestampSeries
  export_limit_optimized: TimestampSeries
  record: TimestampSeries
}

export type BatteryChartData = {
  chart: 'battery'
  ready: boolean
  generated_at: string
  soc_max: number
  /** Each battery's own SoC in %, only sent with more than one inverter. */
  inverters?: { id: number; data: TimestampSeries }[]
  series: BatteryChartSeries
}

export type PowerChartSeries = {
  battery: TimestampSeries
  solar: TimestampSeries
  /** The solar forecast less what the plan expects to lose to the inverter or export limit. */
  solar_after_clipping: TimestampSeries
  grid: TimestampSeries
  load: TimestampSeries
  iboost_energy: TimestampSeries
}

export type PowerChartData = {
  chart: 'power'
  ready: boolean
  generated_at: string
  series: PowerChartSeries
  /** Measured power since midnight, with the forecast's signs. A sensor with no recorded history is empty. */
  actual?: Partial<Record<'battery' | 'solar' | 'grid' | 'load', TimestampSeries>>
}

export type CostChartSeries = {
  actual: TimestampSeries
  actual_import: TimestampSeries
  actual_export: TimestampSeries
  base: TimestampSeries
  optimized: TimestampSeries
  base10: TimestampSeries
  optimized10: TimestampSeries
}

export type CostChartData = {
  chart: 'cost'
  ready: boolean
  generated_at: string
  currency_symbol: string
  currency_unit: string
  currency_code?: string | null
  series: CostChartSeries
}

export type RatesChartSeries = {
  import: TimestampSeries
  export: TimestampSeries
  /** Empty when no rate source gave a range. */
  import_range: TimestampRangeSeries
  export_range: TimestampRangeSeries
  gas: TimestampSeries
  actual_hourly: TimestampSeries
  actual_today: TimestampSeries
}

export type RatesChartData = {
  chart: 'rates'
  ready: boolean
  generated_at: string
  currency_symbol: string
  currency_unit: string
  series: RatesChartSeries
}

export type InDayChartSeries = {
  actual: TimestampSeries
  predicted: TimestampSeries
  adjusted: TimestampSeries
  adjustment_factor: TimestampSeries
}

export type InDayChartData = {
  chart: 'inday'
  ready: boolean
  generated_at: string
  series: InDayChartSeries
}

export type SolarChartSeries = {
  actual: TimestampSeries
  forecast_history: TimestampSeries
  forecast_history_calibrated: TimestampSeries
  forecast: TimestampSeries
  forecast_low: TimestampSeries
  forecast_high: TimestampSeries
  forecast_calibrated: TimestampSeries
  energy_actual: TimestampSeries
  energy_forecast: TimestampSeries
}

export type SolarChartData = {
  chart: 'solar'
  ready: boolean
  generated_at: string
  series: SolarChartSeries
}

export type SavingsChartSeries = {
  daily_predbat: TimestampSeries
  daily_pv_battery: TimestampSeries
  daily_cost: TimestampSeries
  total_predbat: TimestampSeries
  total_pv_battery: TimestampSeries
}

export type SavingsChartData = {
  chart: 'savings'
  ready: boolean
  generated_at: string
  currency_symbol: string
  currency_code?: string | null
  totals: {
    predbat: number
    pv_battery: number
  }
  series: SavingsChartSeries
}

export type BatteryDegradationInverter = {
  id: number
  nominal: TimestampSeries
  calculated: TimestampSeries
  degradation: TimestampSeries
}

export type BatteryDegradationChartData = {
  chart: 'degradation'
  ready: boolean
  generated_at: string
  automatic_scaling: boolean
  inverters: BatteryDegradationInverter[]
}

export type MarginalCostLevel = {
  id: string
  label: string
  kwh: number
  current_cost: number | null
  cheap: boolean
  moderate: boolean
  series: TimestampSeries
  /** The cost in each of the chart's forecast windows. */
  forecast?: (number | null)[]
}

/** The forecast windows on their own, for the heatmaps. Rates are in the minor currency unit per kWh. */
export type MarginalCostWindows = {
  /** Each window's start as HH:MM. */
  times: string[]
  grid_import: (number | null)[]
  grid_export: (number | null)[]
  range_min: number
  range_max: number
}

export type MarginalCostsChartData = {
  chart: 'marginal'
  ready: boolean
  generated_at: string
  currency_unit: string
  levels: MarginalCostLevel[]
  windows?: MarginalCostWindows
  grid_import: TimestampSeries
  grid_export: TimestampSeries
}

export type CarbonChartData = {
  chart: 'carbon'
  ready: boolean
  generated_at: string
  series: {
    actual: TimestampSeries
    base: TimestampSeries
    optimized: TimestampSeries
    intensity: TimestampSeries
  }
}

export type LoadMlChartData = {
  chart: 'loadml'
  ready: boolean
  generated_at: string
  car_configured: boolean
  series: {
    energy_actual: TimestampSeries
    energy_predicted_h1: TimestampSeries
    energy_predicted_h8: TimestampSeries
    energy_forecast: TimestampSeries
    power_actual: TimestampSeries
    power_actual_less_car: TimestampSeries
    car_power: TimestampSeries
    power_forecast: TimestampSeries
    power_history: TimestampSeries
    power_history_h1: TimestampSeries
    power_history_h8: TimestampSeries
    pv_actual: TimestampSeries
    pv_forecast: TimestampSeries
    temperature: TimestampSeries
  }
}

/** A null value is a gap: PredHeat's heating target while the heating is off. */
export type PredheatSeries = Record<string, number | null>

export type PredheatChartData = {
  chart: 'predheat' | 'predheat_cost' | 'predheat_calibration'
  ready: boolean
  enabled: boolean
  generated_at: string
  /** The unit of everything but the energy series, which are in kWh. */
  unit: string | null
  series: Record<string, PredheatSeries>
}

export type CurvesChartData = {
  chart: 'curves'
  ready: boolean
  max_rate: number
  grids: Array<{
    kind: string
    state?: string
    attributes: Record<string, unknown>
    soc: number[]
    temperature: number[]
    z: number[][]
    evidence: number[][]
    table: { soc: number[], temperature: number[] | null, rows: number[][] }
  }>
}

export type PvCalibrationChartData = {
  chart: 'pv_calibration'
  ready: boolean
  state: 'On' | 'Off' | 'Waiting' | null
  /** The status table: each label and its value, which may be blank. */
  rows: [string, string][]
  description: string
  /** Why there is nothing to draw, when there is not. */
  message: string | null
  slots: {
    /** Minute of the day, actual / forecast, forecast kWh and the day's weight. */
    points: [number, number, number, number][]
    raw_adj: Record<string, number>
    adj: Record<string, number>
    evidence_minutes: number[]
  } | null
  days: {
    /** Day as YYYY-MM-DD, actual / forecast, forecast kWh and whether it was a down day. */
    points: [string, number | null, number, boolean][]
    raw_total: number
    total: number
  } | null
  bands: { time: string; forecast_kwh: number; actual_kwh: number; unshrunk: number; applied: number; points: number }[] | null
}

export type ChartData = PvCalibrationChartData | BatteryChartData | PowerChartData | CostChartData | RatesChartData | InDayChartData | SolarChartData | SavingsChartData | BatteryDegradationChartData | MarginalCostsChartData | CarbonChartData | LoadMlChartData | PredheatChartData | CurvesChartData
