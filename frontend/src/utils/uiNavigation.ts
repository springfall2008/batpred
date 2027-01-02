import type { MouseEvent } from 'react'


/** Resolve the active page consistently for path and query URLs; a bare /ui/ URL shows the fallback (the default page). */
export function resolvePage(pathname: string, search: string, fallback = 'dash'): string {
  const pathPage = pathname.replace(/\/+$/, '').split('/').pop() ?? 'dash'
  return pathPage === 'plugin' ? 'plugin' : new URLSearchParams(search).get('page') ?? (pathPage === 'ui' || !pathPage ? fallback : pathPage)
}

/** Where the browser keeps the chart that the Charts page last showed, which a link can set to open another. */
export const SELECTED_CHART_KEY = 'predbat-chart-selected'

const fastPages = new Set(['dash', 'plan', 'charts', 'solar'])

/** Keep navigation between the read-only plan and solar pages in the client, leaving editors to normal navigation. */
export function navigatePlanPage(event: MouseEvent<HTMLElement>, shownPage?: string) {
  if (event.defaultPrevented || event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return
  const link = (event.target as Element).closest('a')
  if (!link || link.target || link.hasAttribute('download')) return
  const current = new URL(window.location.href)
  const target = new URL(link.href, current)
  const base = current.pathname.match(/^(.*\/ui)(?:\/|$)/)?.[1]
  if (!base || target.origin !== current.origin || !target.pathname.startsWith(`${base}/`) || target.hash) return
  const currentPage = shownPage ?? resolvePage(current.pathname, current.search)
  const targetPage = resolvePage(target.pathname, target.search)
  if (!fastPages.has(currentPage) || !fastPages.has(targetPage)) return
  event.preventDefault()
  if (target.href === current.href) return
  window.history.pushState(null, '', target.href)
  // A top-layout dropdown is uncontrolled and used to be reset by the page load.
  link.closest('details[name]')?.removeAttribute('open')
  window.dispatchEvent(new PopStateEvent('popstate'))
  window.scrollTo(0, 0)
  document.getElementById('main-content')?.focus({ preventScroll: true })
}

const chunkReloadKey = 'predbat-chunk-reload'

/** Run a sessionStorage access; browsers may disable storage, and the window.sessionStorage getter itself can throw. */
export function withSessionStorage<T>(access: (storage: Storage) => T, fallback: T): T {
  try {
    return access(window.sessionStorage)
  } catch {
    return fallback
  }
}

/** Reload once when a lazy page fails to load, such as a chunk from an older build after an update. */
export function reloadOnChunkError<T>(load: () => Promise<T>): () => Promise<T> {
  return () => load().then(module => {
    withSessionStorage(storage => storage.removeItem(chunkReloadKey), undefined)
    return module
  }, error => {
    // Without storage the reload can't be remembered and could loop, so report the error instead.
    const reload = withSessionStorage(storage => {
      if (storage.getItem(chunkReloadKey)) return false
      storage.setItem(chunkReloadKey, '1')
      return true
    }, false)
    if (!reload) throw error
    window.location.reload()
    return new Promise<T>(() => {})
  })
}
