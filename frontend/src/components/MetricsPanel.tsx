import { useEffect, useState } from 'react'

import { FontAwesomeIcon } from '@fortawesome/react-fontawesome'
import { faChevronDown, faChevronUp } from '@fortawesome/free-solid-svg-icons'

import type { DashboardMetrics } from '../types/metrics'
import { formatMajorCurrency } from '../utils/currency'
import MetricsCharts from './MetricsCharts'
import { costTone, formatMetricAge, metricVersion, savingTone, sumMetricValues } from '../utils/metrics'
import { formatPlanTime } from '../utils/planTime'
import { pollWhileVisible } from '../utils/polling'

import './MetricsPanel.css'

function formatUptime(value: string | null, currentTime: Date | null) {
  if (!value || !currentTime) return 'Unknown'

  const minutes = Math.max(0, Math.floor((currentTime.getTime() - new Date(value).getTime()) / 60000))
  const days = Math.floor(minutes / 1440)
  const hours = Math.floor((minutes % 1440) / 60)
  const mins = minutes % 60

  if (days > 0) return `${days}d ${hours}h`
  if (hours > 0) return `${hours}h ${mins}m`
  return `${mins}m`
}

function formatWatts(value: number | null | undefined) {
  return typeof value === 'number' ? `${value.toFixed(0)} W` : '—'
}

function MetricCard({ label, value, detail, tone }: { label: string; value: string; detail?: string; tone?: 'good' | 'warning' | 'bad' }) {
  return (
    <div className="metrics-card">
      <span>{label}</span>
      <strong className={tone ? `is-${tone}` : ''}>{value}</strong>
      {detail && <small>{detail}</small>}
    </div>
  )
}

