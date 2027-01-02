import { useCallback, useEffect, useState } from 'react'

import BatteryChart from '../components/BatteryChart'
import BatteryDegradationChart from '../components/BatteryDegradationChart'
import CarbonChart from '../components/CarbonChart'
import CostChart from '../components/CostChart'
import CurvesChart from '../components/CurvesChart'
import InDayChart from '../components/InDayChart'
import MarginalCostsChart from '../components/MarginalCostsChart'
import LoadMlChart from '../components/LoadMlChart'
import PowerChart from '../components/PowerChart'
import PredheatChart from '../components/PredheatChart'
import PvCalibrationChart from '../components/PvCalibrationChart'
import RatesChart from '../components/RatesChart'
import SavingsChart from '../components/SavingsChart'
import SolarChart from '../components/SolarChart'

import type { ChartData } from '../types/charts'
import type { Plan } from '../types/plan'
import { useStoredState } from '../hooks/useStoredState'
import { SELECTED_CHART_KEY } from '../utils/uiNavigation'

import './ChartsPage.css'

type ChartsPageProps = {
  plan: Plan
  loadMlEnabled: boolean
  predheatEnabled: boolean
  onLoadingChange?: (loading: boolean) => void
}

const chartNames = ['battery', 'power', 'cost', 'rates', 'inday', 'solar', 'pv_calibration', 'savings', 'degradation', 'marginal', 'curves', 'carbon', 'loadml', 'predheat', 'predheat_cost', 'predheat_calibration'] as const
type ChartName = typeof chartNames[number]

const chartLabels: Record<ChartName, string> = {
  battery: 'Battery',
  power: 'Power',
  cost: 'Cost',
  rates: 'Rates',
  inday: 'In-day',
  solar: 'Solar',
  pv_calibration: 'PV calibration',
  savings: 'Savings',
  degradation: 'Degradation',
  marginal: 'Marginal costs',
  curves: 'Curves',
  carbon: 'CO₂',
  loadml: 'Load ML',
  predheat: 'PredHeat',
  predheat_cost: 'PredHeat cost',
  predheat_calibration: 'PredHeat calibration'
}

/** Fetch and display Predbat's modern charts. */
export default function ChartsPage({ plan, loadMlEnabled, predheatEnabled, onLoadingChange }: ChartsPageProps) {
  const visibleChartNames = chartNames.filter((chart) => (chart !== 'carbon' || plan.carbon_enable) && (chart !== 'loadml' || loadMlEnabled) && (!chart.startsWith('predheat') || predheatEnabled))
  const [storedSelectedChart, setSelectedChart] = useStoredState<ChartName>(
    SELECTED_CHART_KEY,
    'battery',
    visibleChartNames
  )
  const selectedChart = visibleChartNames.includes(storedSelectedChart) ? storedSelectedChart : 'battery'
  const [chartData, setChartData] = useState<Partial<Record<ChartName, ChartData>>>({})
  const data = chartData[selectedChart] ?? null
  const [error, setError] = useState<string | null>(null)

  const fetchChart = useCallback(async (signal?: AbortSignal) => {
    onLoadingChange?.(true)
    try {
      const response = await fetch(`../api/chart_data?chart=${selectedChart}`, {
        cache: 'no-store',
        signal
      })

      if (!response.ok) {
        throw new Error(`HTTP ${response.status}`)
      }

      const result = (await response.json()) as ChartData
      if (signal?.aborted) return
      setChartData((current) => ({ ...current, [selectedChart]: result }))
      setError(null)
      return result
    } catch (fetchError) {
      if (signal?.aborted || (fetchError instanceof DOMException && fetchError.name === 'AbortError')) {
        return
      }

      const detail = fetchError instanceof Error ? fetchError.message : 'Unknown error'
      setError(`${chartLabels[selectedChart]} chart data could not be loaded. ${detail}`)
    } finally {
      if (!signal?.aborted) onLoadingChange?.(false)
    }
  }, [selectedChart, onLoadingChange])

  useEffect(() => {
    const controller = new AbortController()
    let refreshTimer: number

    async function refreshChart() {
      const result = await fetchChart(controller.signal)
      if (!controller.signal.aborted) {
        // Retry startup data promptly; schedule after completion so slow requests cannot overlap.
        const delay = result ? (result.ready ? 5 * 60 * 1000 : 5000) : 30_000
        refreshTimer = window.setTimeout(refreshChart, delay)
      }
    }

    const initialTimer = window.setTimeout(refreshChart, 0)

    return () => {
      controller.abort()
      onLoadingChange?.(false)
      window.clearTimeout(initialTimer)
      window.clearTimeout(refreshTimer)
    }
  }, [fetchChart, onLoadingChange, selectedChart])

  return (
    <div className="charts-page">
      <header className="charts-page-header">
        <div>
          <h1>Charts</h1>
          <p>Clear views of Predbat's history, forecast and scheduled actions.</p>
        </div>

        <div className="charts-page-tabs" role="group" aria-label="Chart type">
          {visibleChartNames.map((chart) => (
            <button
              type="button"
              className={selectedChart === chart ? 'is-active' : ''}
              aria-pressed={selectedChart === chart}
              onClick={() => {
                setError(null)
                setSelectedChart(chart)
              }}
              key={chart}
            >
              {chartLabels[chart]}
            </button>
          ))}
        </div>
      </header>

      {error && (
        <div className="charts-page-error" role="alert">
          <span>{error}</span>
          <button type="button" className="button" onClick={() => fetchChart()}>Retry</button>
        </div>
      )}

      {!data && !error && (
        <div className="charts-page-loading">Loading {chartLabels[selectedChart]} chart…</div>
      )}

      {data && !data.ready && (
        <div className="charts-page-loading">Predbat is still preparing the {chartLabels[selectedChart]} chart…</div>
      )}

      {data?.ready && data.chart === 'battery' && <BatteryChart data={data} plan={plan} />}
      {data?.ready && data.chart === 'power' && <PowerChart data={data} plan={plan} />}
      {data?.ready && data.chart === 'cost' && <CostChart data={data} plan={plan} />}
      {data?.ready && data.chart === 'rates' && <RatesChart data={data} plan={plan} />}
      {data?.ready && data.chart === 'inday' && <InDayChart data={data} timezone={plan.timezone} />}
      {data?.ready && data.chart === 'solar' && <SolarChart data={data} timezone={plan.timezone} />}
      {data?.ready && data.chart === 'pv_calibration' && <PvCalibrationChart data={data} />}
      {data?.ready && data.chart === 'savings' && <SavingsChart data={data} />}
      {data?.ready && data.chart === 'degradation' && <BatteryDegradationChart data={data} />}
      {data?.ready && data.chart === 'marginal' && <MarginalCostsChart data={data} timezone={plan.timezone} />}
      {data?.ready && data.chart === 'curves' && <CurvesChart data={data} />}
      {plan.carbon_enable && data?.ready && data.chart === 'carbon' && <CarbonChart data={data} timezone={plan.timezone} />}
      {loadMlEnabled && data?.ready && data.chart === 'loadml' && <LoadMlChart data={data} timezone={plan.timezone} />}
      {predheatEnabled && data?.ready && (data.chart === 'predheat' || data.chart === 'predheat_cost' || data.chart === 'predheat_calibration') && <PredheatChart data={data} timezone={plan.timezone} />}
    </div>
  )
}
