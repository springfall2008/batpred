import { formatMajorCurrency } from './currency'

/*
 * The What If tool. Its prices are UK ones, so money is always in pounds whatever currency
 * Predbat is set to.
 */

export type Tariff = { id: string, name: string, url: string }

type SolarConfig = { kwp?: number, panels?: number, panel_watts?: number, declination?: number, azimuth?: number, efficiency?: number }

export type AnnualConfig = {
  location?: { postcode?: string, latitude?: number, longitude?: number }
  export_limit_kw?: number
  solar?: SolarConfig | SolarConfig[]
  battery?: { size_kwh?: number, inverter_kw?: number, hybrid?: boolean }
  load?: { annual_kwh?: number, shape?: string, car_charging_kwh?: number, car_rate_kw?: number, octopus?: { account_id?: string } }
  tariff?: { import_octopus_url?: string, export_octopus_url?: string, dno_region?: string, standing_charge_p_per_day?: number }
  costs?: Record<string, number>
  year?: number
  samples_per_month?: number
  pv10_derate_fallback?: number
  debug?: boolean
  fast_mode?: boolean
}

/** What /api/annual returns: the saved configuration and the choices the form offers. */
export type AnnualSetup = {
  configured: boolean
  warnings: string[]
  /** `api_key` is a mask when a key is saved; the key itself is never sent. */
  octopus: { api_key: string, account_id: string }
  import_tariffs: Tariff[]
  export_tariffs: Tariff[]
  selected: { import: string, export: string, baseline: string }
  default_costs: Record<string, number>
  solar_kwp_soft_limit: number
  config: AnnualConfig
}

export type SolarArray = { id: number, mode: 'kwp' | 'panels', kwp: string, panels: string, panel_watts: string, declination: string, azimuth: string, efficiency: string }

/** The form as typed. Field names are the ones Predbat reads. */
export type AnnualForm = { fields: Record<string, string>, checks: Record<'battery_hybrid' | 'debug' | 'fast_mode', boolean>, arrays: SolarArray[] }

export const CUSTOM_TARIFF = 'custom'

let arrayId = 0
const text = (value: unknown, fallback: unknown = '') => String(value ?? fallback)

/** A solar array as the form shows it; with no configuration, a new blank one. */
export function solarArray(config: SolarConfig = {}): SolarArray {
  arrayId += 1
  return {
    id: arrayId,
    mode: config.panels ? 'panels' : 'kwp',
    kwp: text(config.kwp),
    panels: text(config.panels),
    panel_watts: text(config.panel_watts, 400),
    declination: text(config.declination, 35),
    azimuth: text(config.azimuth, 180),
    efficiency: text(config.efficiency, 0.95)
  }
}

/** Fill the form from the saved configuration. */
export function annualForm({ config, octopus, selected, default_costs }: AnnualSetup): AnnualForm {
  const { location = {}, battery = {}, load = {}, tariff = {}, costs = {}, solar = [] } = config
  return {
    fields: {
      postcode: text(location.postcode),
      latitude: text(location.latitude),
      longitude: text(location.longitude),
      export_limit_kw: text(config.export_limit_kw),
      battery_size_kwh: text(battery.size_kwh),
      battery_inverter_kw: text(battery.inverter_kw),
      load_source: load.octopus ? 'octopus' : 'manual',
      load_annual_kwh: text(load.annual_kwh, 3800),
      load_shape: text(load.shape, 'flat'),
      load_car_charging_kwh: text(load.car_charging_kwh, 0),
      load_car_rate_kw: text(load.car_rate_kw, 7.4),
      load_octopus_api_key: '',
      load_octopus_account_id: octopus.account_id,
      tariff_import_id: selected.import,
      tariff_import_url: text(tariff.import_octopus_url),
      tariff_export_id: selected.export,
      tariff_export_url: text(tariff.export_octopus_url),
      tariff_dno_region: text(tariff.dno_region),
      baseline_tariff_id: selected.baseline,
      tariff_standing_charge: text(tariff.standing_charge_p_per_day),
      year: text(config.year),
      samples_per_month: text(config.samples_per_month, 2),
      pv10_derate_fallback: text(config.pv10_derate_fallback, 0.7),
      ...Object.fromEntries(Object.entries(default_costs).map(([key, cost]) => [`cost_${key}`, text(costs[key], cost)]))
    },
    checks: { battery_hybrid: battery.hybrid ?? true, debug: Boolean(config.debug), fast_mode: Boolean(config.fast_mode) },
    arrays: (Array.isArray(solar) ? solar : [solar]).map(solarArray)
  }
}

