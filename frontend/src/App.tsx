import { Component, lazy, Suspense, useEffect, useRef, useState } from 'react'
import type { MouseEvent, ReactNode } from 'react'

import AppNavigation, { defaultPageOptions } from './components/AppNavigation'
import { useThemePreference } from './hooks/useThemePreference'
import PlanSummary from './components/PlanSummary'
import { PlanDescription } from './components/PlanDescription'
import StatusCard from './components/StatusCard'
import SolarForecastCard from './components/SolarForecastCard'
import PowerFlow from './components/PowerFlow'
import DebugPanel from './components/DebugPanel'
import MetricsPanel from './components/MetricsPanel'
import PlanPage from './pages/PlanPage'
import { useStoredState } from './hooks/useStoredState'
import { useThemeSettings } from './hooks/useThemeSettings'
import ThemePage from './pages/ThemePage'
import { defaultPageStorageKey, lastPageStorageKey, LAST_PAGE, offeredStartPages, readPageSetting, resolveStartPage, shouldRememberPage, writePageSetting } from './utils/defaultPage'
import { planDataQuery, resolvePlanData, type PlanDataResponse } from './utils/planData'
import { navigatePlanPage, reloadOnChunkError, resolvePage } from './utils/uiNavigation'

const AppsEditorPage = lazy(reloadOnChunkError(() => import('./pages/AppsEditorPage')))
const ChartsPage = lazy(reloadOnChunkError(() => import('./pages/ChartsPage')))
const DocsPage = lazy(reloadOnChunkError(() => import('./pages/DocsPage')))
const LogPage = lazy(reloadOnChunkError(() => import('./pages/LogPage')))
const ComponentsPage = lazy(reloadOnChunkError(() => import('./pages/ComponentsPage')))
const BrowsePage = lazy(reloadOnChunkError(() => import('./pages/BrowsePage')))
const KrakenKeyPage = lazy(reloadOnChunkError(() => import('./pages/KrakenKeyPage')))
const InternalsPage = lazy(reloadOnChunkError(() => import('./pages/InternalsPage')))
const ConfigPage = lazy(reloadOnChunkError(() => import('./pages/ConfigPage')))
const ComparePage = lazy(reloadOnChunkError(() => import('./pages/ComparePage')))
const AnnualPage = lazy(reloadOnChunkError(() => import('./pages/AnnualPage')))
const ChatPage = lazy(reloadOnChunkError(() => import('./pages/ChatPage')))
const AppsPage = lazy(reloadOnChunkError(() => import('./pages/AppsPage')))
const PredheatPage = lazy(reloadOnChunkError(() => import('./pages/PredheatPage')))
const EntitiesPage = lazy(reloadOnChunkError(() => import('./pages/EntitiesPage')))
const EntityHistoryPage = lazy(reloadOnChunkError(() => import('./pages/EntityHistoryPage')))
const DiscoveryPage = lazy(reloadOnChunkError(() => import('./pages/DiscoveryPage')))
const CardsPage = lazy(reloadOnChunkError(() => import('./pages/CardsPage')))
const OverviewPage = lazy(reloadOnChunkError(() => import('./pages/OverviewPage')))
const SolarPage = lazy(reloadOnChunkError(() => import('./pages/SolarPage')))
const PluginPage = lazy(reloadOnChunkError(() => import('./pages/PluginPage')))

import type { PlanData } from './types/plan'
import type { PredbatStatus } from './types/status'
import type { PowerFlowData } from './types/powerFlow'

import './App.css'
import { snapshotState } from './utils/dataFreshness'

/*
 * Under HA ingress, reloading HA's page opens a new ingress session;
 * reloading only Predbat's frame would reuse the expired one.
 */
function reloadHomeAssistant() {
  try {
    window.top!.location.reload()
  } catch {
    window.location.reload()
  }
}

type ApiSource = 'plan' | 'status' | 'powerFlow'
const defaultPages = defaultPageOptions.map(option => option.value)
const startPageOptions = [{ value: LAST_PAGE, label: 'Last opened page' }, ...defaultPageOptions]
const startPages = startPageOptions.map(option => option.value)

type PageLoadBoundaryState = { failed: boolean; page: string }

/** Show a message in place of a page that fails to load or render, until another page is opened. */
class PageLoadBoundary extends Component<{ page: string; children: ReactNode }, PageLoadBoundaryState> {
  state: PageLoadBoundaryState = { failed: false, page: this.props.page }

