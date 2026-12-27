import assert from 'node:assert/strict'
import fs from 'node:fs'
import { createRequire } from 'node:module'
import { test } from 'node:test'

import { runTs } from './load-ts.mjs'

const require = createRequire(import.meta.url)
const source = fs.readFileSync(new URL('../src/pages/ComponentsPage.tsx', import.meta.url), 'utf8')

// Stand-ins for the dialogs, so the tree shows which one is open and for which component
function ComponentEditor() { return null }
function ComponentDiscovery() { return null }
function ComponentEntities() { return null }
function Popup() { return null }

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
  const loaded = runTs(source, {
    Error, URLSearchParams,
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
      if (specifier.endsWith('/ComponentEntities')) return { __esModule: true, default: ComponentEntities }
      if (specifier.endsWith('/Popup')) return { __esModule: true, default: Popup }
      return require(specifier)
    }
  })
  const nodes = node => !node || typeof node !== 'object' ? [] : [node, ...[node.props?.children].flat(Infinity).flatMap(nodes)]
  const render = () => {
    cursor = 0
    tree = loaded.default()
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
  id, name, status: 'active', can_restart: true, last_updated: 'Just now', error: null, error_count: 0, entity_count: 11, event_filter: null, settings: [{ name: 'some_setting', required: false, value: 'Not set' }], discovery: null, ...extra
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

test('the entity count opens the list of entities, unless there is nothing to list', async () => {
  const page = componentsPage()
  await page.respond(0, { components: [component('wallbox', 'Wallbox Charger', { event_filter: 'predbat_wallbox' }), component('web', 'Web Interface'), component('ohme', 'Ohme Charger', { event_filter: 'predbat_ohme', entity_count: 0 })] })
  const labels = page.nodes().map(node => node.props?.['aria-label']).filter(label => label?.includes('entities'))
  assert.deepEqual(labels, ['11: show the entities of Wallbox Charger'])

  const opened = page.click(labels[0]).find(node => node.type === ComponentEntities)
  assert.equal(opened?.props.eventFilter, 'predbat_wallbox')
  assert.equal(opened?.props.componentName, 'Wallbox Charger')

  opened.props.onClose()
  assert.ok(!page.nodes().some(node => node.type === ComponentEntities))
})

test('the edit button of a component with no settings is greyed out and says why', async () => {
  const page = componentsPage()
  await page.respond(0, { components: [component('storage', 'Storage', { settings: [] }), component('wallbox', 'Wallbox Charger')] })
  const button = label => page.nodes().find(node => node.props?.['aria-label'] === label)
  assert.equal(button('Edit Storage').props['aria-disabled'], 'true')
  assert.equal(button('Edit Storage').props.onClick, undefined)
  const popups = page.nodes().filter(node => node.type === Popup)
  assert.equal(popups.length, 1)
  assert.equal(popups[0].props.id, button('Edit Storage').props['aria-describedby'])
  assert.match(popups[0].props.children, /nothing to edit/)
  assert.equal(button('Edit Wallbox Charger').props['aria-disabled'], undefined)
})
