import assert from 'node:assert/strict'
import fs from 'node:fs'
import { createRequire } from 'node:module'
import { test } from 'node:test'

import { runTs } from './load-ts.mjs'

const require = createRequire(import.meta.url)

const load = (path, globals) => runTs(fs.readFileSync(new URL(`../src/${path}`, import.meta.url), 'utf8'), globals)

/** PlanTable with working state but no DOM: `find` renders it afresh and searches the element tree. */
function planTable({ rows, overrides = {}, readOnly = false, reply, now }) {
  const state = []
  const posts = []
  const keyListeners = new Set()
  const pressListeners = new Set()
  let cleanups = []
  let effects = []
  let index = 0
  const page = { rows, readOnly, openTip: false, menu: null, focused: null, submitted: 0, clock: 1000 }
  const listeners = { keydown: keyListeners, pointerdown: pressListeners }
  const react = {
    ...require('react'),
    useState(initial) {
      const slot = index++
      if (!(slot in state)) state[slot] = typeof initial === 'function' ? initial() : initial
      return [state[slot], (value) => { state[slot] = typeof value === 'function' ? value(state[slot]) : value }]
    },
    useEffect: (effect) => effects.push(effect),
    useLayoutEffect() {},
    // The table's ref is the only empty one the tests need: focusing a row's action records which row
    useRef: (current) => react.useState({ current: current ?? { querySelectorAll: () => page.rows.map((row, slot) => ({ querySelector: () => ({ focus() { page.focused = slot } }) })) } })[0],
    useId: () => 'id'
  }
  const { default: PlanTable } = load('components/PlanTable.tsx', {
    FormData,
    performance: { now: () => page.clock },
    ...(now && { Date: class extends Date { constructor(...args) { super(...(args.length ? args : [now])) } } }),
    window: {},
    document: {
      hasFocus: () => true,
      querySelector: (selector) => selector === '.plan-action-menu' ? page.menu : selector.includes(':focus-visible') || page.openTip ? {} : null,
      addEventListener: (type, listener) => listeners[type]?.add(listener),
      removeEventListener: (type, listener) => listeners[type]?.delete(listener)
    },
    fetch: async (url, { body }) => {
      posts.push([url, body.get('action'), body.get('time')])
      const answer = typeof reply === 'function' ? await reply(posts.length) : reply
      return { ok: answer.success, status: 400, json: async () => answer }
    },
    require(name) {
      if (name === 'react') return react
      if (name.endsWith('.css')) return {}
      if (name.startsWith('../utils/')) return load(`${name.slice(3)}.ts`)
      if (name === '../hooks/useMediaQuery') return { useMediaQuery: () => false }
      if (name === '../hooks/usePlanOptionsChange') return { usePlanOptionsChange() {} }
      if (name.startsWith('./')) return { __esModule: true, default: () => null, getActionIcon: () => null, getRateSource: () => null }
      return require(name)
    }
  })
  const plan = { timezone: 'Europe/London', reason_templates: {}, currency_symbols: ['£', 'p'], num_cars: 0 }
  const allOverrides = { manual_charge_times: [], manual_export_times: [], manual_freeze_charge_times: [], manual_freeze_export_times: [], manual_demand_times: [], ...overrides }

  function search(node, predicate, found = []) {
    if (Array.isArray(node)) node.forEach((child) => search(child, predicate, found))
    else if (node && typeof node === 'object') {
      if (predicate(node)) found.push(node)
      search(node.props?.children, predicate, found)
    }
    return found
  }
  const text = (node) => Array.isArray(node) ? node.map(text).join('') : node && typeof node === 'object' ? text(node.props?.children) : typeof node === 'string' || typeof node === 'number' ? String(node) : ''
  const table = {
    posts,
    page,
    find(predicate) {
      index = 0
      cleanups.forEach((cleanup) => cleanup?.())
      effects = []
      const tree = PlanTable({ plan: { ...plan, rows: page.rows }, overrides: allOverrides, debugEnabled: false, readOnly: page.readOnly, onOverrideSubmitted() { page.submitted += 1 } })
      cleanups = effects.map((effect) => effect())
      return search(tree, predicate)
    },
    byClass: (name) => table.find((node) => node.props?.className?.split?.(' ').includes(name)),
    bar: () => table.byClass('plan-batch-bar')[0],
    status: () => text(table.byClass('plan-batch-status')[0]),
    error: () => text(table.find((node) => node.props?.role === 'alert')),
    pick: (row, shiftKey = false) => table.byClass('plan-row')[row].props.onClickCapture({ stopPropagation() {}, shiftKey }),
    openMenu: (row) => table.byClass('plan-action')[row].props.onClick({ detail: 1 }),
    menuItem: (label) => search(table.byClass('plan-action-menu')[0], (node) => node.type === 'button' && text(node) === label)[0],
    start(row, label = 'Batch select') {
      table.openMenu(row)
      table.menuItem(label).props.onClick()
    },
    button: (label) => search(table.bar(), (node) => node.type === 'button' && text(node) === label)[0],
    press() {
      table.find(() => false)
      pressListeners.forEach((listener) => listener({}))
    },
    async apply(label) {
      table.button(label).props.onClick()
      await new Promise((resolve) => setImmediate(resolve))
    },
    escape() {
      table.find(() => false)
      keyListeners.forEach((listener) => listener({ key: 'Escape' }))
    }
  }
  return table
}

