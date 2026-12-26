import { useCallback, useEffect, useRef, useState } from 'react'

import AnnualCompare from '../components/AnnualCompare'
import AnnualForm from '../components/AnnualForm'
import AnnualResults from '../components/AnnualResults'
import ConfirmDialog from '../components/ConfirmDialog'
import { annualFields, annualForm, runEnding, type AnnualForm as Form, type AnnualRun, type AnnualSetup, type AnnualStatus } from '../utils/annual'
import { withSessionStorage } from '../utils/uiNavigation'

import './AnnualPage.css'

const TABS = { configure: 'Configure', results: 'Results', compare: 'Compare' }
type Tab = keyof typeof TABS

/** Set in the tab that starts a run, so only that tab moves to the results when it ends. */
const STARTED_KEY = 'annualRunStarted'
const RUNNING_POLL_MS = 1000
const IDLE_POLL_MS = 5000

function readView() {
  const query = new URLSearchParams(window.location.search)
  const tab = query.get('tab') ?? ''
  return { tab: (tab in TABS ? tab : 'configure') as Tab, run: query.get('run') ?? '' }
}

const address = (tab: Tab, run: string) => `?${new URLSearchParams({ tab, ...(run && { run }) })}`

const message = (reason: unknown) => reason instanceof Error ? reason.message : 'Predbat could not be reached'

