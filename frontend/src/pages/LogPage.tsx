import { useEffect, useRef, useState } from 'react'

import { FontAwesomeIcon } from '@fortawesome/react-fontawesome'
import { faDownload, faFilterCircleXmark, faPause, faPlay, faRotate } from '@fortawesome/free-solid-svg-icons'

import LogExcludeDialog from '../components/LogExcludeDialog'
import { pollWhileVisible } from '../utils/polling'
import { excludePhrases, mergeLogLines, type LogLine } from '../utils/log'

import './LogPage.css'

type LogLevel = Exclude<LogLine['type'], 'log'>

type LogResponse = {
  status: 'success' | 'error'
  message?: string
  total_lines: number
  returned_lines: number
  search_matches?: number
  lines: LogLine[]
}

/** After a gap this long the log may have been rotated and grown back past its old length, so load it again in full. */
const MAX_GAP_MS = 10_000

/** The most new lines one poll asks for. */
const MAX_NEW_LINES = 200

const LEVELS: { value: LogLevel; label: string }[] = [
  { value: 'info', label: 'Info' },
  { value: 'warning', label: 'Warnings' },
  { value: 'error', label: 'Errors' }
]

const EXCLUDE_KEY = 'predbat-log-exclude'

/** Display and incrementally refresh the Predbat log. */
export default function LogPage() {
  const viewerRef = useRef<HTMLDivElement>(null)
  // None selected shows every line, including those with no level
  const [levels, setLevels] = useState<LogLevel[]>(['warning', 'error'])
  const [search, setSearch] = useState('')
  const [exclude, setExclude] = useState(() => {
    try {
      return localStorage.getItem(EXCLUDE_KEY) ?? ''
    } catch {
      return ''
    }
  })
  const [editingExclude, setEditingExclude] = useState(false)
  const [lines, setLines] = useState<LogLine[]>([])
  const [paused, setPaused] = useState(false)
  const [autoScroll, setAutoScroll] = useState(true)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [totalLines, setTotalLines] = useState(0)
  const [searchMatches, setSearchMatches] = useState<number | null>(null)
  const [refreshKey, setRefreshKey] = useState(0)

  useEffect(() => {
    let cancelled = false
    let stopPolling: (() => void) | undefined
    let knownLines = 0
    let fetching = false
    let lastFetch = Date.now()
    // Set until a full load succeeds, and again when the lines shown no longer join up with the new ones
    let reset = true

    async function fetchLines() {
      if (fetching) return
      fetching = true
      if (Date.now() - lastFetch > MAX_GAP_MS) reset = true
      try {
        const params = new URLSearchParams({
          filter: 'all',
          levels: levels.join(','),
          // The last known line is the empty one after the final newline, where the next entry is written
          since: reset ? '0' : String(Math.max(0, knownLines - 2)),
          max_lines: String(reset ? 1024 : MAX_NEW_LINES)
        })
        if (search.trim()) params.set('search', search.trim())
        const phrases = excludePhrases(exclude)
        if (phrases.length) params.set('exclude', phrases.join('\n'))
        const response = await fetch(`../api/log?${params}`, { cache: 'no-store' })
        if (!response.ok) throw new Error(`HTTP ${response.status}`)
        const data = await response.json() as LogResponse
        if (data.status !== 'success') throw new Error(data.message ?? 'Unable to load the log')
        if (cancelled) return

        // Fewer lines: the oldest log file was dropped, so every line number has moved. A full reply: older new lines may be missing from it.
        if (!reset && (data.total_lines < knownLines || data.returned_lines >= MAX_NEW_LINES)) {
          reset = true
          return
        }

        const replace = reset
        reset = false
        knownLines = data.total_lines
        setLines((current) => mergeLogLines(replace ? [] : current, data.lines))
        setTotalLines(data.total_lines)
        setSearchMatches(search.trim() ? (data.search_matches ?? data.returned_lines) : null)
        setError('')
      } catch (reason) {
        if (!cancelled) setError(reason instanceof Error ? reason.message : 'Unable to load the log')
      } finally {
        if (!cancelled) setLoading(false)
        fetching = false
        lastFetch = Date.now()
      }
    }

    const delay = window.setTimeout(async () => {
      await fetchLines()
      if (!cancelled && !paused) stopPolling = pollWhileVisible(() => void fetchLines(), 2000)
    }, search ? 350 : 0)

    return () => {
      cancelled = true
      window.clearTimeout(delay)
      stopPolling?.()
    }
  }, [levels, search, exclude, paused, refreshKey])

  useEffect(() => {
    if (autoScroll && viewerRef.current) viewerRef.current.scrollTop = 0
  }, [lines, autoScroll])

  function saveExclude(value: string) {
    setExclude(value)
    try {
      localStorage.setItem(EXCLUDE_KEY, value)
    } catch {
      // Browsers may disable storage; it still applies until the page is closed.
    }
  }

  const excludeCount = excludePhrases(exclude).length

  return (
    <section className="log-page">
      <header className="log-page-header">
        <div>
          <h1>Log</h1>
          <p>{searchMatches === null ? `${lines.length} of ${totalLines} lines` : `${searchMatches} matches`}{paused ? ' · Updates paused' : ' · Live updates'}</p>
        </div>
        <div className="log-page-actions">
          <button type="button" className="button" onClick={() => setPaused((value) => !value)}>
            <FontAwesomeIcon icon={paused ? faPlay : faPause} />
            {paused ? 'Resume' : 'Pause'}
          </button>
          <button type="button" className="button" onClick={() => setRefreshKey((value) => value + 1)}>
            <FontAwesomeIcon icon={faRotate} />
            Refresh
          </button>
          <a className="button" href="../debug_log">
            <FontAwesomeIcon icon={faDownload} />
            Download log
          </a>
          <a className="button" href="../debug_yaml">
            <FontAwesomeIcon icon={faDownload} />
            Download debug YAML
          </a>
          <a className="button" href="../debug_history_download_recent">
            <FontAwesomeIcon icon={faDownload} />
            Download debug history
          </a>
        </div>
      </header>

      <div className="log-page-toolbar">
        <div className="log-filter" role="group" aria-label="Log levels">
          <button type="button" className="button" aria-pressed={!levels.length} onClick={() => setLevels([])}>All</button>
          {LEVELS.map((item) => (
            <button
              type="button"
              className="button"
              aria-pressed={levels.includes(item.value)}
              key={item.value}
              onClick={() => setLevels((current) => current.includes(item.value) ? current.filter((level) => level !== item.value) : [...current, item.value])}
            >
              {item.label}
            </button>
          ))}
        </div>
        <input
          type="search"
          name="search"
          autoComplete="off"
          value={search}
          aria-label="Search the log"
          placeholder="Search the entire log…"
          onChange={(event) => setSearch(event.target.value)}
        />
        <button type="button" className={`button log-exclude-button${excludeCount ? ' is-active' : ''}`} aria-haspopup="dialog" onClick={() => setEditingExclude(true)}>
          <FontAwesomeIcon icon={faFilterCircleXmark} />
          {excludeCount ? `Excluding ${excludeCount}` : 'Exclude'}
        </button>
        <label>
          <input type="checkbox" checked={autoScroll} onChange={(event) => setAutoScroll(event.target.checked)} />
          Follow newest
        </label>
      </div>

      {error && <div className="log-page-error" role="alert">Unable to refresh the log: {error}</div>}
      <div className="log-viewer" ref={viewerRef} tabIndex={0} role="region" aria-label="Log lines" aria-busy={loading}>
        {loading && !lines.length ? (
          <div className="log-page-empty">Loading log…</div>
        ) : !lines.length ? (
          <div className="log-page-empty">No matching log entries.</div>
        ) : lines.map((line) => (
          <div className={`log-line is-${line.type}`} key={line.line_number}>
            <span className="log-line-number">{line.line_number}</span>
            <time>{line.raw_timestamp}</time>
            <span className="log-line-message">{line.raw_message}</span>
          </div>
        ))}
      </div>
      {editingExclude && <LogExcludeDialog value={exclude} onSave={saveExclude} onClose={() => setEditingExclude(false)} />}
    </section>
  )
}
