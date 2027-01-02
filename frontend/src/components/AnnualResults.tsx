import { useEffect, useRef, useState } from 'react'
import { BarController, BarElement, CategoryScale, Chart, Legend, LinearScale, Tooltip } from 'chart.js'

import { useThemeRevision } from '../hooks/useThemeRevision'
import { isIncluded, monthlyCosts, monthName, paybackRows, pence, pounds, SCENARIOS, type AnnualMonth, type AnnualRun, type AnnualRunResults, type AnnualTotals } from '../utils/annual'
import { EMPTY_OVERRIDES } from '../utils/plan'
import type { Plan } from '../types/plan'
import PlanTable from './PlanTable'

Chart.register(BarController, BarElement, CategoryScale, LinearScale, Tooltip, Legend)

const kwh = (value: number | undefined) => `${(value ?? 0).toFixed(1)} kWh`

function MonthlyChart({ months }: { months: AnnualMonth[] }) {
  const canvasRef = useRef<HTMLCanvasElement>(null)
  const themeRevision = useThemeRevision()

  useEffect(() => {
    if (!canvasRef.current) return
    const styles = getComputedStyle(document.documentElement)
    const color = styles.getPropertyValue('--color-text-secondary').trim() || '#4b5563'
    const grid = { color: styles.getPropertyValue('--color-border').trim() || '#e5e7eb' }
    const { labels, series } = monthlyCosts(months)
    const chart = new Chart(canvasRef.current, {
      type: 'bar',
      data: { labels, datasets: series.map(({ label, colour, values }) => ({ label, data: values, backgroundColor: colour, borderRadius: 3 })) },
      options: {
        animation: false,
        responsive: true,
        maintainAspectRatio: false,
        interaction: { intersect: false, mode: 'index' },
        plugins: {
          legend: { labels: { color, usePointStyle: true, padding: 16 } },
          tooltip: { callbacks: { label: ({ dataset, parsed }) => `${dataset.label}: ${pence((parsed.y ?? 0) * 100)}` } }
        },
        scales: {
          x: { grid: { display: false }, ticks: { color } },
          y: { grid, ticks: { color, callback: (tick) => pounds(Number(tick)) }, title: { display: true, text: 'Cost', color } }
        }
      }
    })
    return () => chart.destroy()
  }, [months, themeRevision])

  return <div className="annual-chart"><canvas ref={canvasRef} role="img" aria-label="Cost of each month in each scenario. The same figures are in the table by month." /></div>
}

function Payback({ annual }: { annual: AnnualTotals }) {
  const { costs, payback } = annual
  if (!costs || !Object.keys(costs).length) return null
  const rows = paybackRows(annual)
  return (
    <section className="annual-card">
      <h2>Cost and payback</h2>
      <p>Estimated install cost for {costs.total_kwp ?? 0} kWp of solar and a {costs.battery_kwh ?? 0} kWh battery: <strong>{pounds(costs.total_gbp ?? 0)}</strong> (solar {pounds(costs.pv_gbp ?? 0)}{costs.pv_quoted ? ', quoted' : costs.pv_rate_gbp_per_kwp ? ` at ${pounds(costs.pv_rate_gbp_per_kwp)}/kWp` : ''}, battery {pounds(costs.battery_gbp ?? 0)}{costs.battery_quoted ? ', quoted' : ''}).</p>
      {!payback?.available ? <p className="annual-note">{payback?.reason ?? 'Payback could not be calculated.'}</p>
        : !rows.length ? <p className="annual-note">No solar or battery is configured, so there is no payback to work out.</p>
          : <>
            <div className="annual-scroll" tabIndex={0} role="region" aria-label="Cost and payback"><table>
              <thead><tr><th scope="col">Option</th><th scope="col">Cost</th><th scope="col">Saving a year</th><th scope="col">Pays back in</th><th scope="col">Battery cycles a year</th></tr></thead>
              <tbody>{rows.map((row) => (
                <tr key={row.key}>
                  <th scope="row">{row.label}</th>
                  <td>{pounds(row.capital_gbp ?? 0)}</td>
                  <td>{pounds(row.annual_saving_gbp ?? 0)}{row.predbat_annual_gbp ? <small>after {pounds(row.predbat_annual_gbp)} a year for Predbat</small> : null}</td>
                  <td>{row.pays_back && typeof row.years === 'number' ? `${row.years.toFixed(1)} years` : 'Does not pay back'}</td>
                  <td>{row.cycles}</td>
                </tr>
              ))}</tbody>
            </table></div>
            <p className="annual-note">Payback is the cost divided by the yearly saving. It leaves out panel ageing, price rises, battery replacement and finance costs.</p>
            <p className="annual-note">Predbat stores cheap off-peak electricity and sells it at peak times, which uses more battery cycles and could shorten the battery’s life. Check your manufacturer’s guidelines.</p>
          </>}
    </section>
  )
}

