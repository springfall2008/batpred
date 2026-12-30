import { useEffect, useState } from 'react'

import PlanBillingSummary from '../components/PlanBillingSummary'
import PlanSummary from '../components/PlanSummary'
import PlanTable from '../components/PlanTable'
import PlanVisual from '../components/PlanVisual'
import PlanIconKey from '../components/PlanIconKey'

import type { Plan, PlanOverrides } from '../types/plan'
import { EMPTY_OVERRIDES, selectPlanView, shouldShowPlanDebug, storedPlanOption, type PlanView } from '../utils/plan'

import { useDebugSnapshots } from '../hooks/useDebugSnapshots'
import { usePlanOptionsChange } from '../hooks/usePlanOptionsChange'

import './PlanPage.css'

type PlanPageProps = {
  plan: Plan
  mode: string
  batterySoc: number | null
  batteryStale: boolean
  socBoundaries: { low: number; medium: number }
  yesterday: Plan | null
  historyDays: string[]
  historyDayEvents: Record<string, string[]>
  baseline: Plan | null
  overrides: PlanOverrides
  onOverrideSubmitted: () => void
}

// The dot is hidden from screen readers, which read the event names instead; the title is for mouse users
function eventDot(events: string[] | undefined) {
  if (!events?.length) return null
  return (
    <span className="plan-history-event" title={`${events.join(', ')} on this day: the bill may not show it the way Predbat priced it`}>
      <span aria-hidden="true"> ●</span>
      <span className="visually-hidden">{`, events: ${events.join(', ')}`}</span>
    </span>
  )
}

