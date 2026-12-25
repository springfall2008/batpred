import assert from 'node:assert/strict'
import { test } from 'node:test'

import { fakeHooks, loadTs, nodes, settle, text } from './load-ts.mjs'

function Modal({ title, children }) { return { type: 'dialog', props: { title, children } } }

const ENTITIES = [
  { entity_id: 'sensor.predbat_wallbox_power', friendly_name: 'Charger power', state: '7200', unit_of_measurement: 'W' },
  { entity_id: 'switch.predbat_wallbox_lock', friendly_name: 'Cable lock', state: 'on', unit_of_measurement: '?' }
]

function dialog(filter = 'predbat_wallbox') {
  const requests = []
  const hooks = fakeHooks()
  const component = loadTs(new URL('../src/components/ComponentEntities.tsx', import.meta.url), {
    mocks: { react: hooks.react, '/Modal': { __esModule: true, default: Modal } },
    Error, encodeURIComponent,
    fetch: (url, options) => new Promise((resolve, reject) => requests.push({ url, options, resolve, reject }))
  }).default
  const render = () => {
    hooks.begin()
    const tree = component({ componentName: 'Wallbox Charger', eventFilter: filter, onClose() {} })
    hooks.flush()
    return tree
  }
  render()
  return {
    requests, render, unmount: hooks.unmount,
    async respond(data, status = 200) {
      requests[0].resolve({ ok: status === 200, status, json: async () => data })
      await settle()
      return render()
    },
    search(value) { nodes(render()).find(node => node.type === 'input').props.onChange({ target: { value } }); return render() }
  }
}

const links = tree => nodes(tree).filter(node => node.type === 'a')

test('the dialog asks for the entities matching the component filter and lists each with its state', async () => {
  const page = dialog('predbat_a&b')
  assert.equal(page.requests[0].url, '../component_entities?filter=predbat_a%26b')
  assert.match(text(page.render()), /Loading/)

  const tree = await page.respond({ entities: ENTITIES })
  assert.deepEqual(links(tree).map(link => [link.props.href, text(link)]), ENTITIES.map(({ entity_id }) => [`../entity?entity_id=${entity_id}`, entity_id]))
  const shown = text(tree)
  assert.match(shown, /Charger power/)
  assert.match(shown, /7200 W/)
  assert.match(shown, /Cable lock/)
  assert.doesNotMatch(shown, /\?|Loading/)
  assert.equal(page.requests.length, 1)
})

test('searching matches the ID, name or state, whatever the case', async () => {
  const page = dialog()
  await page.respond({ entities: ENTITIES })
  for (const [search, expected] of [['CABLE', 'switch.predbat_wallbox_lock'], ['_power', 'sensor.predbat_wallbox_power'], [' 7200 ', 'sensor.predbat_wallbox_power']]) {
    assert.deepEqual(links(page.search(search)).map(text), [expected], search)
  }
  const none = page.search('nothing like this')
  assert.equal(links(none).length, 0)
  assert.match(text(none), /No entities match your search/)
})

test('a component with no entities says so', async () => {
  const page = dialog()
  const tree = await page.respond({ entities: [] })
  assert.match(text(tree), /This component has no entities/)
  assert.ok(!nodes(tree).some(node => node.type === 'input'))
})

test('a failed request shows its reason rather than an empty list', async () => {
  const page = dialog()
  const tree = await page.respond({ error: 'state unavailable' }, 500)
  const alert = nodes(tree).find(node => node.props?.role === 'alert')
  assert.match(text(alert), /state unavailable/)
  assert.doesNotMatch(text(tree), /no entities|Loading/)
})

test('a reply after the dialog has closed is ignored', async () => {
  const page = dialog()
  page.unmount()
  const tree = await page.respond({ entities: ENTITIES })
  assert.equal(links(tree).length, 0)
})
