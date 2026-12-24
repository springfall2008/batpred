import assert from 'node:assert/strict'
import { createRequire } from 'node:module'
import { readFileSync } from 'node:fs'
import test from 'node:test'
import vm from 'node:vm'
import React from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import ts from 'typescript'

const require = createRequire(import.meta.url)
const source = readFileSync(new URL('../src/pages/OverviewPage.tsx', import.meta.url), 'utf8')
const tree = ts.createSourceFile('OverviewPage.tsx', source, ts.ScriptTarget.Latest, true, ts.ScriptKind.TSX)
let timestamp
function visit(node) {
  if (ts.isJsxElement(node) && node.openingElement.tagName.getText(tree) === 'time') timestamp = node
  ts.forEachChild(node, visit)
}
visit(tree)
assert.ok(timestamp)
const compile = source => ts.transpileModule(source, {
  compilerOptions: { jsx: ts.JsxEmit.ReactJSX, module: ts.ModuleKind.CommonJS }
}).outputText
const metrics = { exports: {} }
vm.runInNewContext(compile(readFileSync(new URL('../src/utils/metrics.ts', import.meta.url), 'utf8')), {
  module: metrics, exports: metrics.exports
})
const module = { exports: {} }
vm.runInNewContext(compile(`export function Timestamp({ updatedAt, now }) { return updatedAt === null ? null : (${timestamp.getText(tree)}); }`), {
  module, exports: module.exports, require, isValidElement: React.isValidElement,
  FontAwesomeIcon: () => null, formatMetricAge: metrics.exports.formatMetricAge
})

function render(updatedAt, now) {
  return renderToStaticMarkup(React.createElement(module.exports.Timestamp, {
    updatedAt, now: new Date(now)
  }))
}

test('Overview routes the charging car from the configured side of the clamp', () => {
  let carPath
  function findCarPath(node) {
    if (ts.isJsxSelfClosingElement(node) && node.tagName.getText(tree) === 'path' && node.attributes.properties.some(property =>
      ts.isJsxAttribute(property) && property.name.getText(tree) === 'className' && property.initializer?.getText(tree).includes('overview-flow-car')
    )) carPath = node
    ts.forEachChild(node, findCarPath)
  }
  findCarPath(tree)
  assert.ok(carPath, 'Overview must render the charging car path')
  const component = { exports: {} }
  vm.runInNewContext(compile(`export function CarPath({ powerFlow, flowPaths }) { return (${carPath.getText(tree)}); }`), {
    module: component, exports: component.exports, require
  })
  const paths = { toCar: 'M 1 2 L 3 4', gridToCar: 'M 5 6 L 7 8' }
  const renderPath = inside_clamp => renderToStaticMarkup(React.createElement(component.exports.CarPath, { powerFlow: { car: { inside_clamp } }, flowPaths: paths }))
  assert.match(renderPath(true), /d="M 1 2 L 3 4"/)
  assert.match(renderPath(false), /d="M 5 6 L 7 8"/)
})

test('Overview page shows the age of their last successful refresh', () => {
  const updatedAt = Date.parse('2026-10-22T10:00:00Z')
  assert.match(render(updatedAt, updatedAt + 20_000), /Updated 20s ago/)
  const stale = render(updatedAt, updatedAt + 120_000)
  assert.match(stale, /Updated 2m ago/)
  assert.match(stale, /datetime="2026-10-22T10:00:00.000Z"/i)
  assert.match(stale, /title="Last completed power-data refresh"/)
  assert.doesNotMatch(render(null, updatedAt), /<time/)
})

test('the shared refresh timestamp appears once, outside the cards', () => {
  assert.equal((source.match(/className="overview-updated"/g) ?? []).length, 1)
  const footer = source.slice(source.indexOf('<footer className="overview-footer">'), source.indexOf('</footer>'))
  assert.ok(footer.includes('<UpdatedAge '))
  assert.ok(footer.indexOf('<UpdatedAge ') < footer.indexOf('className="overview-display-controls"'))
})

test('Overview clock refreshes every second and clears its timers', () => {
  const hook = tree.statements.find(node => ts.isFunctionDeclaration(node) && node.name?.text === 'useCurrentTime')
  assert.ok(hook)
  let startInterval
  let tick
  let intervalDelay
  let timeoutDelay
  let cleanup
  let updates = 0
  const cleared = []
  const hookModule = { exports: {} }
  vm.runInNewContext(compile(`export ${hook.getText(tree)}`), {
    module: hookModule, exports: hookModule.exports,
    useState: initial => [initial(), () => { updates++ }],
    useEffect: effect => { cleanup = effect() },
    window: {
      setTimeout: (callback, delay) => { startInterval = callback; timeoutDelay = delay; return 1 },
      setInterval: (callback, delay) => { tick = callback; intervalDelay = delay; return 2 },
      clearTimeout: id => cleared.push(id),
      clearInterval: id => cleared.push(id)
    }
  })
  hookModule.exports.useCurrentTime()
  assert.ok(timeoutDelay > 0 && timeoutDelay <= 1000)
  startInterval()
  assert.equal(intervalDelay, 1000)
  tick()
  tick()
  assert.equal(updates, 3)
  cleanup()
  assert.deepEqual(cleared, [1, 2])
  hookModule.exports.useCurrentTime(60_000)
  assert.ok(timeoutDelay > 0 && timeoutDelay <= 60_000)
  startInterval()
  assert.equal(intervalDelay, 60_000)
})