const rows = Array.from({ length: 100 }, (_, index) => ({
  time: new Date(Date.UTC(2099, 0, 1, 0, index * 30)).toISOString(),
  slot_minute: index * 30,
  import_rate: 10,
  export_rate: 5,
  state: 'Demand',
  reasons: [],
  pv_forecast: 0,
  load_forecast: 0,
  soc_percent: 50,
  soc_change: 0,
  cost_change: 0,
  total_cost: 0
}))

test('a batch action sends every selected slot in one request, then ends the batch', async () => {
  const table = planTable({ rows, reply: { success: true } })
  assert.equal(table.bar(), undefined)
  table.start(1)
  table.pick(4)
  table.pick(6, true)
  table.pick(5)
  assert.match(table.status(), /^3 slots selected/)
  await table.apply('Export')
  assert.deepEqual(table.posts, [['../plan_override', 'Manual Export', 'Thu 00:30,Thu 02:00,Thu 03:00']])
  assert.equal(table.bar(), undefined)
  assert.equal(table.page.focused, 6)
  assert.equal(table.page.submitted, 1)
})

test('a batch cannot start while a save is running, as that save would end it', async () => {
  const table = planTable({ rows, reply: { success: true } })
  table.openMenu(1)
  table.menuItem('Charge').props.onClick()
  table.openMenu(2)
  assert.equal(table.menuItem('Charge').props.disabled, false)
  assert.equal(table.menuItem('Batch select').props.disabled, true)
  assert.equal(table.menuItem('Select period').props.disabled, true)
  await new Promise((resolve) => setImmediate(resolve))
  assert.equal(table.menuItem('Batch select').props.disabled, false)
})

test('a refused batch keeps its slots and error, even when refused behind a history view', async () => {
  const table = planTable({ rows, reply: { success: false, message: 'Not today' } })
  table.start(1, 'Select period')
  table.pick(3)
  await table.apply('Charge')
  assert.match(table.status(), /^3 slots selected/)
  assert.match(table.error(), /Not today/)
  table.press()
  assert.match(table.error(), /Not today/)
  table.page.readOnly = true
  assert.equal(table.bar(), undefined)
  table.press()
  table.page.readOnly = false
  assert.match(table.error(), /Not today/)
})

test('Automatic sends only the selected slots that have an override', async () => {
  const table = planTable({ rows, overrides: { manual_charge_times: [60, 300] }, reply: { success: true } })
  table.start(1)
  table.pick(3, true)
  await table.apply('Automatic')
  assert.deepEqual(table.posts, [['../plan_override', 'Clear', 'Thu 01:00']])
})

test('slots 48 hours or more ahead cannot be batch selected', () => {
  const table = planTable({ rows, reply: { success: true } })
  table.openMenu(96)
  assert.ok(table.menuItem('Charge'))
  assert.equal(table.menuItem('Batch select'), undefined)
  table.start(94)
  table.pick(96)
  assert.match(table.status(), /^1 slot selected/)
  table.pick(95)
  assert.match(table.status(), /^2 slots selected/)
})

