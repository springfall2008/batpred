import type { MouseEvent } from 'react'

const fastPages = new Set(['dash', 'plan', 'charts'])

/** Keep read-only plan pages mounted while leaving editors to normal navigation. */
export function navigatePlanPage(event: MouseEvent<HTMLElement>) {
  if (event.defaultPrevented || event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return
  const link = (event.target as Element).closest('a')
  if (!link || link.target || link.hasAttribute('download')) return
  const current = new URL(window.location.href)
  const target = new URL(link.href, current)
  const base = current.pathname.match(/^(.*\/ui)(?:\/|$)/)?.[1]
  if (!base || target.origin !== current.origin || !target.pathname.startsWith(`${base}/`) || target.hash) return
  const currentPage = current.searchParams.get('page') ?? (current.pathname.slice(base.length + 1) || 'dash')
  const targetPage = target.searchParams.get('page') ?? target.pathname.slice(base.length + 1)
  if (!fastPages.has(currentPage) || !fastPages.has(targetPage)) return
  event.preventDefault()
  if (target.href === current.href) return
  window.history.pushState(null, '', target.href)
  window.dispatchEvent(new PopStateEvent('popstate'))
}
