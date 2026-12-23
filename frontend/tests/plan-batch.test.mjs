import assert from 'node:assert/strict'
import fs from 'node:fs'
import vm from 'node:vm'
import { createRequire } from 'node:module'
import { test } from 'node:test'
import ts from 'typescript'

const require = createRequire(import.meta.url)

function load(path, globals = {}) {
  const source = fs.readFileSync(new URL(`../src/${path}`, import.meta.url), 'utf8')
  const code = ts.transpileModule(source, { compilerOptions: { jsx: ts.JsxEmit.ReactJSX, module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2023 } }).outputText
  const module = { exports: {} }
  vm.runInNewContext(code, { module, exports: module.exports, ...globals })
  return module.exports
}

/** PlanTable with working state but no DOM: `find` renders it afresh and searches the element tree. */
function planTable({ rows, overrides = {}, readOnly = false, reply }) {
  const state = []
  const posts = []
  const keyListeners = new Set()
  let cleanups = []
  let effects = []
  let index = 0
  const page = { openTip: false, focused: null }
  const react = {
    ...require('react'),
    useState(initial) {
      const slot = index++
      if (!(slot in state)) state[slot] = typeof initial === 'function' ? initial() : initial
      return [state[slot], (value) => { state[slot] = typeof value === 'function' ? value(state[slot]) : value }]
    },
    useEffect: (effect) => effects.push(effect),
    useLayoutEffect() {},
    // The table's ref is the only one the tests need: focusing a row's action records which row
    useRef: (current) => ({ current: current ?? { querySelectorAll: () => rows.map((row, slot) => ({ querySelector: () => ({ focus() { page.focused = slot } }) })) } }),
    useId: () => 'id'
  }
  const { default: PlanTable } = load('components/PlanTable.tsx', {
    FormData,
    window: {},
    document: {
      activeElement: { closest: () => ({}) },
      querySelector: () => page.openTip ? {} : null,
      addEventListener: (type, listener) => type === 'keydown' && keyListeners.add(listener),
      removeEventListener: (type, listener) => keyListeners.delete(listener)
    },
    fetch: async (url, { body }) => {
      posts.push([url, body.get('action'), body.get('time')])
      return { ok: reply.success, status: 400, json: async () => reply }
    },
    require(name) {
      if (name === 'react') return react
      if (name.endsWith('.css')) return {}
      if (name.startsWith('../utils/')) return load(`${name.slice(3)}.ts`)
      if (name.startsWith('./')) return { __esModule: true, default: () => null, getActionIcon: () => null, getRateSource: () => null }
      return require(name)
    }
  })
  const plan = { rows, timezone: 'Europe/London', reason_templates: {}, currency_symbols: ['£', 'p'], num_cars: 0 }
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
      const tree = PlanTable({ plan, overrides: allOverrides, debugEnabled: false, readOnly, onOverrideSubmitted() {} })
      cleanups = effects.map((effect) => effect())
      return search(tree, predicate)
    },
    byClass: (name) => table.find((node) => node.props?.className?.split?.(' ').includes(name)),
    bar: () => table.byClass('plan-batch-bar')[0],
    status: () => text(table.byClass('plan-batch-status')[0]),
    error: () => text(table.find((node) => node.props?.role === 'alert')),
    pick: (row, shiftKey = false) => table.byClass('plan-row')[row].props.onClickCapture({ stopPropagation() {}, shiftKey }),
    openMenu: (row) => table.byClass('plan-action')[row].props.onClick({ detail: 1 }),
    menuItem: (label) => table.find((node) => node.props?.role === 'menuitem' && text(node) === label)[0],
    start(row, label = 'Batch select') {
      table.openMenu(row)
      table.menuItem(label).props.onClick()
    },
    async apply(label) {
      table.find((node) => node.type === 'button' && text(node) === label).at(-1).props.onClick()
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
  table.openMenu(2)
  assert.equal(table.menuItem('Batch select').props.disabled, false)
})

test('a refused batch keeps its slots and error, and a press on the bar does not reach the handler that clears it', async () => {
  const table = planTable({ rows, reply: { success: false, message: 'Not today' } })
  table.start(1, 'Select period')
  table.pick(3)
  await table.apply('Charge')
  assert.match(table.status(), /^3 slots selected/)
  assert.match(table.error(), /Not today/)
  let stopped = false
  table.bar().props.onPointerDown({ stopPropagation() { stopped = true } })
  assert.ok(stopped)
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