/** The fields to send to Predbat. A key left blank stands for the saved one. */
export function annualFields(form: AnnualForm, savedKey: string): Record<string, string> {
  const fields: Record<string, string> = { ...form.fields, load_octopus_api_key: form.fields.load_octopus_api_key || savedKey }
  for (const [name, checked] of Object.entries(form.checks)) if (checked) fields[name] = 'on'
  form.arrays.forEach((array, index) => {
    for (const [name, value] of Object.entries(array)) if (name !== 'id') fields[`solar_${name}_${index}`] = String(value)
    // Predbat stops at the first array with neither size, so a blank one would hide the arrays after it
    fields[`solar_panels_${index}`] ||= '0'
  })
  return fields
}

const number = (value: string) => Number.parseFloat(value) || 0

/** One array's size in kWp. */
const arrayKwp = (array: SolarArray) => array.mode === 'panels' ? number(array.panels) * number(array.panel_watts) / 1000 : number(array.kwp)

export const totalKwp = (arrays: SolarArray[]) => arrays.reduce((total, array) => total + arrayKwp(array), 0)

/** Describe the arrays together, questioning a kWp figure so large it is probably in Watts. */
export function solarSummary(arrays: SolarArray[], softLimit: number) {
  const panels = arrays.reduce((count, array) => count + number(array.panels), 0)
  // A count covering only some arrays would read as the whole system's
  const across = panels && arrays.every(({ mode }) => mode === 'panels') ? ` across ${panels} panels` : ''
  const hints = arrays.flatMap((array, index) => array.mode === 'kwp' && number(array.kwp) > softLimit
    ? [`Array ${index + 1} is ${number(array.kwp)} kWp. If that is in Watts, enter ${Number((number(array.kwp) / 1000).toFixed(2))} instead.`]
    : [])
  return { total: `Total: ${totalKwp(arrays).toFixed(2)} kWp${across}`, hints }
}

export type InstallCost = { total_gbp: number, pv_gbp: number, pv_quoted: boolean, pv_rate_gbp_per_kwp: number, battery_gbp: number, battery_quoted: boolean, total_kwp: number, battery_kwh: number }

const wholePounds = new Intl.NumberFormat('en-GB', { style: 'currency', currency: 'GBP', maximumFractionDigits: 0, signDisplay: 'negative' })
export const pounds = (value: number) => wholePounds.format(value)

/** Pence as pounds, or a dash when the figure isn't known. */
export const pence = (value: number | null | undefined) => typeof value === 'number' ? formatMajorCurrency(value / 100, '£', 'GBP') : '—'

/** Say what the system would cost to install, and where the figure comes from. */
export function describeCost(cost: InstallCost) {
  if (cost.total_gbp <= 0) return 'No solar or battery is configured, so there is nothing to cost.'
  const parts = [
    cost.pv_gbp > 0 && `solar ${pounds(cost.pv_gbp)}${cost.pv_quoted ? ' (quoted)' : cost.pv_rate_gbp_per_kwp > 0 ? ` at ${pounds(cost.pv_rate_gbp_per_kwp)}/kWp` : ''}`,
    cost.battery_gbp > 0 && `battery ${pounds(cost.battery_gbp)}${cost.battery_quoted ? ' (quoted)' : ''}`
  ].filter(Boolean)
  return `Estimated install cost ${pounds(cost.total_gbp)}${parts.length ? `: ${parts.join(', ')}` : ''}`
}

export type AnnualStatus = { state: 'idle' | 'running' | 'complete' | 'failed' | 'cancelled', completed: number, total: number, message: string, elapsed: number, error: string | null, runs?: Array<{ id: string }> }

/**
 * How a run that was going has ended, from the latest status. Predbat reports the end once, to
 * whichever tab asks first, so a tab that only sees it idle again looks for a new stored run.
 */
export function runEnding(status: AnnualStatus, wasRunning: boolean, newestBefore?: string): 'complete' | 'failed' | 'cancelled' | null {
  if (status.state === 'complete' || status.state === 'failed' || status.state === 'cancelled') return status.state
  if (status.state !== 'idle' || !wasRunning) return null
  const newest = status.runs?.[0]?.id
  return newest && newest !== newestBefore ? 'complete' : 'cancelled'
}

export type ScenarioKey = 'no_pvbat' | 'pv_only' | 'without_predbat' | 'with_predbat'

/** The four ways of running the home, always in this order. The colours were checked for contrast and colour blindness in both themes. */
export const SCENARIOS: Array<{ key: ScenarioKey, label: string, colour: string }> = [
  { key: 'no_pvbat', label: 'No PV/Battery', colour: '#0072B2' },
  { key: 'pv_only', label: 'PV only', colour: '#9439ef' },
  { key: 'without_predbat', label: 'Without Predbat', colour: '#D55E00' },
  { key: 'with_predbat', label: 'With Predbat', colour: '#009E73' }
]

