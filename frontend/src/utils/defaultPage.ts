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
