import assert from 'node:assert/strict'
import { test } from 'node:test'

import { fakeHooks, loadTs, nodes, settle, text } from './load-ts.mjs'

const url = new URL('../src/pages/AppliancesPage.tsx', import.meta.url)

const SLOTS = [
  { id: 'evening', label: 'This evening', hours: '17:00–23:00' },
  { id: 'overnight', label: 'Overnight', hours: '23:00–06:00' }
]
const makeData = (planned = {}, extra = {}, ends = {}) => ({
  revision: 4,
  appliances: ['Dishwasher', 'Washing machine', 'Kettle'].map((name, index) => ({ name, energy: index + 0.5, hours: 1, planned: planned[name] ?? {}, ends: ends[name] ?? {} })),
  slots: SLOTS,
  others: [],
  ...extra
})

/** Show the page, with every request held until the test answers it. */
async function mount(data = makeData()) {
  const hooks = fakeHooks()
  const requests = []
  let poll, planned = 0
  const { default: AppliancesPage } = loadTs(url, {
    mocks: { react: hooks.react, 'components/Modal': { default: 'dialog' } },
    Error,
    window: { setInterval: (callback) => { poll = callback; return 1 }, clearInterval() {} },
    document: { hidden: false, addEventListener() {}, removeEventListener() {} },
    fetch: (path, { method, body }) => new Promise((resolve, reject) => requests.push({
      path, method, body: body && JSON.parse(body), reject,
      async answer(json, status = 200) {
        resolve({ ok: status === 200, status, json: async () => json, text: async () => json })
        await settle()
      }
    }))
  })
  const page = {
    requests,
    poll: () => poll(),
    get planned() { return planned },
    /** Every element on the page, with an open dialog's own content included. */
    render() {
      hooks.begin()
      const page = nodes(AppliancesPage({ onPlanned: () => { planned += 1 } }))
      const dialog = page.find(({ type }) => typeof type === 'function' && type.name === 'ApplianceDialog')
      const content = dialog ? nodes(dialog.type(dialog.props)) : []
      hooks.flush()
      return [...page, ...content, ...content.flatMap(({ props }) => nodes(props?.footer))]
    },
    box(appliance, slot) {
      const label = page.render().find(({ props }) => props?.className === 'appliance-slot' && text(props.children[1]) === `${appliance}: ` && text(props.children[2]).startsWith(slot))
      return { ...nodes(label).find(({ type }) => type === 'input').props, text: text(label) }
    },
    button: (name) => page.render().find((node) => node.type === 'button' && [node.props['aria-label'], text(node).trim()].includes(name)),
    alerts: () => page.render().filter(({ props }) => props?.role === 'alert').map(text),
    shows: (words) => page.render().some((node) => text(node).includes(words))
  }
  page.render()
  await requests[0].answer(data)
  return page
}

test('ticking a box asks Predbat to plan the appliance, and shows it before the answer comes', async () => {
  const page = await mount()
  assert.deepEqual([page.requests[0].path, page.requests[0].method], ['../api/appliances', 'GET'])
  assert.equal(page.box('Dishwasher', 'This evening').checked, false)
  assert.ok(page.shows('Nothing added to the forecast.'))

  page.box('Dishwasher', 'This evening').onChange()
  assert.equal(page.box('Dishwasher', 'This evening').checked, true)
  assert.equal(page.box('Dishwasher', 'Overnight').checked, false)
  assert.equal(page.box('Kettle', 'This evening').checked, false)
  await settle()
  const [, sent] = page.requests
  assert.deepEqual([sent.path, sent.method, sent.body], ['../api/appliances/plan', 'POST', { appliance: 'Dishwasher', slot: 'evening', planned: true }])
  assert.equal(page.planned, 0)

  await sent.answer(makeData({ Dishwasher: { evening: 0.5 }, Kettle: { overnight: 2.5 } }))
  assert.equal(page.planned, 1, 'the app looks for the new plan')
  assert.match(page.box('Dishwasher', 'This evening').text, /0\.5 kWh$/)
  assert.ok(page.shows('Added to the forecast: 3 kWh'))

  page.box('Dishwasher', 'This evening').onChange()
  await settle()
  assert.equal(page.requests[2].body.planned, false)
})

