import { useEffect, useState } from 'react'
import { flushSync } from 'react-dom'

import { FontAwesomeIcon } from '@fortawesome/react-fontawesome'

import {
  faBars,
  faCircleCheck,
  faCircleNotch,
  faCircleQuestion,
  faBatteryEmpty,
  faBatteryQuarter,
  faBatteryHalf,
  faBatteryThreeQuarters,
  faBatteryFull,
  faBookOpen,
  faCalendarDays,
  faChartLine,
  faChevronLeft,
  faChevronRight,
  faCode,
  faComments,
  faFileCode,
  faGear,
  faGaugeHigh,
  faHouse,
  faKey,
  faList,
  faMicrochip,
  faPuzzlePiece,
  faRotateRight,
  faRightLeft,
  faScroll,
  faSitemap,
  faServer,
  faSliders,
  faSolarPanel,
  faTriangleExclamation,
  faXmark,
  faCircleHalfStroke,
  faTableColumns,
  faTemperatureHalf,
} from '@fortawesome/free-solid-svg-icons'

import {
  faGithub
} from '@fortawesome/free-brands-svg-icons'

import type { IconDefinition } from '@fortawesome/fontawesome-svg-core'
import type { PluginPageSummary } from '../types/status'

import batLogoLight from '../assets/bat_logo_light.png'
import batLogoDark from '../assets/bat_logo_dark.png'

import './AppNavigation.css'
import RestartDialog from './RestartDialog'
import { pageFromLink } from '../utils/defaultPage'
import { navigatePlanPage } from '../utils/uiNavigation'

type AppNavigationProps = {
  currentPage: string
  collapsed: boolean
  onCollapsedChange: (collapsed: boolean) => void
  layout: 'side' | 'horizontal'
  resolvedTheme?: 'light' | 'dark'

  planStatus: 'unavailable' | 'calculating' | 'ready' | 'stale'
  batterySoc: number | null
  batteryStale?: boolean
  socBoundaries: { low: number; medium: number }
  chatEnabled: boolean
  pluginPages?: PluginPageSummary[]
  /** How many problems Predbat found in apps.yaml. */
  configErrors?: number

  version: string
}

type NavigationItem = {
  label: string
  href: string
  icon: IconDefinition
  external?: boolean
  // Opens the restart confirmation instead of navigating; href then only keys the item.
  action?: 'restart'
}

type NavigationGroup = {
  label: string
  items: NavigationItem[]
}

/*
 * Predbat's existing server-rendered pages.
 *
 * Relative URLs are deliberate. Predbat can run behind
 * Home Assistant ingress, so "/plan" is not necessarily
 * the correct browser URL while "./plan" is.
 */
const navigationGroups: NavigationGroup[] = [
  {
    label: 'Predbat',
    items: [
      {
        label: 'Dashboard',
        href: './dash',
        icon: faHouse
      },
      {
        label: 'Plan',
        href: './plan',
        icon: faCalendarDays
      },
      {
        label: 'Overview',
        href: './overview',
        icon: faGaugeHigh
      },
      {
        label: 'Charts',
        href: './charts',
        icon: faChartLine
      },
      {
        label: 'Solar Forecast',
        href: './solar',
        icon: faSolarPanel
      },
      {
        label: 'Entities',
        href: './dash?page=entity',
        icon: faList
      },
      {
        label: 'Compare',
        href: './compare',
        icon: faRightLeft
      },
      {
        label: 'What If',
        href: './annual',
        icon: faBatteryHalf
      },
      {
        label: 'Chat',
        href: './chat',
        icon: faComments
      }
    ]
  },

  {
    label: 'Configuration',
    items: [
      {
        label: 'Config',
        href: './config',
        icon: faSliders
      },
      { label: 'Theme & UI', href: './theme', icon: faCircleHalfStroke },
      {
        label: 'Apps',
        href: './apps',
        icon: faGear
      },
      {
        label: 'Editor',
        href: './apps_editor',
        icon: faCode
      },
      {
        label: 'Components',
        href: './components',
        icon: faMicrochip
      },
      {
        label: 'Predheat',
        href: './predheat',
        icon: faTemperatureHalf
      }
    ]
  },

  {
    label: 'System',
    items: [
      {
        label: 'Log',
        href: './log',
        icon: faScroll
      },
      {
        label: 'Browse',
        href: './browse',
        icon: faFileCode
      },
      {
        label: 'Discovery',
        href: './discovery',
        icon: faSitemap
      },
      {
        label: 'Cards',
        href: './dash?page=cards',
        icon: faTableColumns
      },
      {
        label: 'Internals',
        href: './internals',
        icon: faServer
      },
      { label: 'Kraken API Key', href: './kraken_key', icon: faKey },
      {
        label: 'Docs',
        href: './docs',
        icon: faBookOpen
      },
      { label: 'Restart Predbat', href: '#restart', icon: faRotateRight, action: 'restart' }
    ]
  },

  {
    label: 'Support',
    items: [
      { label: 'Classic interface', href: '../?ui=classic', icon: faRightLeft },
      {
        label: 'GitHub',
        href: 'https://github.com/springfall2008/batpred',
        icon: faGithub,
        external: true,
      }
    ]
  }
]

