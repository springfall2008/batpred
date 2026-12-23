import assert from 'node:assert/strict'
import fs from 'node:fs'
import vm from 'node:vm'
import { createRequire } from 'node:module'
import { test } from 'node:test'
import ts from 'typescript'

const require = createRequire(import.meta.url)
const transpile = path => ts.transpileModule(fs.readFileSync(new URL(path, import.meta.url), 'utf8'), {
  compilerOptions: { jsx: ts.JsxEmit.ReactJSX, module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2023 }
}).outputText
const pageSource = transpile('../src/pages/PluginPage.tsx')
const utilsSource = transpile('../src/utils/pluginPages.ts')

/**
 * Render PluginPage with hand-rolled hooks: state persists between renders, refs hold
 * a fake container, and effects run only when the test flushes them.
 */
function mountPluginPage({ search, responses }) {
  const state = []
  const refs = []
  let slot = 0
  let refSlot = 0
  let effects = []
  let layoutEffects = []
  const requests = []

  const react = {
    useState(initial) {
      const index = slot++
      if (!(index in state)) state[index] = typeof initial === 'function' ? initial() : initial
      return [state[index], value => { state[index] = typeof value === 'function' ? value(state[index]) : value }]
    },
    useRef(initial) {
      const index = refSlot++
      if (!(index in refs)) refs[index] = { current: initial }
      return refs[index]
    },
    useCallback: fn => fn,
    useEffect: fn => { effects.push(fn) },
    useLayoutEffect: fn => { layoutEffects.push(fn) },
  }

  const utils = { exports: {} }
  vm.runInNewContext(utilsSource, { module: utils, exports: utils.exports, URL })
  const window = { location: { search, href: 'https://example.test/api/hassio_ingress/token/ui/plugin' + search } }
  const module = { exports: {} }
  vm.runInNewContext(pageSource, {
    module, exports: module.exports, URLSearchParams, AbortController,
    window,
    fetch: async (url, options) => {
      requests.push({ url, options })
      const next = responses.shift()
      return { ok: next.status === 200, status: next.status, text: async () => next.body }
    },
    require(name) {
      if (name === 'react') return react
      if (name === '../utils/pluginPages') return utils.exports
      if (name.endsWith('.css')) return {}
      return require(name)
    },
  })

  const created = []
  const container = {
    innerHTML: '',
    scripts: [],
    querySelectorAll(selector) { return selector === 'script' ? this.scripts : [] },
    ownerDocument: { createElement: tag => { const node = { tag, attributes: {}, async: true, textContent: '', setAttribute(name, value) { this.attributes[name] = value } }; created.push(node); return node } },
  }

  function render() {
    slot = 0
    refSlot = 0
    effects = []
    layoutEffects = []
    const tree = module.exports.default({ pages: [{ id: 'costs', title: 'Hypothetical costs', icon: null }] })
    refs[0].current = container
    return tree
  }

  return {
    requests, container, created, render, window,
    runEffects: () => effects.splice(0).forEach(fn => fn()),
    runLayoutEffects: () => layoutEffects.splice(0).forEach(fn => fn()),
  }
}

const settle = () => new Promise(resolve => setImmediate(resolve))
const elements = node => !node || typeof node !== 'object' ? [] : [node, ...[node.props?.children].flat(Infinity).flatMap(elements)]
const text = node => typeof node === 'string' || typeof node === 'number' ? String(node) : !node || typeof node !== 'object' ? '' : [node.props?.children].flat(Infinity).map(text).join('')

test('a plugin page shows loading, then writes the fragment into its container and runs its scripts', async () => {
  const page = mountPluginPage({ search: '?id=costs&month=3', responses: [{ status: 200, body: '<p>Costs</p><script>run()</script>' }] })

  const loading = elements(page.render()).find(node => node.props?.role === 'status')
  assert.equal(text(loading), 'Loading Hypothetical costs…')

  page.runEffects()
  await settle()
  assert.equal(page.requests[0].url, '../api/plugin_page?id=costs&month=3')
  assert.equal(page.requests[0].options.cache, 'no-store')

  const tree = elements(page.render())
  assert.equal(tree.find(node => node.props?.role === 'status'), undefined)
  assert.equal(page.window.predbat, undefined)
  let urlWhenScriptRan
  page.container.scripts = [{ attributes: [], textContent: 'run()', replaceWith(node) { this.replacedWith = node; urlWhenScriptRan = page.window.predbat?.api('costs') } }]
  page.runLayoutEffects()
  assert.equal(page.container.innerHTML, '<p>Costs</p><script>run()</script>')
  assert.equal(page.container.scripts[0].replacedWith, page.created[0], 'the fragment script is swapped for one the browser runs')
  assert.equal(page.created[0].textContent, 'run()')
  assert.equal(urlWhenScriptRan, '/api/hassio_ingress/token/api/costs', 'window.predbat is ready before the fragment scripts run')
})

test('a failed plugin page shows the server message with Retry, and Retry fetches again', async () => {
  const page = mountPluginPage({ search: '?id=missing', responses: [{ status: 404, body: 'Plugin page not found' }, { status: 200, body: '<p>Back</p>' }] })
  page.render()
  page.runEffects()
  await settle()

  const tree = elements(page.render())
  const alert = tree.find(node => node.props?.role === 'alert')
  assert.match(text(alert), /^Unable to load Plugin page: Plugin page not found/)
  page.container.innerHTML = '<p>stale</p>'
  page.runLayoutEffects()
  assert.equal(page.container.innerHTML, '', 'an error never leaves a previous fragment on screen')

  tree.find(node => node.type === 'button' && text(node) === 'Retry').props.onClick()
  await settle()
  assert.equal(page.requests.length, 2)
  page.render()
  page.runLayoutEffects()
  assert.equal(page.container.innerHTML, '<p>Back</p>')
})