function MonthTable({ months }: { months: AnnualMonth[] }) {
  return (
    <div className="annual-scroll" tabIndex={0} role="region" aria-label="Costs by month"><table className="annual-months">
      <thead><tr>{['Month', 'Scenario', 'Cost', 'Import', 'Export', 'Solar', 'Battery', 'Battery cycles'].map((heading) => <th scope="col" key={heading}>{heading}</th>)}</tr></thead>
      {months.map((month) => {
        const rows = isIncluded(month) ? SCENARIOS.filter(({ key }) => month.scenarios?.[key]) : []
        const name = monthName(month.month)
        if (!rows.length) return <tbody key={month.month}><tr><th scope="row">{name}</th><td colSpan={7} className="annual-unavailable">Unavailable: {month.reason ?? 'no result'}</td></tr></tbody>
        return (
          <tbody key={month.month}>{rows.map(({ key, label }, index) => {
            const figures = month.scenarios?.[key] ?? {}
            return (
              <tr key={key}>
                {index === 0 && <th scope="rowgroup" rowSpan={rows.length}>{name}
                  {month.status === 'degraded' && <small>{month.failed_days?.length ?? 0} sampled day{month.failed_days?.length === 1 ? '' : 's'} failed</small>}
                  {month.status === 'interpolated' && <small title="This month was not planned. Its figures come from the planned months and this year’s solar output.">Estimated from {month.interpolated_from?.anchors?.map(monthName).join(', ')}</small>}
                  {Boolean(month.rates_synthesised?.length) && <small title="Rates for this month came from today’s rates, not what was charged then.">Rates estimated: {month.rates_synthesised?.join(', ')}</small>}
                </th>}
                <td>{label}</td><td>{pence(figures.cost_p)}</td><td>{kwh(figures.import_kwh)}</td><td>{kwh(figures.export_kwh)}</td><td>{kwh(figures.pv_generated_kwh)}</td><td>{kwh(figures.battery_throughput_kwh)}</td><td>{(figures.battery_cycles ?? 0).toFixed(2)}</td>
              </tr>
            )
          })}</tbody>
        )
      })}
    </table></div>
  )
}

/** The plans a run kept, one for each sampled day and scenario. */
function PlanViewer({ run, plans }: { run: string, plans: AnnualRunResults['plans'] }) {
  const [day, setDay] = useState(plans[0].value)
  const [scenario, setScenario] = useState<string>(SCENARIOS[0].key)
  const [debug, setDebug] = useState(false)
  const [plan, setPlan] = useState<Plan | null>(null)
  const [error, setError] = useState('')

  useEffect(() => {
    let active = true
    const [month, index] = day.split(':')
    fetch(`../annual_plan?${new URLSearchParams({ run, month, index, scenario })}`)
      .then((response) => response.ok ? response.json() as Promise<Plan> : Promise.reject(new Error(response.status === 404 ? 'That plan is not available.' : `Unable to load the plan: HTTP ${response.status}`)))
      .then((loaded) => { if (active) { setPlan(loaded); setError('') } })
      .catch((reason: Error) => { if (active) { setPlan(null); setError(reason.message) } })
    return () => { active = false }
  }, [run, day, scenario])

  return (
    <section className="annual-card">
      <h2>Saved plans</h2>
      <div className="annual-plan-controls">
        <label>Day<select value={day} onChange={(event) => setDay(event.target.value)}>{plans.map(({ value, label }) => <option key={value} value={value}>{label}</option>)}</select></label>
        <label>Scenario<select value={scenario} onChange={(event) => setScenario(event.target.value)}>{SCENARIOS.map(({ key, label }) => <option key={key} value={key}>{label}</option>)}</select></label>
        <label className="annual-check"><input type="checkbox" checked={debug} onChange={(event) => setDebug(event.target.checked)} /> Show debug columns</label>
      </div>
      {error ? <p role="alert">{error}</p> : plan ? <PlanTable plan={plan} overrides={EMPTY_OVERRIDES} debugEnabled={debug} readOnly onOverrideSubmitted={() => {}} /> : <p>Loading plan…</p>}
    </section>
  )
}