export type ScenarioFigures = { cost_p?: number, import_kwh?: number, export_kwh?: number, pv_generated_kwh?: number, battery_throughput_kwh?: number, battery_cycles?: number }
type Scenarios = Partial<Record<ScenarioKey, ScenarioFigures>>

export type AnnualMonth = {
  month: number
  status: 'ok' | 'degraded' | 'interpolated' | 'unavailable'
  reason?: string
  scenarios?: Scenarios
  failed_days?: string[]
  rates_synthesised?: string[]
  interpolated_from?: { anchors?: number[] }
}

type PaybackKey = 'pv_only' | 'pv_battery' | 'pv_battery_predbat'
type PaybackFigures = { capital_gbp?: number, annual_saving_gbp?: number, predbat_annual_gbp?: number, pays_back?: boolean, years?: number | null }

export type AnnualTotals = {
  scenarios?: Scenarios | null
  savings?: { pv_battery_vs_none_p?: number, predbat_vs_baseline_p?: number }
  standing_charge_p?: number | null
  months_included?: number
  months_excluded?: number[]
  costs?: Partial<InstallCost>
  payback?: { available?: boolean, reason?: string } & Partial<Record<PaybackKey, PaybackFigures>>
}

export type AnnualRunResults = {
  results: { year: number | null, annual: AnnualTotals, months: AnnualMonth[], caveats: string[] }
  details: Array<{ label: string, value: string, title: string }>
  plans: Array<{ value: string, label: string }>
}

export type AnnualRun = {
  id: string
  label: string
  summary: {
    total_kwp?: number | null
    battery_kwh?: number | null
    total_gbp?: number | null
    quoted?: boolean
    cost_with_predbat_p?: number | null
    saving_vs_none_p?: number | null
    payback_years?: Partial<Record<PaybackKey, number | null>>
    payback_reason?: string | null
  }
  tariffs: Partial<Record<'baseline' | 'import' | 'export', { name: string, title: string }>>
}

/** Months with a usable result; the others are left out of totals and charts. */
export const isIncluded = (month: AnnualMonth) => month.status !== 'unavailable' && ['ok', 'degraded', 'interpolated'].includes(month.status)

export const monthName = (month: number) => new Date(Date.UTC(2024, month - 1)).toLocaleDateString(undefined, { month: 'short', timeZone: 'UTC' })

/** Each scenario's monthly cost in pounds. A figure a month lacks stays a gap: a zero bar would read as free electricity. */
export function monthlyCosts(months: AnnualMonth[]) {
  const included = months.filter(isIncluded)
  return {
    labels: included.map(({ month }) => monthName(month)),
    series: SCENARIOS
      .map((scenario) => ({ ...scenario, values: included.map(({ scenarios }) => { const cost = scenarios?.[scenario.key]?.cost_p; return typeof cost === 'number' ? cost / 100 : null }) }))
      .filter(({ values }) => values.some((value) => value !== null))
  }
}

/** The payback table. A row for hardware the system doesn't have would show a plausible but wrong figure, so it is left out. */
export function paybackRows({ costs, payback, scenarios }: AnnualTotals) {
  const withoutPredbat = scenarios?.without_predbat?.battery_cycles
  const withPredbat = scenarios?.with_predbat?.battery_cycles
  const change = withPredbat !== undefined && withoutPredbat !== undefined ? withPredbat - withoutPredbat : null
  const rows: Array<{ key: PaybackKey, label: string, cycles: string }> = []
  if ((costs?.total_kwp ?? 0) > 0) rows.push({ key: 'pv_only', label: 'PV only', cycles: '—' })
  if ((costs?.battery_kwh ?? 0) > 0) {
    rows.push({ key: 'pv_battery', label: 'PV + battery', cycles: withoutPredbat?.toFixed(2) ?? '—' })
    rows.push({ key: 'pv_battery_predbat', label: 'With Predbat', cycles: withPredbat === undefined ? '—' : `${withPredbat.toFixed(2)}${change === null ? '' : ` (${change < 0 ? '−' : '+'}${Math.abs(change).toFixed(2)})`}` })
  }
  return rows.map((row) => ({ ...row, ...payback?.[row.key] }))
}

/** One payback cell of the comparison: "never pays back" and "couldn't be worked out" are different answers. */
export function comparePayback({ payback_years: years, payback_reason: reason }: AnnualRun['summary'], key: PaybackKey) {
  if (!years || !Object.keys(years).length) return { text: '—', title: reason || 'Payback could not be calculated.' }
  const value = years[key]
  if (value === null || value === undefined) return { text: 'Does not pay back', title: '' }
  return { text: typeof value === 'number' ? `${value.toFixed(1)} years` : '—', title: '' }
}
