/*
 * Plugin pages in the modern interface.
 *
 * A plugin registers a page with WebInterface.register_page(). The classic
 * interface serves it at /plugin/<path>; the modern interface serves its own
 * entry point at /ui/plugin?id=<page_id> and fetches the plugin's bare HTML
 * fragment from /api/plugin_page. The flat /ui/plugin URL keeps the bundle's
 * relative asset and API URLs one level under /ui/, as on every other page.
 */

/**
 * URL of the fragment for the plugin page being shown. The whole query string
 * is passed on, so the plugin handler sees its own parameters as it would on
 * the classic page.
 */
export function pluginFragmentUrl(search: string): string {
  return '../api/plugin_page' + search
}

export type PredbatHelper = {
  base: string
  api: (route: string) => string
}

/**
 * The window.predbat helper a fragment's scripts use to reach their endpoints, for the
 * page at `href`. Like every modern page, /ui/plugin is one level below Predbat's web
 * root, so the base keeps any ingress or proxy prefix. The classic page defines the same
 * helper in WebInterface.html_plugin_page().
 */
export function predbatHelper(href: string): PredbatHelper {
  const base = new URL('../', href).pathname
  return { base, api: (route) => base + 'api/' + String(route).replace(/^\/+/, '') }
}

type ScriptLike = {
  attributes: ArrayLike<{ name: string; value: string }>
  textContent: string | null
  replaceWith(node: unknown): void
}

type ScriptElementLike = {
  setAttribute(name: string, value: string): void
  textContent: string | null
  async: boolean
}

type FragmentContainer = {
  querySelectorAll(selector: 'script'): ArrayLike<ScriptLike>
  ownerDocument: { createElement(tag: 'script'): ScriptElementLike } | null
}

/**
 * Make the scripts in an inserted fragment run.
 *
 * Browsers never execute <script> elements added through innerHTML, but the
 * plugin page contract allows a fragment to carry its own scripts. Each one is
 * swapped for a freshly created copy, which the browser does execute. External
 * scripts are marked non-async so they run in document order, as they would on
 * the classic page. Returns the number of scripts activated.
 */
export function activatePluginScripts(container: FragmentContainer): number {
  const document = container.ownerDocument
  if (!document) return 0

  const scripts = Array.from(container.querySelectorAll('script'))
  for (const original of scripts) {
    const replacement = document.createElement('script')
    for (const attribute of Array.from(original.attributes)) {
      replacement.setAttribute(attribute.name, attribute.value)
    }
    replacement.async = false
    replacement.textContent = original.textContent
    original.replaceWith(replacement)
  }
  return scripts.length
}