/** One stored run: what it modelled, what each scenario costs over the year, and when the system pays back. */
export default function AnnualResults({ runs, run, onSelect }: { runs: AnnualRun[], run: string, onSelect: (run: string) => void }) {
  const [data, setData] = useState<AnnualRunResults | null>(null)
  const [error, setError] = useState('')

  useEffect(() => {
    if (!run) return
    let active = true
    fetch(`../api/annual_results?run=${encodeURIComponent(run)}`, { cache: 'no-store' })
      .then(async (response) => {
        const body = await response.json().catch(() => ({})) as AnnualRunResults & { error?: string }
        if (!response.ok) throw new Error(body.error ?? `Unable to load the results: HTTP ${response.status}`)
        if (active) setData(body)
      })
      .catch((reason: Error) => { if (active) setError(reason.message) })
    return () => { active = false }
  }, [run])

  if (!runs.length) return <p className="annual-card">No results yet. Fill in the form on Configure and press Run simulations.</p>
  const { annual = {}, months = [], caveats = [], year = '' } = data?.results ?? {}
  const estimatedRates = months.filter((month) => month.rates_synthesised?.length).map((month) => monthName(month.month))
  const estimatedMonths = months.filter(({ status }) => status === 'interpolated').map((month) => monthName(month.month))

  return (
    <div className="annual-results">
      <div className="annual-run-picker">
        <label>Run<select value={run} onChange={(event) => onSelect(event.target.value)}>{runs.some(({ id }) => id === run) ? null : <option value={run}>{run}</option>}{runs.map(({ id, label }) => <option key={id} value={id}>{label} ({id})</option>)}</select></label>
        <a className="button" href={`../annual_download?run=${encodeURIComponent(run)}`} download>Download as JSON</a>
      </div>
      {error && <p className="annual-notice is-error" role="alert">{error}</p>}
      {!data ? !error && <p className="annual-card">Loading results…</p> : <>
        <section className="annual-card">
          <h2>Yearly cost{year ? ` for ${year}` : ''}</h2>
          {!annual.scenarios ? <p>No month gave a usable result, so there is no yearly figure.</p> : <>
            <div className="annual-savings">
              <p><strong>{pence(annual.savings?.pv_battery_vs_none_p)}</strong>saved by solar and battery, against no system</p>
              <p><strong>{pence(annual.savings?.predbat_vs_baseline_p)}</strong>more saved by Predbat, against a battery on a timer</p>
            </div>
            <div className="annual-scroll" tabIndex={0} role="region" aria-label="Yearly cost"><table>
              <thead><tr><th scope="col">Scenario</th><th scope="col">Cost</th><th scope="col">Import</th><th scope="col">Export</th></tr></thead>
              <tbody>{SCENARIOS.map(({ key, label, colour }) => {
                const figures = annual.scenarios?.[key]
                return <tr key={key}><th scope="row"><i className="annual-swatch" style={{ background: colour }} />{label}</th><td>{pence(figures?.cost_p)}</td><td>{figures ? kwh(figures.import_kwh) : '—'}</td><td>{figures ? kwh(figures.export_kwh) : '—'}</td></tr>
              })}</tbody>
            </table></div>
            <p className="annual-note">These costs leave out the standing charge of {pence(annual.standing_charge_p)}, which is the same in every scenario.</p>
          </>}
          <p className="annual-note">Based on {annual.months_included ?? 0} of 12 months.{annual.months_excluded?.length ? ` Left out: ${annual.months_excluded.map(monthName).join(', ')}.` : ''}</p>
        </section>

        <Payback annual={annual} />

        <section className="annual-card">
          <h2>By month</h2>
          {months.some(isIncluded) ? <MonthlyChart months={months} /> : <p>No month gave a usable result, so there is nothing to chart.</p>}
          {estimatedRates.length > 0 && <p className="annual-note">No past rates were available for {estimatedRates.join(', ')}, so today’s rates were used. Treat those months as a guide.</p>}
          {estimatedMonths.length > 0 && <p className="annual-note">{estimatedMonths.join(', ')} were not planned. Their figures are estimated from the planned months and this year’s solar output. The yearly total stays close, but single months are approximate.</p>}
          {months.length > 0 && <details><summary>Figures for each month</summary><MonthTable months={months} /></details>}
        </section>

        <section className="annual-card">
          <h2>What this run used</h2>
          {data.details.length ? <dl className="annual-details">{data.details.map(({ label, value, title }) => <div key={label}><dt>{label}</dt><dd title={title || undefined}>{value}</dd></div>)}</dl> : <p>This run did not record its settings.</p>}
        </section>

        {data.plans.length > 0 && <PlanViewer key={run} run={run} plans={data.plans} />}

        {caveats.length > 0 && <section className="annual-card"><h2>Caveats</h2><ul>{caveats.map((caveat) => <li key={caveat}>{caveat}</li>)}</ul></section>}
      </>}
    </div>
  )
}