test('batch select is usable by keyboard and stays off the history views', () => {
  const table = planTable({ rows, reply: { success: true } })
  table.start(1)
  const order = table.find((node) => /^plan-(batch-bar|table-scroll)$/.test(node.props?.className)).map((node) => node.props.className)
  assert.deepEqual(order, ['plan-batch-bar', 'plan-table-scroll'])
  assert.ok(table.find((node) => node.props?.onToggle).every((cell) => cell.props.batching === true))
  assert.equal(table.byClass('plan-action')[1].props['aria-pressed'], true)
  table.pick(3)
  table.page.openTip = true
  table.escape()
  assert.match(table.status(), /^2 slots selected/)
  table.page.openTip = false
  table.page.focused = null
  table.escape()
  assert.equal(table.bar(), undefined)
  assert.equal(table.page.focused, 3)
  assert.ok(planTable({ rows, readOnly: true }).byClass('plan-row').every((row) => row.props.onClickCapture === undefined))
})

/** Rows as output.py builds them: the current slot's time is when the plan was made. */
const planMadeAt = (minutes) => rows.slice(Math.floor(minutes / 30)).map((row, index) => index ? row : { ...row, time: new Date(Date.UTC(2099, 0, 1, 0, minutes)).toISOString() })

test('the current slot stays in a batch when a new plan moves its time', async () => {
  const table = planTable({ rows: planMadeAt(610), now: '2099-01-01T10:12:00Z', reply: { success: true } })
  table.start(0, 'Select period')
  table.page.rows = planMadeAt(615)
  assert.match(table.status(), /^1 slot selected/)
  table.pick(3)
  assert.match(table.status(), /^4 slots selected/)
  await table.apply('Charge')
  assert.deepEqual(table.posts, [['../plan_override', 'Manual Charge', 'Thu 10:15,Thu 10:30,Thu 11:00,Thu 11:30']])
})

test('the second tap of a double tap on the menu item does not reach the bar', () => {
  const table = planTable({ rows, reply: { success: true } })
  const reaches = () => {
    let reached = true
    table.byClass('plan-batch-actions')[0].props.onClickCapture({ timeStamp: table.page.clock, stopPropagation() { reached = false } })
    return reached
  }
  table.start(2)
  table.page.clock += 200
  assert.equal(reaches(), false)
  table.page.clock += 200
  assert.equal(reaches(), true)
})

test('past slots drop out, and the 48 hours count from the start of the current slot', () => {
  const table = planTable({ rows, now: '2099-01-01T00:10:00Z', reply: { success: true } })
  table.start(0)
  table.pick(2)
  assert.match(table.status(), /^2 slots selected/)
  const later = planTable({ rows, now: '2099-01-01T01:10:00Z', reply: { success: true } })
  assert.equal(later.byClass('plan-row')[1].props.className.includes('is-past'), true)
  later.start(2)
  later.pick(97)
  assert.match(later.status(), /^2 slots selected/)
  later.pick(98)
  assert.match(later.status(), /^2 slots selected/)
  assert.equal(later.byClass('plan-row')[1].props.onClickCapture, undefined)
  // Made at 01:10: 48 hours on from 01:00 is refused, though it is only 47h50m away
  const midSlot = planTable({ rows: planMadeAt(70), now: '2099-01-01T01:12:00Z', reply: { success: true } })
  midSlot.start(0)
  midSlot.pick(96)
  assert.match(midSlot.status(), /^1 slot selected/)
})

test('actions wait for the end of a period, for a slot, and for a running save', async () => {
  let finish
  const table = planTable({ rows, reply: () => new Promise((resolve) => { finish = resolve }) })
  table.start(1, 'Select period')
  assert.equal(table.button('Charge').props.disabled, true)
  table.pick(2)
  assert.equal(table.button('Charge').props.disabled, false)
  table.pick(1)
  table.pick(2)
  assert.equal(table.button('Charge').props.disabled, true)
  table.pick(3)
  await table.apply('Charge')
  assert.equal(table.button('Charge').props.disabled, true)
  assert.equal(table.button('Cancel').props.disabled, true)
  table.pick(5)
  table.escape()
  assert.match(table.status(), /^1 slot selected/)
  finish({ success: false, message: 'No' })
  await new Promise((resolve) => setImmediate(resolve))
  table.button('Cancel').props.onClick()
  assert.equal(table.bar(), undefined)
})

