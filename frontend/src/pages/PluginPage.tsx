import { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react'

import type { PluginPageSummary } from '../types/status'
import { activatePluginScripts, pluginFragmentUrl, predbatHelper, type PredbatHelper } from '../utils/pluginPages'

import './PluginPage.css'

declare global {
  interface Window {
    predbat?: PredbatHelper
  }
}

type FragmentState =
  | { status: 'loading' }
  | { status: 'ready'; html: string }
  | { status: 'error'; message: string }

/**
 * Shows a page registered by a plugin inside the modern interface.
 *
 * The plugin's handler returns an HTML fragment (no html/head/body), which is
 * placed in this page's container. The fragment owns its heading, styles and
 * scripts, exactly as on the classic /plugin/<path> page.
 */
export default function PluginPage({ pages }: { pages: PluginPageSummary[] }) {
  const id = new URLSearchParams(window.location.search).get('id') ?? ''
  const title = pages.find((page) => page.id === id)?.title ?? 'Plugin page'
  const [state, setState] = useState<FragmentState>({ status: 'loading' })
  const contentRef = useRef<HTMLDivElement>(null)

  const load = useCallback((signal?: AbortSignal) => {
    setState({ status: 'loading' })
    fetch(pluginFragmentUrl(window.location.search), { cache: 'no-store', signal })
      .then(async (response) => {
        const text = await response.text()
        if (!response.ok) throw new Error(text.trim() || `HTTP ${response.status}`)
        setState({ status: 'ready', html: text })
      })
      .catch((error: unknown) => {
        if (signal?.aborted) return
        setState({ status: 'error', message: error instanceof Error ? error.message : String(error) })
      })
  }, [])

  useEffect(() => {
    const controller = new AbortController()
    load(controller.signal)
    return () => controller.abort()
  }, [load])

  /*
   * The fragment is plugin-authored HTML, trusted the same way as on the
   * classic page that has always rendered it. React must not manage these
   * nodes, so they are written straight into an otherwise empty container.
   */
  useLayoutEffect(() => {
    const container = contentRef.current
    if (!container) return
    if (state.status !== 'ready') {
      container.innerHTML = ''
      return
    }
    window.predbat = predbatHelper(window.location.href)
    container.innerHTML = state.html
    activatePluginScripts(container)
  }, [state])

  return (
    <section className="plugin-page" aria-busy={state.status === 'loading'}>
      {state.status === 'loading' && <div className="plugin-page-message" role="status">Loading {title}…</div>}
      {state.status === 'error' && (
        <div className="plugin-page-message is-error" role="alert">
          Unable to load {title}: {state.message} <button type="button" onClick={() => load()}>Retry</button>
        </div>
      )}
      <div ref={contentRef} className="plugin-page-content" />
    </section>
  )
}