test('changes are sent one at a time, and the last press of a box is the one that counts', async () => {
  const page = await mount()
  page.box('Kettle', 'Overnight').onChange()
  page.box('Kettle', 'Overnight').onChange()
  page.box('Dishwasher', 'Overnight').onChange()
  await settle()
  assert.equal(page.requests.length, 2)
  assert.equal(page.box('Kettle', 'Overnight').checked, false)
  await page.requests[1].answer(makeData({ Kettle: { overnight: 2.5 } }))
  assert.equal(page.box('Kettle', 'Overnight').checked, false, 'the first answer must not bring the tick back')
  assert.equal(page.requests[2].body.planned, false)
  await page.requests[2].answer(makeData())
  assert.equal(page.box('Dishwasher', 'Overnight').checked, true, 'still waiting for its own answer')
  await page.requests[3].answer(makeData({ Dishwasher: { overnight: 0.5 } }))
  assert.equal(page.box('Dishwasher', 'Overnight').checked, true)
  assert.equal(page.box('Kettle', 'Overnight').checked, false)
})

test('a refused tick goes back, with the reason, and the page catches up with Predbat', async () => {
  const page = await mount()
  page.box('Kettle', 'This evening').onChange()
  await settle()
  await page.requests[1].answer('That appliance or time is no longer on offer.', 409)
  assert.deepEqual(page.alerts(), ['That appliance or time is no longer on offer.'])
  assert.equal(page.box('Kettle', 'This evening').checked, false)
  assert.equal(page.planned, 0)
  assert.equal(page.requests[2].method, 'GET')
  await page.requests[2].answer(makeData({}, { slots: [SLOTS[1]] }))
  assert.equal(page.shows('This evening'), false)
  assert.equal(page.alerts().length, 1, 'the reason stays until a change works')
  page.box('Kettle', 'Overnight').onChange()
  await settle()
  await page.requests[3].answer(makeData({ Kettle: { overnight: 2.5 } }))
  assert.deepEqual(page.alerts(), [])
})

test('a refresh asked for before a change was finished is ignored', async () => {
  const page = await mount()
  page.poll()
  page.box('Kettle', 'This evening').onChange()
  page.poll()
  await settle()
  const [, early, late, change] = page.requests
  await change.answer(makeData({ Kettle: { evening: 2.5 } }))
  await early.answer(makeData())
  await late.answer(makeData())
  assert.equal(page.box('Kettle', 'This evening').checked, true)
  page.poll()
  await page.requests[4].answer(makeData())
  assert.equal(page.box('Kettle', 'This evening').checked, false)
})

test('a failed refresh is reported without losing what is on screen', async () => {
  const page = await mount()
  page.poll()
  page.requests[1].reject(new Error('Failed to fetch'))
  await settle()
  assert.deepEqual(page.alerts(), ['Unable to load the appliances. Failed to fetch'])
  assert.ok(page.box('Kettle', 'This evening'))
  page.poll()
  await page.requests[2].answer(makeData())
  assert.deepEqual(page.alerts(), [])
})

/** Open the dialog and return a function that fills it in and saves it. */
function openDialog(page, button) {
  page.button(button).props.onClick()
  return async (values) => {
    for (const [name, value] of Object.entries(values)) page.render().find(({ type, props }) => type === 'input' && props.name === name).props.onChange({ target: { value } })
    page.render().find(({ type }) => type === 'form').props.onSubmit({ preventDefault() {} })
    await settle()
  }
}

