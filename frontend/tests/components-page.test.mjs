import assert from 'node:assert/strict'
import fs from 'node:fs'
import vm from 'node:vm'
import { createRequire } from 'node:module'
import { test } from 'node:test'
import ts from 'typescript'

const require = createRequire(import.meta.url)
const source = fs.readFileSync(new URL('../src/pages/ComponentsPage.tsx', import.meta.url), 'utf8')

// Stand-ins for the two dialogs, so the tree shows which one is open and for which component
function ComponentEditor() { return null }
function ComponentDiscovery() { return null }

function componentsPage() {
  const slots = [], effects = [], requests = []
  let cursor = 0, tree
  const hooks = {
    useState(initial) {
      const index = cursor++
      if (!(index in slots)) slots[index] = typeof initial === 'function' ? initial() : initial
      return [slots[index], next => { slots[index] = typeof next === 'function' ? next(slots[index]) : next }]
    },
    useCallback(callback) { return callback },
    useEffect(effect) { if (!tree) effects.push(effect) }
  }
  const module = { exports: {} }
  vm.runInNewContext(ts.transpileModule(source, {
    compilerOptions: { jsx: ts.JsxEmit.ReactJSX, module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2023 }
  }).outputText, {
    module, exports: module.exports, Error, URLSearchParams,
    document: { hidden: false, addEventListener() {}, removeEventListener() {} },
    window: { sessionStorage: { getItem: () => null, setItem() {} }, setInterval: () => 0, clearInterval() {}, setTimeout: () => 0 },
    fetch(url) { return new Promise(resolve => requests.push({ url, resolve })) },
    require(specifier) {
      if (specifier === 'react') return hooks
      if (specifier.endsWith('.css')) return {}
      if (specifier.endsWith('/polling')) return { pollWhileVisible() {} }
      if (specifier.endsWith('/uiNavigation')) return { withSessionStorage: (_access, fallback) => fallback }
      if (specifier.endsWith('/ComponentEditor')) return { __esModule: true, default: ComponentEditor }
      if (specifier.endsWith('/ComponentDiscovery')) return { __esModule: true, default: ComponentDiscovery }
      return require(specifier)
    }
  })
  const nodes = node => !node || typeof node !== 'object' ? [] : [node, ...[node.props?.children].flat(Infinity).flatMap(nodes)]
  const render = () => {
    cursor = 0
    tree = module.exports.default()
    effects.splice(0).forEach(effect => effect())
    return nodes(tree)
  }
  render()
  return {
    requests,
    nodes: render,
    click(label) { render().find(node => node.props?.['aria-label'] === label).props.onClick(); return render() },
    async respond(index, data, status = 200) {
      requests[index].resolve({ ok: status === 200, status, json: async () => data })
      await new Promise(resolve => setImmediate(resolve))
      render()
    }
  }
}

const component = (id, name, extra = {}) => ({
  id, name, status: 'active', can_restart: true, last_updated: 'Just now', error: null, error_count: 0, entity_count: 11, event_filter: null, settings: [], discovery: null, ...extra
})

test('the edit button opens the component editor rather than linking to the apps.yaml editor', async () => {
  const page = componentsPage()
  await page.respond(0, { components: [component('wallbox', 'Wallbox Charger')] })
  assert.ok(!page.nodes().some(node => node.props?.href === './apps_editor'))
  const nodes = page.click('Edit Wallbox Charger')
  const editor = nodes.find(node => node.type === ComponentEditor)
  assert.equal(editor?.props.componentId, 'wallbox')
  assert.equal(editor?.props.componentName, 'Wallbox Charger')
})

test('a component with discovery shows its summary and an info button that opens the pop-up', async () => {
  const page = componentsPage()
  await page.respond(0, { components: [component('wallbox', 'Wallbox Charger', { discovery: '1 charger, 1 car' }), component('web', 'Web Interface')] })
  const nodes = page.nodes()
  assert.ok(nodes.some(node => node.props?.['aria-label'] === 'Discovery info for Wallbox Charger'))
  assert.ok(!nodes.some(node => node.props?.['aria-label'] === 'Discovery info for Web Interface'))
  const summary = nodes.find(node => node.type === 'button' && node.props.children === '1 charger, 1 car')
  assert.ok(summary, 'expected the Discovery summary to be shown as a button')

  summary.props.onClick()
  const opened = page.nodes().find(node => node.type === ComponentDiscovery)
  assert.equal(opened?.props.componentId, 'wallbox')

  opened.props.onClose()
  assert.ok(!page.nodes().some(node => node.type === ComponentDiscovery))
  const info = page.click('Discovery info for Wallbox Charger').find(node => node.type === ComponentDiscovery)
  assert.equal(info?.props.componentId, 'wallbox')
})

test('saving in the editor closes it, shows the message and reloads the components', async () => {
  const page = componentsPage()
  await page.respond(0, { components: [component('wallbox', 'Wallbox Charger')] })
  const editor = page.click('Edit Wallbox Charger').find(node => node.type === ComponentEditor)
  editor.props.onSaved('Configuration saved. Predbat will restart automatically.')
  const nodes = page.nodes()
  assert.ok(!nodes.some(node => node.type === ComponentEditor))
  assert.ok(nodes.some(node => node.props?.role === 'status' && [node.props.children].flat().join('').includes('Configuration saved')))
})