export default function PlanPage({
  plan,
  mode,
  batterySoc,
  batteryStale,
  socBoundaries,
  yesterday,
  historyDays,
  historyDayEvents,
  baseline,
  overrides,
  onOverrideSubmitted
}: PlanPageProps) {
  const [view, setView] = useState<PlanView>('plan')
  const debugSnapshots = useDebugSnapshots(view === 'yesterday')
  const [historyDay, setHistoryDay] = useState('yesterday')
  const [olderPlan, setOlderPlan] = useState<{ day: string; plan: Plan } | null>(null)
  const [historyStatus, setHistoryStatus] = useState<'loading' | 'error' | null>(null)
  const [retry, setRetry] = useState(0)
  // Show debug and Visible sections are among them
  usePlanOptionsChange()
  const showSummary = storedPlanOption('predbat-plan-summary') === 'on'
  const showTimeline = storedPlanOption('predbat-plan-timeline') === 'on'
  const historyDayAvailable = historyDay === 'yesterday' || historyDays.includes(historyDay)
  // The days list is a new array on every plan refresh; its joined value only changes when Predbat rebuilds the days
  const historyDaysKey = historyDays.join()
  // A billing revision rebuilds a day in place with the same keys, so also reload the shown day on each new plan, as the classic page does
  const planTimestamp = plan.timestamp ?? null

  useEffect(() => {
    if (!historyDayAvailable) {
      setHistoryDay('yesterday')
      setOlderPlan(null)
      setHistoryStatus(null)
      return
    }
    if (view !== 'yesterday' || historyDay === 'yesterday') return
    const controller = new AbortController()
    fetch(`../api/plan_history?date=${encodeURIComponent(historyDay)}`, { signal: controller.signal })
      .then((response) => {
        if (!response.ok) throw new Error('History unavailable')
        return response.json() as Promise<Plan>
      })
      .then((data) => { if (!controller.signal.aborted) { setOlderPlan({ day: historyDay, plan: data }); setHistoryStatus(null) } })
      .catch(() => { if (!controller.signal.aborted) setHistoryStatus('error') })
    return () => controller.abort()
  }, [view, historyDay, retry, historyDayAvailable, historyDaysKey, planTimestamp])

  const selectedPlan = view === 'yesterday' && historyDayAvailable && historyDay !== 'yesterday'
    ? olderPlan?.day === historyDay ? olderPlan.plan : null : selectPlanView(view, plan, yesterday, baseline)
  const historical = view !== 'plan'
  const showPlanDebug = shouldShowPlanDebug(view, plan)

  return (
    <div className="plan-page">
      <header className="plan-page-header">
        <div>
          <h1>Plan</h1>

          <p>Predbat's planned battery and energy behaviour.</p>
        </div>

        {selectedPlan && (showSummary || showTimeline) && (
          <button type="button" className="button" onClick={() => {
            const heading = document.querySelector<HTMLElement>('.plan-table-header h2')
            heading?.scrollIntoView()
            heading?.focus({ preventScroll: true })
          }}>
            Detailed Plan
          </button>
        )}
      </header>

      {showSummary && <PlanSummary plan={plan} mode={mode} batterySoc={batterySoc} batteryStale={batteryStale} socBoundaries={socBoundaries} showPlanLink={false} />}

      <div className="plan-view-tabs" role="group" aria-label="Plan view">
        {([
          ['plan', 'Plan'],
          ['yesterday', 'History'],
          ['baseline', 'Yesterday without Predbat']
        ] as const).map(([value, label]) => (
          <button
            type="button"
            className={view === value ? 'is-active' : ''}
            aria-pressed={view === value}
            key={value}
            onClick={() => {
              setView(value)
              if (value === 'yesterday' && historyDayAvailable && historyDay !== 'yesterday' && view !== value) setHistoryStatus('loading')
            }}
          >
            {label}
          </button>
        ))}
      </div>

      {view === 'yesterday' && historyDays.length > 0 && (
        <div className="plan-history-picker" role="group" aria-label="History day">
          {[...historyDays].sort().map((day) => (
            <button key={day} type="button" className={historyDay === day ? 'is-active' : ''} aria-pressed={historyDay === day}
              onClick={() => { if (day !== historyDay) { setHistoryDay(day); setHistoryStatus('loading') } }}>
              {new Date(`${day}T12:00:00`).toLocaleDateString(undefined, { weekday: 'short', day: 'numeric', month: 'short' })}
              {eventDot(historyDayEvents[day])}
            </button>
          ))}
          <button type="button" className={!historyDayAvailable || historyDay === 'yesterday' ? 'is-active' : ''} aria-pressed={!historyDayAvailable || historyDay === 'yesterday'}
            onClick={() => { setHistoryDay('yesterday'); setHistoryStatus(null) }}>
            Yesterday + today
            {eventDot(yesterday?.history_events)}
          </button>
        </div>
      )}

      {view === 'yesterday' && historyDayAvailable && historyDay !== 'yesterday' && historyStatus && olderPlan?.day !== historyDay ? (
        <section className="plan-view-empty" role="status">
          <p>{historyStatus === 'loading' ? 'Loading history…' : 'Unable to load this day’s history. Select another day or try again.'}</p>
          {historyStatus === 'error' && <button type="button" onClick={() => { setHistoryStatus('loading'); setRetry((value) => value + 1) }}>Try again</button>}
        </section>
      ) : selectedPlan ? (
        <>
          {showTimeline && <PlanVisual plan={selectedPlan} socBoundaries={socBoundaries} />}

          {view === 'yesterday' && <PlanBillingSummary plan={selectedPlan} />}

          <PlanTable
            plan={selectedPlan}
            overrides={historical ? EMPTY_OVERRIDES : overrides}
            debugEnabled={showPlanDebug}
            offerDebug={!historical}
            offerSections
            readOnly={historical}
            onOverrideSubmitted={onOverrideSubmitted}
            socBoundaries={socBoundaries}
            debugSnapshots={view === 'yesterday' ? debugSnapshots : undefined}
          />
        </>
      ) : (
        <section className="plan-view-empty">
          <h2>No data for this view yet</h2>
          <p>Predbat calculates yesterday's views after enough history is available.</p>
        </section>
      )}

      <PlanIconKey />
    </div>
  )
}