test('only the clock and refresh age tick every second', () => {
  assert.match(source, /function OverviewClock\([^)]*\) \{\n  const now = useCurrentTime\(60_000\)/)
  assert.match(source, /function UpdatedAge\([^)]*\) \{\n  const now = useCurrentTime\(\)/)
  assert.match(source, /export default function OverviewPage[\s\S]*const now = useCurrentTime\(60_000\)/)
})

test('successful polling uses the backend snapshot time rather than the request time', async () => {
  const appSource = readFileSync(new URL('../src/App.tsx', import.meta.url), 'utf8')
  const appTree = ts.createSourceFile('App.tsx', appSource, ts.ScriptTarget.Latest, true, ts.ScriptKind.TSX)
  let fetchFunction
  function find(node) {
    if (ts.isFunctionDeclaration(node) && node.name?.text === 'fetchPowerFlow') fetchFunction = node
    ts.forEachChild(node, find)
  }
  find(appTree)
  assert.ok(fetchFunction)
  let response = { updated_at: 1792663200 }
  let updatedAt
  const appModule = { exports: {} }
  vm.runInNewContext(compile(`export ${fetchFunction.getText(appTree)}`), {
    module: appModule, exports: appModule.exports,
    fetchJson: async () => response,
    setPowerFlowData: () => {},
    setPowerFlowUpdatedAt: value => { updatedAt = value }
  })
  await appModule.exports.fetchPowerFlow()
  assert.equal(updatedAt, 1792663200000)
  await appModule.exports.fetchPowerFlow()
  assert.equal(updatedAt, 1792663200000)
  response = { updated_at: null }
  await appModule.exports.fetchPowerFlow()
  assert.equal(updatedAt, null)
  response = {}
  await appModule.exports.fetchPowerFlow()
  assert.equal(updatedAt, null)
})

test('overview passes the plan time zone to both next action times', () => {
  assert.match(source, /formatActionTime\(actions.next.startsAt, plan.timezone\)/)
  assert.match(source, /formatActionTime\(actions.next.endsAt, plan.timezone\)/)
})

test('Overview uses a generic heat-pump card title', () => {
  assert.match(source, /connector="heatPump"[\s\S]*title="Heat pump"/)
  assert.doesNotMatch(source, /title="ASHP"/)
})

test('the overview polls its CSS alignment controls only in development', () => {
  // A wall display shows this page all day; production relies on the ResizeObserver alone.
  assert.match(source, /import\.meta\.env\.DEV \? window\.setInterval\(updatePaths, 250\)/)
  assert.doesNotMatch(source.replace(/import\.meta\.env\.DEV \? window\.setInterval\(updatePaths, 250\)/, ''), /setInterval\(updatePaths/)
})

test('multi-car EV card renders one row per car and waits for per-car rows', () => {
  let carRows
  function findCarRows(node) {
    if (ts.isConditionalExpression(node) && node.condition.getText(tree).includes('powerFlow.car.cars')) carRows = node
    ts.forEachChild(node, findCarRows)
  }
  findCarRows(tree)
  assert.ok(carRows, 'Overview must render the EV card body')
  const loadTs = (url, extra = {}) => {
    const loaded = { exports: {} }
    vm.runInNewContext(compile(readFileSync(new URL(url, import.meta.url), 'utf8')), { module: loaded, exports: loaded.exports, ...extra })
    return loaded.exports
  }
  const plan = loadTs('../src/utils/plan.ts')
  const overview = loadTs('../src/utils/overview.ts', { require: specifier => specifier === './plan' ? plan : require(specifier) })
  const card = { exports: {} }
  vm.runInNewContext(compile(`export function CarRows({ plan, powerFlow, carStatus }) { return (<>{${carRows.getText(tree)}}</>); }`), {
    module: card, exports: card.exports, require,
    Detail: ({ label, value }) => React.createElement('p', null, `${label}: ${value}`),
    formatCarName: overview.formatCarName, formatCarStatus: overview.formatCarStatus,
    formatEnergy: value => value === null ? 'n/a' : `${value} kWh`
  })
  const cars = [
    { name: null, status: 'connected', soc: 68, charging: false },
    { name: 'Van', status: 'unplugged', soc: null, charging: null },
    { name: null, status: 'connected', soc: 40.4, charging: true }
  ]
  const html = renderToStaticMarkup(React.createElement(card.exports.CarRows, { plan: { num_cars: 3 }, powerFlow: { car: { cars, energy_today: 4.2, soc: 68 } }, carStatus: 'Connected' }))
  const text = html.replace(/<[^>]+>/g, '|')
  assert.match(text, /Combined today: 4\.2 kWh/)
  // Labels count from Car 1; an unknown (null) charging reading is not Charging; a missing SOC has no SOC line
  assert.match(text, /Car 1\|+Status: Connected\|+Car SOC: 68%/)
  assert.match(text, /Van\|+Status: Unplugged\|+(?!Car SOC)/)
  assert.match(text, /Car 3\|+Status: Charging\|+Car SOC: 40%/)
  // Before the first fetch the API returns no rows: keep the single-car view
  const empty = renderToStaticMarkup(React.createElement(card.exports.CarRows, { plan: { num_cars: 3 }, powerFlow: { car: { cars: [], energy_today: 4.2, soc: 68 } }, carStatus: 'Connected' }))
  assert.match(empty, /Energy today: 4\.2 kWh/)
  assert.doesNotMatch(empty, /Combined today/)
})