  static getDerivedStateFromProps(props: { page: string }, state: PageLoadBoundaryState) {
    return props.page === state.page ? null : { failed: false, page: props.page }
  }

  static getDerivedStateFromError() {
    return { failed: true }
  }

  render() {
    return this.state.failed ? <main id="main-content" tabIndex={-1}><div className="page-loading" role="alert">This page could not be loaded. Reload to try again.</div></main> : this.props.children
  }
}

/** Coordinates dashboard polling and refreshes the plan after a calculation completes. */
function App() {
  const themeSettings = useThemeSettings()
  const [, setNavigationRevision] = useState(0)
  useEffect(() => {
    const update = () => setNavigationRevision((revision) => revision + 1)
    window.addEventListener('popstate', update)
    return () => window.removeEventListener('popstate', update)
  }, [])
  const pathname = window.location.pathname
  const [defaultPage, setDefaultPage] = useState(() => readPageSetting(defaultPageStorageKey(pathname), startPages, 'dash'))
  const [initialDefaultPage] = useState(() => resolveStartPage(defaultPage, readPageSetting(lastPageStorageKey(pathname), defaultPages, 'dash'), defaultPages))
  const currentPage = resolvePage(window.location.pathname, window.location.search, initialDefaultPage)
  useEffect(() => {
    if (shouldRememberPage(currentPage, defaultPages)) writePageSetting(lastPageStorageKey(pathname), currentPage)
  }, [currentPage, pathname])
  // A bare /ui/ URL may show the default page, so fast navigation is told the page actually shown.
  const navigate = (event: MouseEvent<HTMLElement>) => navigatePlanPage(event, currentPage)

  const changeDefaultPage = (page: string) => {
    setDefaultPage(page)
    writePageSetting(defaultPageStorageKey(pathname), page)
  }

  const API_FAILURE_THRESHOLD = 2
  const REQUEST_TIMEOUT_MS = 30_000

  const API_SOURCE_NAMES: Record<ApiSource, string> = {
    plan: 'Plan data',
    status: 'Status',
    powerFlow: 'Power flow'
  }

  /*
   * Dashboard data.
   */

  const previousCalculatingRef = useRef<boolean | null>(null)

  const [planData, setPlanData] = useState<PlanData | null>(null)
  const planDataRef = useRef<PlanData | null>(null)

  const [statusData, setStatusData] = useState<PredbatStatus | null>(null)

  const [powerFlowData, setPowerFlowData] = useState<PowerFlowData | null>(null)
  const [powerFlowUpdatedAt, setPowerFlowUpdatedAt] = useState<number | null>(null)
  const [freshnessNow, setFreshnessNow] = useState(() => Date.now())

  useEffect(() => {
    const timer = window.setInterval(() => setFreshnessNow(Date.now()), 30_000)
    return () => window.clearInterval(timer)
  }, [])

  const [navigationCollapsed, setNavigationCollapsed] = useState<boolean>(() => {
    try {
      return localStorage.getItem('predbat-navigation-collapsed') === 'true'
    } catch {
      return false
    }
  })

  useEffect(() => {
    try {
      localStorage.setItem('predbat-navigation-collapsed', String(navigationCollapsed))
    } catch {
      // Navigation preference is non-critical.
    }
  }, [navigationCollapsed])

  const [navigationLayout, setNavigationLayout] = useStoredState<'side' | 'horizontal'>(
    'predbat-navigation-layout',
    'horizontal',
    ['side', 'horizontal']
  )
  const [themePreference, setThemePreference, resolvedTheme] = useThemePreference()
  const [textSize, setTextSize] = useStoredState<'standard' | 'large'>('predbat-text-size', 'standard', ['standard', 'large'])
  useEffect(() => {
    document.documentElement.dataset.textSize = textSize
  }, [textSize])

  /*
   * Errors from the three polling APIs.
   *
   * Each endpoint gets its own error so that recovery of one
   * endpoint doesn't accidentally clear another endpoint's
   * warning.
   */
  const [apiErrors, setApiErrors] = useState<Partial<Record<ApiSource, string>>>({})

  /*
   * Used when the dashboard cannot complete its initial load.
   *
   * This is different from the non-blocking warning shown when
   * already-loaded dashboard data becomes temporarily stale.
   */
  const [requestAvailability, setRequestAvailability] = useState<Partial<Record<ApiSource, boolean>>>({})
  const [initialLoadComplete, setInitialLoadComplete] = useState(false)

  /*
   * Control errors are shown immediately.
   *
   * Unlike polling, a failed user action should not require two
   * consecutive failures before the user is told about it.
   */
  const [controlError, setControlError] = useState<string | null>(null)
  const [updateRequested, setUpdateRequested] = useState(false)
  const [configUpdatePending, setConfigUpdatePending] = useState(false)
  const [chartLoading, setChartLoading] = useState(false)
  const [retrying, setRetrying] = useState(false)

  useEffect(() => {
    if (!updateRequested) return

    const timeout = window.setTimeout(() => setUpdateRequested(false), 15_000)
    return () => window.clearTimeout(timeout)
  }, [updateRequested])

  /*
   * Consecutive failure count for each endpoint.
   *
   * useRef is used because changing these counters does not
   * itself need to trigger a render.
   */
  const failedFetchesRef = useRef<Record<ApiSource, number>>({
    plan: 0,
    status: 0,
    powerFlow: 0
  })

  // Requests under way for each endpoint, so a slow server isn't sent another poll on top of them.
  const inFlightRef = useRef<Record<ApiSource, number>>({
    plan: 0,
    status: 0,
    powerFlow: 0
  })

  /*
   * Record a successful request.
   *
   * Only clear the error belonging to this API source.
   */
  function recordFetchSuccess(source: ApiSource) {
    failedFetchesRef.current[source] = 0
    setRequestAvailability((current) => current[source] === true ? current : { ...current, [source]: true })

    setApiErrors((current) => {
      if (!current[source]) {
        return current
      }

      const next = {
        ...current
      }

      delete next[source]

      return next
    })
  }

  /*
   * Record a failed request.
   *
   * A single missed poll is ignored because Predbat may simply
   * be restarting or recomputing.
   *
   * After two consecutive failures we show the user a warning.
   */
  function recordFetchFailure(source: ApiSource, error: unknown) {
    failedFetchesRef.current[source] += 1

    const failureCount = failedFetchesRef.current[source]

    // A source that has loaded before rides out one missed poll, like apiErrors below.
    setRequestAvailability((current) => current[source] === false || (current[source] === true && failureCount < API_FAILURE_THRESHOLD) ? current : { ...current, [source]: false })

    console.error(`Unable to fetch Predbat ${API_SOURCE_NAMES[source]}:`, error)

    if (failureCount < API_FAILURE_THRESHOLD) {
      return
    }

    const detail = error instanceof Error ? error.message : 'Unknown error'

    setApiErrors((current) => ({
      ...current,

      [source]: `${API_SOURCE_NAMES[source]} could not be refreshed. ${detail}`
    }))
  }

  /*
   * Shared GET request helper.
   *
   * fetch() does NOT throw for HTTP 404, 500 or 503 responses,
   * so response.ok must be checked explicitly.
   *
   * JSON parsing errors are also caught here.
   */
  async function fetchJson<T>(source: ApiSource, url: string): Promise<T> {
    inFlightRef.current[source] += 1

    try {
      const response = await fetch(url, {
        cache: 'no-store',
        // Safari 15 and Chrome before 103 have no AbortSignal.timeout; there a request just has no limit
        signal: AbortSignal.timeout?.(REQUEST_TIMEOUT_MS)
      })

      if (!response.ok) {
        throw new Error(`HTTP ${response.status}`)
      }

      const data = (await response.json()) as T

      recordFetchSuccess(source)

      return data
    } catch (error) {
      recordFetchFailure(source, error)

      throw error
    } finally {
      inFlightRef.current[source] -= 1
    }
  }

  /*
   * Fetch the Predbat plan.
   */
  async function fetchPlan() {
    const response = await fetchJson<PlanDataResponse>('plan', '../api/plan_data' + planDataQuery(planDataRef.current))
    const data = resolvePlanData(response, planDataRef.current)

    if (!data) return null

    if (data !== planDataRef.current) {
      planDataRef.current = data
      setPlanData(data)
    }

    return data
  }

  async function fetchStatus() {
    const data = await fetchJson<PredbatStatus>('status', '../api/status')

    /*
     * Remember whether Predbat was calculating on the
     * previous status poll.
     */
    const previousCalculating = previousCalculatingRef.current

    /*
     * Store the latest state ready for the next poll.
     */
    previousCalculatingRef.current = data.calculating

    setStatusData(data)
    if (data.updating) setUpdateRequested(false)

    /*
     * Predbat has just completed a calculation.
     *
     * Re-fetch the plan once so the UI immediately gets
     * the newly calculated rows.
     */
    if (previousCalculating === true && data.calculating === false) {
      fetchPlan().catch(() => {
        /*
         * fetchPlan() already handles/logs its own
         * API failure.
         */
      })
    }
  }

  /*
   * Fetch live Power Flow data.
   */
  async function fetchPowerFlow() {
    const data = await fetchJson<PowerFlowData>('powerFlow', '../api/power_flow')

    setPowerFlowData(data)
    setPowerFlowUpdatedAt(data.updated_at == null ? null : data.updated_at * 1000)
  }

  /*
   * Update a Predbat control.
   *
   * Control failures are reported immediately because the user
   * has deliberately requested an action.
   */
  async function updateControl(control: string, value: string | boolean) {
    try {
      const response = await fetch('../api/dashboard_control', {
        method: 'POST',

        headers: {
          'Content-Type': 'application/json'
        },

        body: JSON.stringify({
          control,
          value
        })
      })

      if (!response.ok) {
        throw new Error(`HTTP ${response.status}`)
      }

      /*
       * The actual control request succeeded.
       */
      setControlError(null)
    } catch (error) {
      console.error('Unable to update Predbat control:', error)

      const detail = error instanceof Error ? error.message : 'Unknown error'

      setControlError(`Predbat could not update the requested setting. ${detail}`)

      return
    }

    /*
     * Re-read Predbat's real state after a successful change.
     *
     * Keep this outside the control try/catch. If refreshing
     * Status fails, that is a Status API problem rather than a
     * failed control change.
     */
    fetchStatus().catch(() => {
      /*
       * fetchStatus() already records/logs its own failure.
       */
    })
  }

  async function installLatestUpdate() {
    setUpdateRequested(true)

    try {
      const response = await fetch('../api/service', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          service: 'update/install',
          data: { entity_id: 'update.predbat_version' }
        })
      })

      if (!response.ok) throw new Error(`HTTP ${response.status}`)

      const result = await response.json() as { result?: unknown } | null
      if (result?.result === 'error') throw new Error('Home Assistant rejected the update request')

      setControlError(null)
      fetchStatus().catch(() => {
        // Polling will retry if Predbat restarts before returning status.
      })
    } catch (error) {
      console.error('Unable to start the Predbat update:', error)
      const detail = error instanceof Error ? error.message : 'Unknown error'
      setControlError(`Predbat could not start the update. ${detail}`)
      setUpdateRequested(false)
    }
  }

  /*
   * Manual retry used by the error notice.
   */
  async function retryAll() {
    setControlError(null)
    setRetrying(true)

    await Promise.allSettled([fetchPlan(), fetchStatus(), fetchPowerFlow()])
    setRetrying(false)
  }

  useEffect(() => {
    let cancelled = false

    /*
     * Initial load is slightly different from polling.
     *
     * Promise.allSettled() allows all three requests to complete
     * independently. A Power Flow failure therefore doesn't stop
     * Plan or Status from loading.
     */
    async function initialLoad() {
      await Promise.allSettled([fetchPlan(), fetchStatus(), fetchPowerFlow()])

      if (!cancelled) setInitialLoadComplete(true)
    }

    initialLoad()

    /*
     * Status is live operational data.
     */
    const statusTimer = window.setInterval(() => {
      if (document.hidden || inFlightRef.current.status) return

      fetchStatus().catch(() => {
        /*
         * Error handling is performed by fetchJson().
         */
      })
    }, 5000)

    /*
     * The plan changes less frequently.
     */
    const planTimer = window.setInterval(() => {
      if (document.hidden || inFlightRef.current.plan) return

      fetchPlan().catch(() => {
        /*
         * Error handling is performed by fetchJson().
         */
      })
    }, 30000)

    /*
     * Power Flow is live data.
     */
    const powerFlowTimer = window.setInterval(() => {
      if (document.hidden || inFlightRef.current.powerFlow) return

      fetchPowerFlow().catch(() => {
        /*
         * Error handling is performed by fetchJson().
         */
      })
    }, 5000)

    /*
     * The timers skip their polls while the tab is hidden, so a forgotten
     * background tab doesn't keep Predbat busy. Poll at once when the tab
     * comes back rather than showing stale data until the next tick.
     */
    function refreshOnVisible() {
      if (!document.hidden) {
        Promise.allSettled([fetchPlan(), fetchStatus(), fetchPowerFlow()])
      }
    }

    document.addEventListener('visibilitychange', refreshOnVisible)

    return () => {
      cancelled = true

      document.removeEventListener('visibilitychange', refreshOnVisible)
      window.clearInterval(statusTimer)
      window.clearInterval(planTimer)
      window.clearInterval(powerFlowTimer)
    }
  }, [])

  /*
   * Select the highest-priority warning to display.
   *
   * A failed control action comes first because it was initiated
   * directly by the user.
   */
  const apiWarning =
    controlError ?? apiErrors.plan ?? apiErrors.status ?? apiErrors.powerFlow ?? null

  const updating = statusData?.updating === true || configUpdatePending
  const calculating = statusData?.calculating === true && !apiErrors.status

  // A modal dialog ignores the inert shell around it, so it is blocked by itself during an update
  useEffect(() => {
    if (!updating) return
    const dialogs = document.querySelectorAll<HTMLDialogElement>('dialog[open]')
    dialogs.forEach((dialog) => { dialog.inert = true })
    return () => dialogs.forEach((dialog) => { dialog.inert = false })
  }, [updating])

  const active = updating || calculating
  const planTimestamp = planData?.plan?.timestamp ? Date.parse(planData.plan.timestamp) : null
  const planFreshness = snapshotState(planTimestamp, freshnessNow, 30 * 60_000, Boolean(apiErrors.plan))
  const powerFreshness = snapshotState(powerFlowUpdatedAt, freshnessNow, 10 * 60_000, Boolean(apiErrors.powerFlow))
  const livePowerFlow = powerFreshness === 'unavailable' ? null : powerFlowData
  const pluginPages = statusData?.plugin_pages ?? []
  const navigationPlanStatus = apiErrors.status ? 'unavailable' : active ? 'calculating' : statusData?.calculating === false && planData?.plan ? planFreshness === 'current' ? 'ready' : planFreshness === 'stale' ? 'stale' : 'unavailable' : 'unavailable'
  const activityOverlay = active || chartLoading ? (
    <div className={`plan-calculating-overlay ${updating ? '' : 'is-non-blocking'}`} role="status" aria-live="polite">
      {chartLoading && !updating && (
        <div className="plan-calculating-message chart-loading-message">
          <span className="plan-calculating-spinner" aria-hidden="true" />
          <strong>Loading chart data…</strong>
        </div>
      )}
      {active && <div className="plan-calculating-message">
        <span className="plan-calculating-spinner" aria-hidden="true" />

        <div>
          <strong>{updating ? 'Updating Predbat' : 'Recalculating plan'}</strong>

          <span>{updating ? 'Downloading and installing the selected version…' : 'Further changes will be included in the next calculation.'}</span>
        </div>
      </div>}
    </div>
  ) : null

  const pageLabel = currentPage === 'plugin'
    ? pluginPages.find((page) => page.id === new URLSearchParams(window.location.search).get('id'))?.title
    : currentPage === 'chat' ? 'Chat' : defaultPageOptions.find((option) => option.value === currentPage)?.label
  useEffect(() => {
    document.title = pageLabel ? `${pageLabel} | Predbat` : 'Predbat'
  }, [pageLabel])

  const statusCard = statusData && (
    <StatusCard
      status={statusData.status}
      detail={statusData.detail}
      debug={statusData.debug}
      healthy={statusData.healthy}
      mode={statusData.mode}
      version={statusData.version}
      latestVersion={statusData.latest_version}
      updateAvailable={statusData.update_available}
      updating={updating || updateRequested}
      lastUpdated={planFreshness === 'unavailable' ? null : planData?.plan?.timestamp ?? null}
      configErrors={statusData.config_errors}
      active={statusData.active}
      readOnly={statusData.read_only}
      statusNotify={statusData.status_notify}
      onModeChange={(value) => updateControl('mode', value)}
      onActiveChange={(value) => updateControl('active', value)}
      onReadOnlyChange={(value) => updateControl('set_read_only', value)}
      onStatusNotifyChange={(value) => updateControl('set_status_notify', value)}
      onUpdate={installLatestUpdate}
    />
  )

  function renderShell(content: ReactNode) {
    return (
      <>
        <a className="skip-link" href="#main-content">Skip to main content</a>
        <div
          className={`app-shell ${navigationCollapsed ? 'navigation-collapsed' : ''} ${navigationLayout === 'horizontal' ? 'navigation-horizontal' : ''} ${updating ? 'is-calculating' : ''}`}
          inert={updating}
          aria-busy={updating}
        >
          <AppNavigation
            currentPage={currentPage}
            collapsed={navigationCollapsed}
            onCollapsedChange={setNavigationCollapsed}
            layout={navigationLayout}
            resolvedTheme={resolvedTheme}
            planStatus={navigationPlanStatus}
            batterySoc={livePowerFlow?.soc_percent ?? null}
            batteryStale={powerFreshness === 'stale'}
            socBoundaries={themeSettings.draft.socBoundaries}
            chatEnabled={statusData?.chat_enabled ?? false}
            pluginPages={pluginPages}
            configErrors={statusData?.config_errors ?? 0}
            version={statusData?.version ?? ''}
          />
          <div className="app-content"><PageLoadBoundary page={currentPage}>{content}</PageLoadBoundary></div>
        </div>
        {activityOverlay}
      </>
    )
  }

  // Pages that don't wait for the dashboard's data. Object.hasOwn below, as currentPage comes from the address bar.
  const standalonePages: Record<string, ReactNode> = {
    theme: (
      <ThemePage
        {...themeSettings}
        defaultPage={defaultPage}
        onDefaultPageChange={changeDefaultPage}
        defaultPageOptions={offeredStartPages(startPageOptions, defaultPage)}
        appearance={{ theme: themePreference, setTheme: setThemePreference, layout: navigationLayout, setLayout: setNavigationLayout, textSize, setTextSize }}
        hasCar={planData ? planData.plan.num_cars > 0 : undefined}
        hasHeatPump={powerFlowData ? powerFlowData.ashp !== null : undefined}
      />
    ),
    apps_editor: <AppsEditorPage />,
    docs: <DocsPage />,
    log: <LogPage />,
    components: <ComponentsPage />,
    discovery: <DiscoveryPage />,
    cards: <CardsPage />,
    browse: <BrowsePage />,
    kraken_key: <KrakenKeyPage />,
    internals: <InternalsPage />,
    config: <ConfigPage onUpdatePendingChange={setConfigUpdatePending} />,
    compare: <ComparePage socBoundaries={themeSettings.draft.socBoundaries} />,
    annual: <AnnualPage />,
    solar: <SolarPage generatedToday={livePowerFlow?.totals.pv_today ?? null} timezone={planData?.plan?.timezone} />,
    chat: <ChatPage />,
    apps: <AppsPage />,
    predheat: <PredheatPage />,
    // The entity list, or one entity's history when the address names it
    entity: new URLSearchParams(window.location.search).get('entity_id') ? <EntityHistoryPage /> : <EntitiesPage timezone={planData?.plan?.timezone} />,
    plugin: <PluginPage pages={pluginPages} />
  }

  if (Object.hasOwn(standalonePages, currentPage)) {
    return renderShell(
      <main id="main-content" tabIndex={-1} onClick={navigate}>
        <Suspense fallback={<div role="status" aria-live="polite">Loading…</div>}>{standalonePages[currentPage]}</Suspense>
      </main>
    )
  }

  // Keep navigation and diagnostics available before a plan exists.
  if (!planData?.plan || !statusData) {
    const loadFailed = requestAvailability.plan === false || requestAvailability.status === false
    return renderShell(
      <main id="main-content" tabIndex={-1} className="dashboard-main">
        {!initialLoadComplete ? (
          <div className="dashboard-loading-status" role="status">Loading Predbat dashboard…</div>
        ) : (
          <div className="dashboard-load-error" role="status">
            <h1>{loadFailed ? 'Unable to load Predbat data' : 'No plan available'}</h1>
            <span>{loadFailed ? 'Predbat dashboard data could not be loaded. Predbat may still be starting.' : 'Predbat has not published a plan yet. Check the status and log for more information.'}</span>
            <button type="button" className="button" onClick={retryAll} disabled={retrying}>{retrying ? 'Retrying…' : 'Retry'}</button>
          </div>
        )}
        {apiWarning && (
          <div className="api-error-notice" role="alert">
            <span>{apiWarning}</span>
            {/* Reload HA's page, not this frame, so an expired ingress session is replaced (batpred#6713) */}
            <button type="button" className="button" onClick={reloadHomeAssistant}>
              Reload
            </button>
          </div>
        )}
        {statusData && (
          <>
            {statusCard}
            {livePowerFlow && <PowerFlow data={livePowerFlow} stale={powerFreshness === 'stale'} socBoundaries={themeSettings.draft.socBoundaries} />}
            <DebugPanel planData={planData} statusData={statusData} powerFlowData={powerFlowData} />
          </>
        )}
      </main>
    )
  }

  return renderShell(
    <main id="main-content" tabIndex={-1} onClick={navigate} className={currentPage === 'plan' || currentPage === 'charts' || currentPage === 'overview' ? undefined : 'dashboard-main'}>
      {currentPage === 'dash' && <h1 className="visually-hidden">Predbat Dashboard</h1>}

      {currentPage === 'plan' ? (
        <PlanPage
          plan={planData.plan}
          mode={statusData.mode}
          batterySoc={livePowerFlow?.soc_percent ?? null}
          batteryStale={powerFreshness === 'stale'}
          socBoundaries={themeSettings.draft.socBoundaries}
          yesterday={planData.yesterday}
          historyDays={planData.history_days ?? []}
          historyDayEvents={planData.history_day_events ?? {}}
          baseline={planData.baseline}
          overrides={planData.overrides}
          onOverrideSubmitted={() => {
            fetchStatus().catch(() => {
              /*
               * fetchStatus() already handles its API error.
               */
            })
            // The plan carries the overrides, so the slot is marked straight away, not at the next poll
            fetchPlan().catch(() => {})
          }}
        />
      ) : currentPage === 'overview' ? (
        livePowerFlow ? (
          <Suspense fallback={<div className="page-loading">Loading overview…</div>}>
            <OverviewPage plan={planData.plan} powerFlow={livePowerFlow} devBuild={statusData?.dev_build === true} updatedAt={powerFlowUpdatedAt} socBoundaries={themeSettings.draft.socBoundaries} />
          </Suspense>
        ) : (
          <div className="page-loading">Live readings are unavailable. Waiting for Predbat to complete a power refresh.</div>
        )
      ) : currentPage === 'charts' ? (
        <Suspense fallback={<div className="page-loading">Loading charts…</div>}>
          <ChartsPage plan={planData.plan} loadMlEnabled={statusData.load_ml_enabled} predheatEnabled={statusData.predheat_enabled === true} onLoadingChange={setChartLoading} />
        </Suspense>
      ) : (
        <>
          {apiWarning && (
            <div className="api-error-notice" role="alert">
              <span>{apiWarning}</span>
              {/* Reload HA's page, not this frame, so an expired ingress session is replaced (batpred#6713) */}
              <button type="button" className="button" onClick={reloadHomeAssistant}>
                Reload
              </button>
            </div>
          )}

          {statusCard}

          <PlanSummary plan={planData.plan} mode={statusData.mode} batterySoc={livePowerFlow?.soc_percent ?? null} batteryStale={powerFreshness === 'stale'} socBoundaries={themeSettings.draft.socBoundaries} />

          <PlanDescription description={planData.plan?.description} />

          <SolarForecastCard generatedToday={livePowerFlow?.totals.pv_today ?? null} />

          {livePowerFlow ? (
            <PowerFlow data={livePowerFlow} stale={powerFreshness === 'stale'} socBoundaries={themeSettings.draft.socBoundaries} />
          ) : (
            <p className="data-freshness">Live power readings are unavailable. Startup defaults are not shown.</p>
          )}

          <MetricsPanel lastStarted={statusData.last_started} now={freshnessNow} socBoundaries={themeSettings.draft.socBoundaries} timezone={planData.plan?.timezone} />

          <DebugPanel
            planData={planData}
            statusData={statusData}
            powerFlowData={powerFlowData}
          />
        </>
      )}
    </main>
  )
}

export default App
