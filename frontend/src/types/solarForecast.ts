/** A forecast figure in each published version: before calibration, 10% and 90% likelihood, and calibrated. */
export type SolarForecastTotals = {
  total: number | null
  total10: number | null
  total90: number | null
  totalCL: number | null
}

export type SolarForecastDay = SolarForecastTotals & {
  entity_id: string
  offset: number
  date: string
  slots: { period_start: string; pv_estimate: number; pv_estimate10: number; pv_estimate90: number; pv_estimateCL: number }[]
  /** Today only: the energy forecast up to the present, in kWh, left out when the forecast misses the morning, and the power forecast for the present slot, in kW. */
  so_far?: SolarForecastTotals
  now?: SolarForecastTotals
  /** Today only: the hours with sun, as average kW. generated is null for hours still to come, or without a reading. */
  hours?: { start: string; forecast: number; generated: number | null }[]
}

export type SolarForecastData = {
  /** Whether the plan uses the calibrated figures. */
  calibrated: boolean
  /** Whether Predbat has a sensor for the solar generated today. */
  measured: boolean
  days: SolarForecastDay[]
}