/** Estimate a year's costs and payback for different solar, battery and tariff choices. */
export default function AnnualPage() {
  const [view, setView] = useState(readView)
  const [setup, setSetup] = useState<AnnualSetup | null>(null)
  const [form, setForm] = useState<Form | null>(null)
  const [runs, setRuns] = useState<AnnualRun[] | null>(null)
  const [status, setStatus] = useState<AnnualStatus | null>(null)
  const [ended, setEnded] = useState<{ state: string, error: string | null } | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [setupError, setSetupError] = useState('')
  const [runsError, setRunsError] = useState('')
  const [notice, setNotice] = useState('')
  const [confirmReset, setConfirmReset] = useState(false)
  const pollNowRef = useRef(() => {})
  const newestRunRef = useRef<string | undefined>(undefined)

  /** Show a tab. It has its own address, so Back and bookmarks work. */
  const show = useCallback((tab: Tab, run = '') => {
    window.history.pushState(null, '', address(tab, run))
    setView({ tab, run })
  }, [])

  useEffect(() => {
    const update = () => setView(readView())
    window.addEventListener('popstate', update)
    return () => window.removeEventListener('popstate', update)
  }, [])

  const loadSetup = useCallback(async () => {
    try {
      const response = await fetch('../api/annual', { cache: 'no-store' })
      if (!response.ok) throw new Error(`HTTP ${response.status}`)
      const loaded = await response.json() as AnnualSetup
      setSetup(loaded)
      setForm(annualForm(loaded))
      setSetupError('')
    } catch (reason) {
      setSetupError(`Unable to load the settings: ${message(reason)}`)
    }
  }, [])

  const loadRuns = useCallback(async () => {
    try {
      const response = await fetch('../api/annual_runs', { cache: 'no-store' })
      if (!response.ok) throw new Error(`HTTP ${response.status}`)
      setRuns((await response.json() as { runs: AnnualRun[] }).runs)
      setRunsError('')
    } catch (reason) {
      setRunsError(`Unable to load the stored runs: ${message(reason)}`)
    }
  }, [])

  useEffect(() => {
    // oxlint-disable-next-line react/set-state-in-effect -- initial API load
    loadSetup()
    loadRuns()
  }, [loadSetup, loadRuns])

  // Polled even in a hidden tab: Predbat stores a finished run when it is next asked for the status.
  useEffect(() => {
    let timer = 0
    let active = true
    let wasRunning = false
    async function poll() {
      window.clearTimeout(timer)
      let wait = IDLE_POLL_MS
      try {
        const response = await fetch('../annual_status', { cache: 'no-store' })
        if (!response.ok) throw new Error(`HTTP ${response.status}`)
        const latest = await response.json() as AnnualStatus
        if (!active) return
        const ending = runEnding(latest, wasRunning, newestRunRef.current)
        wasRunning = latest.state === 'running'
        if (wasRunning) wait = RUNNING_POLL_MS
        newestRunRef.current = latest.runs?.[0]?.id
        setStatus(latest)
        if (wasRunning) setEnded(null)
        if (ending) {
          const startedHere = withSessionStorage((storage) => { const started = storage.getItem(STARTED_KEY); storage.removeItem(STARTED_KEY); return Boolean(started) }, false)
          setEnded({ state: ending, error: latest.error })
          await loadRuns()
          if (ending === 'complete' && startedHere && active) show('results')
        }
      } catch {
        // Predbat may be restarting; ask again
      }
      window.clearTimeout(timer)
      if (active) timer = window.setTimeout(poll, wait)
    }
    pollNowRef.current = poll
    void poll()
    return () => { active = false; window.clearTimeout(timer) }
  }, [loadRuns, show])

  /** Send one action to Predbat, returning whether it was accepted. */
  async function post(body: object, done: (setup: AnnualSetup) => void) {
    setBusy(true)
    setError('')
    setNotice('')
    try {
      const response = await fetch('../api/annual', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) })
      const result = await response.json().catch(() => ({})) as AnnualSetup & { error?: string }
      if (!response.ok) throw new Error(result.error ?? `HTTP ${response.status}`)
      done(result)
    } catch (reason) {
      setError(message(reason))
    } finally {
      setBusy(false)
    }
  }

  const fields = () => form && setup ? annualFields(form, setup.octopus.api_key) : {}
  const save = () => post({ action: 'save', fields: fields() }, (saved) => { setSetup(saved); setNotice('Settings saved.') })
  const run = () => post({ action: 'run', fields: fields() }, (saved) => {
    setSetup(saved)
    withSessionStorage((storage) => storage.setItem(STARTED_KEY, '1'), undefined)
    pollNowRef.current()
  })
  const reset = () => post({ action: 'reset' }, (defaults) => { setSetup(defaults); setForm(annualForm(defaults)); setNotice('Settings reset to your Predbat setup.') })
  const remove = (id: string) => post({ action: 'delete', run: id }, () => { setNotice('Run deleted.'); if (id === view.run) show('compare'); void loadRuns() })
  async function cancel() {
    try {
      await fetch('../annual_cancel', { method: 'POST' })
    } catch (reason) {
      setError(`Unable to cancel the run: ${message(reason)}`)
    }
    pollNowRef.current()
  }

  const running = status?.state === 'running'
  const percent = status?.total ? Math.round(status.completed / status.total * 100) : 0
  const selected = view.run || runs?.[0]?.id || ''

  return (
    <section className="annual-page">
      <header className="annual-header">
        <div><h1>What If</h1><p>See what a year would cost with different solar, battery and tariff choices. Nothing here changes how Predbat runs your home.</p></div>
        <nav aria-label="What If pages">{(Object.keys(TABS) as Tab[]).map((tab) => <a key={tab} href={address(tab, view.run)} aria-current={view.tab === tab ? 'page' : undefined} onClick={(event) => { if (event.metaKey || event.ctrlKey || event.shiftKey) return; event.preventDefault(); show(tab, view.run) }}>{TABS[tab]}</a>)}</nav>
      </header>

      {running && <div className="annual-card annual-progress">
        <div><strong>{status.message || 'Starting'}</strong><span>{percent}% · {status.elapsed} s</span></div>
        <progress max={100} value={percent} aria-label="Simulation progress" />
        <button type="button" className="annual-button" onClick={cancel}>Cancel</button>
      </div>}
      {ended && !running && <p className={`annual-notice ${ended.state === 'failed' ? 'is-error' : ''}`} role="status">
        {ended.state === 'complete' ? <>Run complete. {view.tab !== 'results' && <button type="button" className="annual-link" onClick={() => show('results')}>View the results</button>}</>
          : ended.state === 'failed' ? `The run failed${ended.error ? `: ${ended.error}` : '.'}` : 'The run was cancelled.'}
      </p>}
      {error && <p className="annual-notice is-error" role="alert">{error}</p>}
      {setupError && <p className="annual-notice is-error" role="alert">{setupError} <button type="button" className="annual-button" onClick={loadSetup}>Retry</button></p>}
      {runsError && <p className="annual-notice is-error" role="alert">{runsError} <button type="button" className="annual-button" onClick={loadRuns}>Retry</button></p>}
      {notice && <p className="annual-notice" role="status">{notice}</p>}

      {view.tab === 'configure' && (form && setup ? <>
        <div className="annual-actions">
          <button type="button" className="annual-button is-primary" disabled={busy || running} onClick={run}>{running ? 'Running…' : 'Run simulations'}</button>
          <button type="button" className="annual-button" disabled={busy} onClick={save}>Save settings</button>
          <button type="button" className="annual-button" disabled={busy} onClick={() => setConfirmReset(true)}>Reset to defaults</button>
        </div>
        <AnnualForm setup={setup} form={form} onChange={setForm} />
      </> : !setupError && <p className="annual-card">Loading settings…</p>)}
      {view.tab === 'results' && (runs ? <AnnualResults key={selected} runs={runs} run={selected} onSelect={(id) => show('results', id)} /> : !runsError && <p className="annual-card">Loading results…</p>)}
      {view.tab === 'compare' && (runs ? <AnnualCompare runs={runs} selected={selected} onSelect={(id) => show('results', id)} onDelete={remove} /> : !runsError && <p className="annual-card">Loading runs…</p>)}

      {confirmReset && <ConfirmDialog title="Reset to defaults" confirmLabel="Reset" onConfirm={reset} onClose={() => setConfirmReset(false)}><p>Go back to your Predbat settings and the standard defaults? Anything you have changed here will be lost.</p></ConfirmDialog>}
    </section>
  )
}