test('an appliance is edited in place, from the list as it was when the dialog opened', async () => {
  const page = await mount()
  const save = openDialog(page, 'Edit Washing machine')
  page.poll()
  await page.requests[1].answer(makeData({}, { revision: 9 }))
  for (const energy of ['', 'lots']) {
    await save({ energy })
    assert.deepEqual(page.alerts(), ['Enter a name, the energy and how long it runs.'])
  }
  assert.equal(page.requests.length, 2, 'nothing is sent until every box is filled in')

  await save({ name: ' Washer ', energy: '0.8', hours: '2' })
  const sent = page.requests[2]
  assert.deepEqual([sent.path, sent.method, sent.body.revision], ['../api/appliances', 'POST', 4])
  assert.deepEqual(sent.body.appliances, [{ name: 'Dishwasher', energy: 0.5, hours: 1 }, { name: 'Washer', energy: 0.8, hours: 2 }, { name: 'Kettle', energy: 2.5, hours: 1 }])
  await sent.answer('The appliances have been changed somewhere else.', 409)
  assert.deepEqual(page.alerts(), ['The appliances have been changed somewhere else.'])
  assert.ok(page.button('Save'), 'the dialog stays open with what was typed')
  assert.equal(page.requests[3].method, 'GET', 'so that opening it again starts from the latest list')
})

test('an appliance can be added and deleted', async () => {
  let page = await mount()
  const save = openDialog(page, 'Add appliance')
  assert.equal(page.button('Delete'), undefined)
  await save({ name: 'Kiln', energy: '12', hours: '6.5' })
  assert.deepEqual(page.requests[1].body.appliances.slice(2), [{ name: 'Kettle', energy: 2.5, hours: 1 }, { name: 'Kiln', energy: 12, hours: 6.5 }])
  await page.requests[1].answer(makeData())
  assert.equal(page.button('Save'), undefined, 'the dialog closes once it is saved')

  page = await mount()
  openDialog(page, 'Edit Dishwasher')
  page.button('Delete').props.onClick()
  await settle()
  assert.deepEqual(page.requests[1].body.appliances.map(({ name }) => name), ['Washing machine', 'Kettle'])
})

test('loads from elsewhere are listed, and only those not from apps.yaml can be removed', async () => {
  const page = await mount(makeData({}, { others: [
    { name: 'immersion', when: 'Every day, 04:00 to 05:00', energy: 3, removable: false },
    { name: 'a & b', when: 'Fri 02:00 to 04:00', energy: 0.6, removable: true }
  ] }))
  assert.ok(page.shows('Every day, 04:00 to 05:00 · 3 kWh'))
  assert.ok(page.shows('Set in apps.yaml'))
  assert.equal(page.button('Remove immersion'), undefined)
  page.button('Remove a & b').props.onClick()
  await settle()
  assert.deepEqual([page.requests[1].path, page.requests[1].method], ['../api/appliances/plan?name=a%20%26%20b', 'DELETE'])
  await page.requests[1].answer(makeData())
  assert.equal(page.shows('Also in the forecast'), false)
})

test('an appliance gets an icon from its name', async () => {
  const page = await mount()
  const icons = page.render().filter(({ props }) => props?.className === 'appliance-icon').map(({ props }) => props.children.props.icon.iconName)
  assert.deepEqual(icons, ['utensils', 'shirt', 'plug'])
})

test('a tick that goes on past its part of the day says when it ends', async () => {
  const page = await mount(makeData({ Kettle: { evening: 2.5, overnight: 2.5 } }, {}, { Kettle: { evening: '01:00' } }))
  assert.match(page.box('Kettle', 'This evening').text, /2\.5 kWh\s*ends 01:00$/)
  assert.match(page.box('Kettle', 'Overnight').text, /2\.5 kWh$/)
  assert.ok(page.shows('This evening (ends 01:00), Overnight'))
  page.box('Kettle', 'This evening').onChange()
  assert.equal(page.shows('ends 01:00'), false, 'it goes with the tick')
})

test('the narrow layout opens one appliance at a time and says when each is planned', async () => {
  const page = await mount(makeData({ Kettle: { evening: 2.5, overnight: 2.5 } }))
  const open = () => page.render().filter(({ type, props }) => type === 'li' && props.className === 'is-open').length
  assert.equal(open(), 0)
  assert.ok(page.shows('This evening, Overnight'))
  for (const [appliance, expected] of [['Kettle', true], ['Dishwasher', true], ['Dishwasher', false]]) {
    page.button(`Choose when to use ${appliance}`).props.onClick()
    assert.equal(page.button(`Choose when to use ${appliance}`).props['aria-expanded'], expected)
    assert.equal(open(), expected ? 1 : 0)
  }
})