// Chat is left out: the menu hides it when chat is not configured, and its page would then 404.
export const defaultPageOptions = navigationGroups.flatMap(group => group.items.flatMap(item => {
  const page = pageFromLink(item.href)
  return page && page !== 'chat' ? [{ value: page, label: item.label }] : []
}))

const horizontalShortcuts = navigationGroups[0].items.slice(0, 3)

/*
 * Pages registered by plugins, as a group placed before Support.
 *
 * A plugin page is served at ./plugin?id=<page_id> rather than under its
 * classic /plugin/<path>, so it stays one level under /ui/ like every other
 * page. Plugin icons are Material Design Icons names, which this interface
 * does not load, so every plugin page shares one icon.
 */
function withPluginPages(groups: NavigationGroup[], pluginPages: PluginPageSummary[]): NavigationGroup[] {
  if (pluginPages.length === 0) {
    return groups
  }

  const plugins: NavigationGroup = {
    label: 'Plugins',
    items: pluginPages.map((page) => ({
      label: page.title,
      href: './plugin?id=' + encodeURIComponent(page.id),
      icon: faPuzzlePiece
    }))
  }

  return [...groups.slice(0, -1), plugins, ...groups.slice(-1)]
}

function getBatteryIcon(soc: number) {
  if (soc >= 88) {
    return faBatteryFull
  }

  if (soc >= 63) {
    return faBatteryThreeQuarters
  }

  if (soc >= 38) {
    return faBatteryHalf
  }

  if (soc >= 13) {
    return faBatteryQuarter
  }

  return faBatteryEmpty
}

