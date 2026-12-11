/** Return the page represented by an internal navigation link. */
export function pageFromLink(href: string): string | null {
  if (!href.startsWith('./')) return null
  const [path, query] = href.slice(2).split('?')
  return new URLSearchParams(query).get('page') ?? (path || null)
}

/** Explicit links take precedence over the validated browser preference. */
export function resolveCurrentPage(pathname: string, search: string, preferred: string, allowed: readonly string[]): string {
  const pathPage = pathname.replace(/\/+$/, '').split('/').pop()
  const fallback = allowed.includes(preferred) ? preferred : 'dash'
  return pathPage === 'plugin' ? 'plugin' : new URLSearchParams(search).get('page') ?? (pathPage === 'ui' || !pathPage ? fallback : pathPage)
}

/** Scope the default-page preference to one Predbat installation. */
export function defaultPageStorageKey(pathname: string): string {
  const prefix = pathname.match(/^(.*\/)ui(?:\/|$)/)?.[1] ?? '/'
  return `predbat-default-page:${prefix}`
}

export const LAST_PAGE = 'last'

/** Scope the remembered page to the same installation as the preference. */
export function lastPageStorageKey(pathname: string): string {
  return defaultPageStorageKey(pathname).replace('predbat-default-page:', 'predbat-last-page:')
}

/** Read a validated page preference without saving the fallback. */
export function readPageSetting(key: string, allowed: readonly string[], fallback: string): string {
  try {
    const value = localStorage.getItem(key)
    return value !== null && allowed.includes(value) ? value : fallback
  } catch {
    return fallback
  }
}

/** Save a page preference when storage is available. */
export function writePageSetting(key: string, value: string): void {
  try {
    localStorage.setItem(key, value)
  } catch {
    // The current tab continues to work when storage is unavailable.
  }
}

/** Resolve the last-page choice, falling back to Dashboard. */
export function resolveStartPage(preferred: string, lastPage: string, allowed: readonly string[]): string {
  return preferred === LAST_PAGE ? (shouldRememberPage(lastPage, allowed) ? lastPage : 'dash') : preferred
}

/** Only remember supported pages that are suitable for reopening. */
export function shouldRememberPage(page: string, allowed: readonly string[]): boolean {
  return page !== 'theme' && page !== 'plugin' && allowed.includes(page)
}