/** Display operational metrics that complement the main dashboard cards. */
export default function MetricsPanel({ lastStarted, now, socBoundaries, timezone }: { lastStarted: string | null; now: number; socBoundaries: { low: number; medium: number }; timezone?: string }) {
  const [metrics, setMetrics] = useState<DashboardMetrics | null>(null)
  const [error, setError] = useState(false)
  const [expanded, setExpanded] = useState(false)

  useEffect(() => {
    let active = true

    async function refresh() {
      try {
        const response = await fetch('../metrics/json', { cache: 'no-store' })
        if (!response.ok) throw new Error(`HTTP ${response.status}`)
        const data = await response.json() as DashboardMetrics
        if (active) {
          setMetrics(data)
          setError(false)
        }
      } catch {
        if (active) setError(true)
      }
    }

    refresh()
    const stopPolling = pollWhileVisible(refresh, 30_000)
    return () => {
      active = false
      stopPolling()
    }
  }, [])

  if (!metrics) {
    return error ? <section className="metrics-panel metrics-panel-message">Dashboard metrics are unavailable.</section> : null
  }

  const errors = sumMetricValues(metrics.errors_total)
  const services = Object.entries(metrics.api_services).sort(([first], [second]) => first.localeCompare(second))
  const conflicts = [...metrics.control_conflicts_events].reverse()
  const failures = [...metrics.control_failures_events].reverse()
  const slotTime = (seconds: number) => formatPlanTime(seconds * 1000, timezone, { hour: '2-digit', minute: '2-digit' })
  const metricsReady = metrics.last_update_timestamp > 0
  if (!metricsReady) {
    return <section className="metrics-panel metrics-panel-message"><h2>Performance and health</h2><p>Awaiting the first completed Predbat update. Energy and health readings are not available yet.</p>{error && <p>Metrics refresh failed.</p>}</section>
  }

  return (
    <section className="metrics-panel" aria-labelledby="metrics-heading">
      <header className="metrics-panel-header">
        <div>
          <h2 id="metrics-heading">Performance and health</h2>
          <p>Energy, cost and service metrics collected by Predbat.</p>
        </div>
        <small>{error ? 'Refresh failed · showing previous metrics · ' : 'Metrics snapshot · '}generated {formatMetricAge(metrics.last_update_timestamp, now / 1000)}</small>
      </header>

      <div className="metrics-section">
        <h3>System health</h3>
        <div className={`metrics-grid metrics-grid-health ${expanded ? '' : 'is-compact'}`}>
          <MetricCard label="Predbat" value={Object.values(metrics.up).some(Boolean) ? 'Running' : 'Stopped'} detail={`Version ${metricVersion(metrics.up)}`} tone={Object.values(metrics.up).some(Boolean) ? 'good' : 'bad'} />
          <MetricCard
            label="Configuration"
            value={metricsReady ? (metrics.config_valid ? 'Valid' : 'Invalid') : 'Pending'}
            detail={metricsReady ? (metrics.config_warnings ? `${metrics.config_warnings} warnings` : 'No warnings') : 'Awaiting first Predbat update'}
            tone={metricsReady ? (metrics.config_valid ? (metrics.config_warnings ? 'warning' : 'good') : 'bad') : undefined}
          />
          <MetricCard label="Plan at metrics snapshot" value={metrics.plan_valid ? 'Valid' : 'Stale'} detail={`${metrics.plan_age_minutes.toFixed(0)} minutes old at snapshot time`} tone={metrics.plan_valid ? 'good' : 'warning'} />
          <MetricCard label="Uptime" value={formatUptime(lastStarted, new Date(now))} />
          <MetricCard label="Errors" value={errors.toFixed(0)} tone={errors ? 'warning' : 'good'} />
          <MetricCard label="Load history" value={`${metrics.data_age_days.toFixed(1)} days`} detail={`${metrics.data_age_required_days.toFixed(0)} days required`} tone={metrics.data_age_days >= metrics.data_age_required_days ? 'good' : 'warning'} />
        </div>
        {Object.keys(metrics.config_errors ?? {}).length > 0 && (
          <div className="metrics-config-errors" role="alert">
            <strong>Configuration errors</strong>
            <ul>
              {Object.entries(metrics.config_errors).map(([name, message]) => (
                <li key={name}><b>{name}</b>: {message}</li>
              ))}
            </ul>
            <a href="./config">Review configuration</a>
          </div>
        )}
        <div className="metrics-expand">
          <button type="button" className="button" aria-expanded={expanded} onClick={() => setExpanded(!expanded)}>
            <FontAwesomeIcon icon={expanded ? faChevronUp : faChevronDown} />
            All metrics
          </button>
        </div>
      </div>

      {expanded && (
        <>
          <MetricsCharts metrics={metrics} socBoundaries={socBoundaries} />

          <div className="metrics-section">
            <h3>Cost and savings</h3>
            <div className="metrics-grid metrics-grid-compact">
              <MetricCard label="Cost today" value={formatMajorCurrency(metrics.cost_today / 100, metrics.currency_symbol, metrics.currency_code)} tone={costTone(metrics.cost_today)} />
              <MetricCard label="Solar and battery saving yesterday" value={formatMajorCurrency(metrics.savings_today_pvbat / 100, metrics.currency_symbol, metrics.currency_code)} tone={savingTone(metrics.savings_today_pvbat)} />
              <MetricCard label="Predbat saving yesterday" value={formatMajorCurrency(metrics.savings_today_predbat_adjusted / 100, metrics.currency_symbol, metrics.currency_code)} tone={savingTone(metrics.savings_today_predbat_adjusted)} />
              <MetricCard label="Actual cost yesterday" value={formatMajorCurrency(metrics.savings_today_actual / 100, metrics.currency_symbol, metrics.currency_code)} tone={costTone(metrics.savings_today_actual)} />
            </div>
          </div>

          <div className="metrics-section-row">
            <div className="metrics-section">
              <h3>API services</h3>
              <div className="metrics-table-wrap" tabIndex={0} role="region" aria-label="API services">
                {services.length ? (
                  <table>
                    <thead><tr><th>Service</th><th>Requests</th><th>Failures</th><th>Last success</th></tr></thead>
                    <tbody>
                      {services.map(([name, service]) => (
                        <tr key={name}><td>{name}</td><td>{service.requests.toFixed(0)}</td><td className={service.failures ? 'is-warning' : ''}>{service.failures.toFixed(0)}</td><td>{formatMetricAge(service.last_success)}</td></tr>
                      ))}
                    </tbody>
                  </table>
                ) : <p className="metrics-empty">No API calls recorded yet.</p>}
              </div>
            </div>

            <div className="metrics-section">
              <h3>Solar forecasting</h3>
              <div className="metrics-grid metrics-grid-compact">
                <MetricCard label="Worst-day scaling" value={metrics.pv_scaling_worst.toFixed(2)} />
                <MetricCard label="Best-day scaling" value={metrics.pv_scaling_best.toFixed(2)} />
                <MetricCard label="Total adjustment" value={metrics.pv_scaling_total.toFixed(2)} />
              </div>
            </div>
          </div>
        </>
      )}

      {/* A control problem shows even while the panel is compact */}
      {(expanded || metrics.control_conflicts_24h > 0) && (
        <div className="metrics-section">
          <h3>Control conflicts</h3>
          <div className="metrics-grid metrics-conflict-summary">
            <MetricCard label="Changes outside Predbat · 24h" value={metrics.control_conflicts_24h.toFixed(0)} tone={metrics.control_conflicts_24h ? 'warning' : 'good'} />
            <MetricCard label="Repeatedly changed controls" value={metrics.control_conflicts_sustained_total.toFixed(0)} detail={metrics.control_conflicts_sustained_controls.join(', ')} tone={metrics.control_conflicts_sustained_total ? 'bad' : 'good'} />
          </div>
          {conflicts.length > 0 && (
            <div className="metrics-table-wrap metrics-conflict-table" tabIndex={0} role="region" aria-label="Control conflicts">
              <table>
                <thead><tr><th>When</th><th>Control</th><th>Entity</th><th>Predbat set</th><th>Current value</th></tr></thead>
                <tbody>
                  {conflicts.map((event, index) => (
                    <tr key={`${event.at}-${event.entity_id}-${index}`}><td>{formatMetricAge(event.at)}</td><td>{event.control ?? '—'}</td><td>{event.entity_id ?? '—'}</td><td>{event.we_set == null ? '—' : String(event.we_set)}</td><td>{event.now_reads == null ? '—' : String(event.now_reads)}</td></tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </div>
      )}

      {(expanded || metrics.control_failures_24h > 0) && (
        <div className="metrics-section">
          <h3>Control failures</h3>
          <p className="metrics-section-note">Slots where the battery did not follow Predbat's command.</p>
          <div className="metrics-grid metrics-conflict-summary">
            <MetricCard label="Failed slots · 24h" value={metrics.control_failures_24h.toFixed(0)} tone={metrics.control_failures_24h ? 'warning' : 'good'} />
            <MetricCard label="Failed slots · total" value={metrics.control_failures_total.toFixed(0)} />
          </div>
          {failures.length > 0 && (
            <div className="metrics-table-wrap metrics-conflict-table" tabIndex={0} role="region" aria-label="Control failures">
              <table>
                <thead><tr><th>When</th><th>Inverter</th><th>Mode</th><th>Slot</th><th>Requested</th><th>Measured</th><th>Failed minutes</th></tr></thead>
                <tbody>
                  {failures.map((event) => (
                    <tr key={`${event.inverter}-${event.mode}-${event.slot_start}`}><td>{formatMetricAge(event.at)}</td><td>{event.inverter}</td><td>{event.mode}</td><td>{`${slotTime(event.slot_start)}–${slotTime(event.slot_end)}`}</td><td>{formatWatts(event.requested_w)}</td><td>{formatWatts(event.measured_w)}</td><td>{event.failed_minutes.toFixed(1)}</td></tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </div>
      )}
    </section>
  )
}