export default function AppNavigation({
  currentPage,
  collapsed,
  onCollapsedChange,
  layout,
  resolvedTheme = 'light',
  planStatus,
  batterySoc,
  batteryStale = false,
  socBoundaries,
  chatEnabled,
  pluginPages = [],
  configErrors = 0,
  version
}: AppNavigationProps) {
  /*
   * Mobile menu always starts closed.
   *
   * Unlike desktop collapse, we deliberately don't persist
   * this because opening the site on mobile should never
   * immediately cover the dashboard.
   */
  const [mobileOpen, setMobileOpen] = useState(false)

  const [batFlying, setBatFlying] = useState(false)
  const [restartOpen, setRestartOpen] = useState(false)

  function flyBat() {
    /*
     * Ignore additional clicks while the bat is already flying.
     */
    if (batFlying) {
      return
    }

    setBatFlying(true)

    /*
     * This duration should match the CSS animation duration.
     */
    window.setTimeout(() => {
      setBatFlying(false)
    }, 4500)
  }

  // Flushed, so the page is usable again before the same click moves focus into it or opens a dialog
  const closeDrawer = () => flushSync(() => setMobileOpen(false))

  /*
   * While the mobile navigation drawer is open, the page underneath
   * can't scroll or take focus. Closing the drawer hands focus back
   * to the menu button.
   */
  useEffect(() => {
    if (!mobileOpen) {
      return
    }

    // The root, not the body: below 700px index.css sets overflow on the root, and the browser then ignores the body's
    const root = document.documentElement
    const originalOverflow = root.style.overflow

    root.style.overflow = 'hidden'

    const behind = document.querySelectorAll<HTMLElement>('.skip-link, .mobile-app-header, .app-content')
    behind.forEach((element) => { element.inert = true })
    document.querySelector<HTMLElement>('.navigation-mobile-close')?.focus()

    const close = () => setMobileOpen(false)
    // First in line and stopped here, or the same Escape would also end a batch selection or close a box on the page behind
    const closeOnEscape = (event: KeyboardEvent) => {
      if (event.key !== 'Escape') return
      event.stopPropagation()
      close()
    }
    // The drawer only exists below this width (AppNavigation.css), so a wider window would leave the page stuck
    const wide = window.matchMedia('(min-width: 1080px)')
    window.addEventListener('keydown', closeOnEscape, true)
    wide.addEventListener('change', close)

    return () => {
      window.removeEventListener('keydown', closeOnEscape, true)
      wide.removeEventListener('change', close)
      root.style.overflow = originalOverflow
      behind.forEach((element) => { element.inert = false })
      document.querySelector<HTMLElement>('.mobile-menu-button')?.focus()
    }
  }, [mobileOpen])

  /*
   * The top bar's dropdowns are plain <details>, which only close from their own label. Close them on
   * Escape, and on a press anywhere else, including inside a frame or Home Assistant (window blur).
   */
  useEffect(() => {
    const openMenu = () => document.querySelector<HTMLDetailsElement>('.app-navigation.is-horizontal:not(.is-mobile-open) .navigation-group[open]')
    const closeOnEscape = (event: KeyboardEvent) => {
      const menu = openMenu()
      if (event.key !== 'Escape' || !menu) return
      // Stopped here, or the same Escape would also end a batch selection on the page behind
      event.stopPropagation()
      if (menu.contains(document.activeElement)) menu.querySelector('summary')?.focus()
      menu.open = false
    }
    const closeOutside = (event: Event) => {
      const menu = openMenu()
      if (menu && !(event.target instanceof Node && menu.contains(event.target))) menu.open = false
    }
    window.addEventListener('keydown', closeOnEscape, true)
    window.addEventListener('pointerdown', closeOutside, true)
    window.addEventListener('blur', closeOutside)
    return () => {
      window.removeEventListener('keydown', closeOnEscape, true)
      window.removeEventListener('pointerdown', closeOutside, true)
      window.removeEventListener('blur', closeOutside)
    }
  }, [])

  const currentPluginHref = currentPage === 'plugin' ? './plugin?id=' + encodeURIComponent(new URLSearchParams(window.location.search).get('id') ?? '') : null
  const groups = withPluginPages(navigationGroups, pluginPages)
  const planStatusLabel = planStatus === 'calculating' ? 'Predbat is calculating' : planStatus === 'ready' ? 'Plan generated' : planStatus === 'stale' ? 'Showing a cached plan' : 'Plan status unavailable'

  const configWarningLabel = `apps.yaml has ${configErrors} ${configErrors === 1 ? 'error' : 'errors'}`
  // On every page, so a mistake in apps.yaml isn't only noticed on the Dashboard.
  const configWarning = configErrors > 0 && (
    <a className="navigation-config-warning" href="./apps" title={configWarningLabel} aria-label={configWarningLabel}>
      <FontAwesomeIcon icon={faTriangleExclamation} />
    </a>
  )

  return (
    <>
      {/*
       * Mobile top bar.
       */}
      <header className="mobile-app-header">
        <button
          type="button"
          className="mobile-menu-button"
          aria-label="Open navigation"
          aria-expanded={mobileOpen}
          onClick={() => setMobileOpen(true)}
        >
          <FontAwesomeIcon icon={faBars} />
        </button>

        <img
          src={resolvedTheme === 'dark' ? batLogoDark : batLogoLight}
          alt="Predbat"
          width="512"
          height="177"
          className="mobile-app-logo"
        />

        {configWarning}
      </header>

      {/*
       * Semi-transparent background behind the drawer.
       */}
      {mobileOpen && (
        <button
          type="button"
          className="navigation-backdrop"
          aria-label="Close navigation"
          onClick={closeDrawer}
        />
      )}

      <aside
        className={[
          'app-navigation',
          collapsed ? 'is-collapsed' : '',
          layout === 'horizontal' ? 'is-horizontal' : '',
          mobileOpen ? 'is-mobile-open' : ''
        ]
          .filter(Boolean)
          .join(' ')}
      >
        <div className="navigation-header">
          <div className="navigation-brand">
            <div className="navigation-brand-main">
              <button
                type="button"
                className="navigation-logo-button"
                aria-label="Predbat"
                title="Predbat"
                onClick={flyBat}
              >
                <img
                  src={resolvedTheme === 'dark' ? batLogoDark : batLogoLight}
                  alt=""
                  width="512"
                  height="177"
                  className="navigation-logo-image"
                />
              </button>

              <span className="navigation-brand-name">Predbat</span>
            </div>

            <div className="navigation-live-status">
              <span
                className={`navigation-plan-status is-${planStatus}`}
                title={planStatusLabel}
                role="img"
                aria-label={planStatusLabel}
              >
                <FontAwesomeIcon
                  icon={planStatus === 'calculating' ? faCircleNotch : planStatus === 'ready' ? faCircleCheck : faCircleQuestion}
                  spin={planStatus === 'calculating'}
                />
              </span>

              {batterySoc !== null && (
                <span
                  className={`navigation-battery-status ${batterySoc <= socBoundaries.low ? 'is-low' : batterySoc <= socBoundaries.medium ? 'is-medium' : 'is-high'}`}
                  title={`${batteryStale ? 'Last known' : 'Live'} battery state of charge: ${Math.round(batterySoc)}%`}
                >
                  <FontAwesomeIcon icon={getBatteryIcon(batterySoc)} />

                  <span className="navigation-battery-soc">{Math.round(batterySoc)}%</span>
                  {batteryStale && <small>Cached</small>}
                </span>
              )}
              {batterySoc === null && <span className="navigation-battery-status" title="Live battery reading unavailable">Battery —</span>}
              {configWarning}
            </div>
          </div>

          {/*
           * Desktop collapse button.
           */}
          <button
            type="button"
            className="navigation-collapse-button"
            aria-label={collapsed ? 'Expand navigation' : 'Collapse navigation'}
            onClick={() => onCollapsedChange(!collapsed)}
          >
            <FontAwesomeIcon icon={collapsed ? faChevronRight : faChevronLeft} />
          </button>

          {/*
           * Mobile close button.
           */}
          <button
            type="button"
            className="navigation-mobile-close"
            aria-label="Close navigation"
            onClick={closeDrawer}
          >
            <FontAwesomeIcon icon={faXmark} />
          </button>
        </div>

        <nav className="navigation-menu" onClick={event => navigatePlanPage(event, currentPage)}>
          <div className="navigation-horizontal-shortcuts">
            {horizontalShortcuts.map((item) => {
              const active = item.href === `./${currentPage}` || item.href.endsWith(`?page=${currentPage}`)

              return (
                <a
                  key={item.href}
                  href={item.href}
                  aria-current={active ? 'page' : undefined}
                  className={['navigation-item', active ? 'is-active' : '']
                    .filter(Boolean)
                    .join(' ')}
                >
                  <span className="navigation-item-icon">
                    <FontAwesomeIcon icon={item.icon} />
                  </span>

                  <span className="navigation-item-label">{item.label}</span>
                </a>
              )
            })}
          </div>

          {groups.map((group) => (
            <details
              className="navigation-group"
              key={group.label}
              name={layout === 'horizontal' && !mobileOpen ? 'predbat-navigation' : undefined}
              open={layout === 'side' || mobileOpen || undefined}
            >
              <summary className="navigation-group-label">{group.label}</summary>

              <div className="navigation-group-items">
                {group.items.filter((item) => item.label !== 'Chat' || chatEnabled).map((item) => {
                  const active = item.href === `./${currentPage}` || item.href.endsWith(`?page=${currentPage}`) || item.href === currentPluginHref

                  if (item.action === 'restart') {
                    return (
                      <button
                        key={item.href}
                        type="button"
                        className="navigation-item navigation-item-button"
                        title={collapsed && layout === 'side' ? item.label : undefined}
                        onClick={(event) => {
                          // A link closes the top-bar dropdown by leaving the page; this button has to close it itself.
                          if (layout === 'horizontal' && !mobileOpen) {
                            const menu = event.currentTarget.closest('details')
                            // The dialog hands focus back to what had it, and this button is about to be hidden
                            menu?.querySelector('summary')?.focus()
                            menu?.removeAttribute('open')
                          }
                          closeDrawer()
                          setRestartOpen(true)
                        }}
                      >
                        <span className="navigation-item-icon">
                          <FontAwesomeIcon icon={item.icon} />
                        </span>

                        <span className="navigation-item-label">{item.label}</span>
                      </button>
                    )
                  }

                  return (
                    <a
                      key={item.href}
                      href={item.href}
                      target={item.external ? '_blank' : undefined}
                      rel={item.external ? 'noreferrer' : undefined}
                      aria-current={active ? 'page' : undefined}
                      className={[
                        'navigation-item',
                        horizontalShortcuts.includes(item) ? 'navigation-horizontal-shortcut-source' : '',
                        active ? 'is-active' : ''
                      ]
                        .filter(Boolean)
                        .join(' ')}
                      title={collapsed && layout === 'side' ? item.label : undefined}
                      onClick={closeDrawer}
                    >
                      <span className="navigation-item-icon">
                        <FontAwesomeIcon icon={item.icon} />
                      </span>

                      <span className="navigation-item-label">{item.label}</span>
                    </a>
                  )
                })}
              </div>
            </details>
          ))}
        </nav>

        {layout === 'side' && (
          <footer className="navigation-footer">
            <span className="navigation-version" title={`Predbat ${version}`}>
              {version}
            </span>
          </footer>
        )}
      </aside>

      {restartOpen && <RestartDialog onClose={() => setRestartOpen(false)} />}

      {batFlying && (
        <div className="predbat-flying-bat" aria-hidden="true">
          <img src={resolvedTheme === 'dark' ? batLogoDark : batLogoLight} alt="" width="512" height="177" />
        </div>
      )}
    </>
  )
}
