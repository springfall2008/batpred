import assert from 'node:assert/strict'
import { test } from 'node:test'

import { fakeHooks, loadTs, nodes, settle, text } from './load-ts.mjs'

const tariff = {
  id: 'agile', name: 'Agile', date: '2026-12-24 19:05:42', true_cost: 1, cost: 1, cost10: 1, average7: null, average_days: 0,
  export_kwh: 0, import_kwh: 0, soc: 0, final_iboost: null, final_carbon_g: null, best: true, existing: false, history: {}, rolling7: {}, plan: null
}
const payload = {
  active: false, configured: true, ready: true, generated_at: '2026-12-24T19:10:00+0000', currency_symbol: '£', currency_code: 'GBP',
  show_iboost: false, show_carbon: false, actual: {}, actual_no_car: {}, problems: [], tariffs: [tariff]
}

/** Render the Compare page once the API has answered with the given data. */
async function renderPage(data) {
  const hooks = fakeHooks()
  const { default: ComparePage } = loadTs(new URL('../src/pages/ComparePage.tsx', import.meta.url), {
    mocks: {
      react: hooks.react,
      'chart.js': { Chart: class { static register() {} } },
      '@fortawesome/react-fontawesome': { FontAwesomeIcon: () => null },
      '/PlanTable': { default: () => null },
      '/chartZoom': { formatChartTimestamp: String },
      '/useThemeRevision': { useThemeRevision: () => 0 },
      '/polling': { pollWhileVisible: () => () => {} }
    },
    window: { setTimeout: callback => callback(), clearTimeout() {} },
    fetch: async () => ({ ok: true, json: async () => data }),
    URLSearchParams, Error, Intl
  })
  const render = () => { hooks.begin(); const tree = ComparePage(); hooks.flush(); return tree }
  render()
  await settle()
  return render()
}

const links = tree => nodes(tree).filter(node => node.type === 'a').map(node => node.props.href)

test('each skipped tariff is explained beside the ones that were compared', async () => {
  const tree = await renderPage({ ...payload, problems: ["compare_list entry 2 requires a non-empty 'id'", 'compare_list entry 3 must be a dictionary with an id and a name'] })
  const shown = text(tree)
  assert.match(shown, /entry 2 requires a non-empty 'id'/)
  assert.match(shown, /entry 3 must be a dictionary/)
  assert.match(shown, /apps\.yaml/)
  assert.match(shown, /Agile/)
})

test('nothing is said about skipped tariffs when every entry is valid', async () => {
  assert.doesNotMatch(text(await renderPage(payload)), /skipped/i)
})

test('a list with only invalid entries is explained rather than called unconfigured', async () => {
  const shown = text(await renderPage({ ...payload, configured: false, ready: false, tariffs: [], problems: ["compare_list entry 1 requires a non-empty 'id'"] }))
  assert.match(shown, /entry 1 requires/)
  assert.doesNotMatch(shown, /No tariffs are configured/)
})

test('an empty list links to the documentation', async () => {
  const tree = await renderPage({ ...payload, configured: false, ready: false, tariffs: [] })
  assert.match(text(tree), /No tariffs are configured/)
  assert.ok(links(tree).includes('https://springfall2008.github.io/batpred/compare/'))
})

test('the table shows when each tariff was last compared', async () => {
  const shown = text(await renderPage({ ...payload, tariffs: [tariff, { ...tariff, id: 'flux', name: 'Flux', date: '' }] }))
  assert.match(shown, /Last compared/)
  assert.match(shown, /2026-12-24 19:05/)
  assert.doesNotMatch(shown, /19:05:42/)
})