test('a slot save that lands late neither ends a newer batch nor hides that another save is running', async () => {
  const finish = []
  const table = planTable({ rows, reply: () => new Promise((resolve) => finish.push(resolve)) })
  const settle = () => new Promise((resolve) => setImmediate(resolve))
  table.openMenu(1)
  table.menuItem('Charge').props.onClick()
  table.openMenu(2)
  table.menuItem('Export').props.onClick()
  finish[0]({ success: true })
  await settle()
  table.openMenu(3)
  assert.equal(table.menuItem('Batch select').props.disabled, true)
  finish[1]({ success: true })
  await settle()

  table.openMenu(1)
  table.menuItem('Charge').props.onClick()
  table.openMenu(2)
  table.menuItem('Export').props.onClick()
  finish[3]({ success: true })
  await settle()
  table.start(4)
  finish[2]({ success: true })
  await settle()
  assert.match(table.status(), /^1 slot selected/)
})

test('closing a slot menu with Escape, a save or a failed save returns focus to its button', async () => {
  const close = {
    escape: (table) => table.escape(),
    save: async (table) => { table.menuItem('Charge').props.onClick(); await new Promise((resolve) => setImmediate(resolve)) }
  }
  for (const [how, success] of [['escape', true], ['save', true], ['save', false]]) {
    const table = planTable({ rows, reply: { success, message: 'No' } })
    const focused = []
    table.openMenu(1)
    table.page.menu = { parentElement: { querySelector: (selector) => ({ focus: () => focused.push(selector) }) } }
    await close[how](table)
    assert.deepEqual(focused, ['button'], `${how}, success ${success}`)
    assert.equal(table.byClass('plan-action-menu').length, success ? 0 : 1)
    if (!success) assert.equal(table.byClass('plan-action-menu')[0].props.role, 'group')
  }
})

test('a slot save that ends while another slot\'s menu is open leaves that menu and its focus alone', async () => {
  for (const success of [true, false]) {
    let finish
    const focused = []
    const menu = (slot) => ({ parentElement: { querySelector: () => ({ focus: () => focused.push(slot) }) } })
    const table = planTable({ rows, reply: () => new Promise((resolve) => { finish = resolve }) })
    table.openMenu(1)
    const first = table.page.menu = menu(1)
    table.menuItem('Charge').props.onClick()
    table.openMenu(2)
    // Closing a menu takes it off the page
    first.parentElement = null
    table.page.menu = menu(2)
    finish({ success, message: 'No' })
    await new Promise((resolve) => setImmediate(resolve))
    assert.deepEqual(focused, [], `success ${success}`)
    assert.equal(table.byClass('plan-action')[2].props['aria-expanded'], true)
    // The error names its own slot, and stays out of the menu that is open now
    const error = table.find((node) => node.props?.role === 'alert')
    assert.equal(error.length, success ? 0 : 1)
    if (!success) assert.match(error[0].props.className, /plan-save-error/)
  }
})

test('the batch bar names the slot of a save from before the batch, but not for the batch\'s own save', async () => {
  let finish
  const table = planTable({ rows, reply: () => new Promise((resolve) => { finish = resolve }) })
  const settle = () => new Promise((resolve) => setImmediate(resolve))
  const alert = () => table.find((node) => node.props?.role === 'alert')[0].props.children
  // A rate box is not blocked from starting a batch, so its save can fail once the bar is open
  const rate = table.find((node) => node.type?.name === 'RateCell')[1].props
  table.start(4)
  rate.onSaveFailed('Unable to update rate: No')
  assert.match(alert(), /^\d\d:\d\d: Unable to update rate: No$/)
  table.pick(5)
  await table.apply('Charge')
  finish({ success: false, message: 'No' })
  await settle()
  assert.equal(alert(), 'Unable to update these slots: No')
})
