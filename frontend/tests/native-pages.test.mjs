import assert from 'node:assert/strict'
import { test } from 'node:test'

import { renderToStaticMarkup } from 'react-dom/server'

import { fakeHooks, loadTs, settle } from './load-ts.mjs'

const load = name => loadTs(new URL(`../src/utils/${name}.ts`, import.meta.url), { Intl, URL })
const apps = load('appsSettings')
const annual = load('annual')
const chat = load('chat')
// Modules under test run in their own realm, so compare plain copies
const same = (actual, expected, message) => assert.deepEqual(JSON.parse(JSON.stringify(actual)), expected, message)

test('Apps: edits are staged in the form Predbat saves, and undone by going back', () => {
  const number = { path: 'battery.low', key: 'low', type: 'number', value: 10 }
  let changes = apps.stageEdit({}, number, ' 12 ')
  same(changes, { 'battery.low': { path: 'battery.low', newValue: '12', type: 'numerical', isNested: true, originalValue: '10' } })
  same(apps.stageEdit(changes, number, '10'), {})

  const secret = { path: 'api_key', key: 'api_key', type: 'string', value: 'xxx', secret: true }
  changes = apps.stageEdit({}, secret, 'new', 'old')
  assert.equal(changes.api_key.originalValue, '', 'an old credential is never kept or sent')
  assert.ok(apps.valueProblem(secret, 'xxx'), 'the mask must not be saved as the credential')
  assert.ok(apps.valueProblem(number, '1e'))
  assert.ok(apps.valueProblem(number, ' '))
  assert.equal(apps.valueProblem(number, '-0.5'), '')
})

test('Apps: deleting an item drops the changes inside it, but not beside it', () => {
  const list = { path: 'compare_list', key: 'compare_list', type: 'list', children: [] }
  let changes = apps.stageAdd({}, list, '{}', 1)
  changes = apps.stageEdit(changes, { path: 'compare_list[1].id', key: 'id', type: 'string', value: 'a' }, 'b')
  changes = apps.stageEdit(changes, { path: 'compare_list[10].id', key: 'id', type: 'string', value: 'a' }, 'b')
  changes = apps.stageDelete(changes, { path: 'compare_list[1]', type: 'dict' })
  same(Object.keys(changes).toSorted(), ['compare_list[10].id', 'compare_list[1]#delete', 'compare_list[]#1'])
  same(apps.pendingAdds(changes, list).map(({ value }) => value), ['{}'])

  const dict = { path: 'chat', key: 'chat', type: 'dict', children: [{ path: 'chat.active', key: 'active', type: 'string' }] }
  assert.ok(apps.keyProblem(dict, {}, 'active'))
  assert.ok(apps.keyProblem(dict, {}, 'a.b'))
  assert.equal(apps.keyProblem(dict, {}, 'model'), '')
  assert.ok(apps.keyProblem(dict, apps.stageAdd({}, dict, '1', 2, 'model'), 'model'))

  // Only the heating curve takes points between whole numbers, and 14.5 is beside 14, not inside it
  const whole = { path: 'predheat.weather_compensation.14', key: '14', type: 'number', value: 30 }
  const half = { path: 'predheat.weather_compensation.14.5', key: '14.5', type: 'number', value: 29 }
  const curve = { path: 'predheat.weather_compensation', key: 'weather_compensation', type: 'dict', children: [whole, half] }
  assert.ok(apps.keyProblem(dict, {}, '14.5'))
  assert.ok(apps.keyProblem(curve, {}, '14.5'))
  assert.equal(apps.keyProblem(curve, {}, '-0.5'), '')
  assert.ok(apps.keyProblem({ ...curve, path: 'predheat.heat_pump_efficiency' }, {}, '20.5'))
  same(apps.pendingAdds(apps.stageAdd({}, curve, '38', 3, '-0.5'), curve).map(({ name }) => name), ['-0.5'])
  same(Object.keys(apps.stageDelete(apps.stageEdit({}, half, '28'), whole)), [half.path, `${whole.path}#delete`])
})

test('Apps: the filter finds nested values and descriptions, never a mask', () => {
  const data = { settings: [
    { path: 'soc_kw', key: 'soc_kw', type: 'list', children: [{ path: 'soc_kw[0]', type: 'string', value: 'sensor.battery' }] },
    { path: 'api_key', key: 'api_key', type: 'string', value: 'xxx', secret: true },
    { path: 'compare_list', key: 'compare_list', type: 'list', children: [] }
  ], unmatched: [{ path: 'odd', key: 'odd', type: 'string', value: '1' }] }
  const found = (search, descriptions = {}) => apps.appsSections(data, descriptions, search).flatMap(({ settings }) => settings.map(({ key }) => key))
  assert.equal(found('').length, 4)
  same(found('BATTERY'), ['soc_kw'])
  same(found('xxx'), [])
  same(found('charge level', { soc_kw: 'Battery charge level' }), ['soc_kw'])
  assert.equal(apps.appsSections(data, {}, '').at(-1).id, 'unmatched')
})

const setup = {
  octopus: { api_key: 'xxx', account_id: 'A-1' }, selected: { import: 'agile', export: 'none', baseline: 'flex' }, default_costs: { pv_gbp_per_kwp: 1000 },
  config: { solar: [{ kwp: 5 }, { panels: 10, panel_watts: 400 }], load: { octopus: {} }, battery: { hybrid: false } }
}

test('What If: the form posts the fields Predbat reads', () => {
  const form = annual.annualForm(setup)
  const fields = annual.annualFields(form, 'xxx')
  assert.equal(fields.load_octopus_api_key, 'xxx', 'a blank key stands for the saved one')
  assert.equal(fields.solar_kwp_0, '5')
  assert.equal(fields.solar_panels_0, '0')
  assert.equal(fields.solar_mode_1, 'panels')
  assert.equal(fields.cost_pv_gbp_per_kwp, '1000')
  assert.ok(!('battery_hybrid' in fields), 'an unticked box is not sent')
  assert.equal(annual.totalKwp(form.arrays), 9)
  assert.equal(annual.solarSummary(form.arrays, 100).total, 'Total: 9.00 kWp', 'the panel count covers only one array')
  form.arrays[0].kwp = '5000'
  assert.match(annual.solarSummary(form.arrays, 100).hints[0], /enter 5 instead/)
})

test('What If: a missing figure stays a gap, and hardware that is not there has no payback row', () => {
  const { labels, series } = annual.monthlyCosts([
    { month: 1, status: 'ok', scenarios: { no_pvbat: { cost_p: 1000 }, with_predbat: { cost_p: 0 } } },
    { month: 2, status: 'interpolated', scenarios: { no_pvbat: { cost_p: 900 } } },
    { month: 3, status: 'unavailable' }
  ])
  assert.equal(labels.length, 2)
  same(series.map(({ key, values }) => [key, values]), [['no_pvbat', [10, 9]], ['with_predbat', [0, null]]])
  same(annual.paybackRows({ costs: { total_kwp: 5, battery_kwh: 0 } }).map(({ key }) => key), ['pv_only'])
  assert.equal(annual.comparePayback({ payback_years: { pv_only: null } }, 'pv_only').text, 'Does not pay back')
  assert.equal(annual.comparePayback({ payback_reason: 'No costs' }, 'pv_only').title, 'No costs')
})

test('What If: a run that ended in another tab is still noticed', () => {
  assert.equal(annual.runEnding({ state: 'running' }, true), null)
  assert.equal(annual.runEnding({ state: 'failed' }, true), 'failed')
  assert.equal(annual.runEnding({ state: 'idle', runs: [{ id: 'b' }] }, true, 'a'), 'complete')
  assert.equal(annual.runEnding({ state: 'idle', runs: [{ id: 'a' }] }, true, 'a'), 'cancelled')
  assert.equal(annual.runEnding({ state: 'idle', runs: [{ id: 'a' }] }, false), null)
})

const play = events => events.reduce((entries, [type, data = {}]) => chat.applyChatEvent(entries, type, data), [])

test('Chat: a turn builds the transcript, and a retry throws away the half reply', () => {
  const entries = play([
    ['user', { text: 'Hi' }], ['delta', { text: 'Hal' }], ['retry'], ['delta', { text: 'Hel' }], ['delta', { text: 'lo' }], ['assistant', { text: 'Hello' }],
    ['confirm', { call_id: 'c1', tool_call_id: 't1', name: 'set_config' }], ['confirm_result', { call_id: 'c1', approved: true }],
    ['tool_start', { call_id: 't1', name: 'set_config' }], ['tool_end', { call_id: 't1', ok: true, preview: 'ok', elapsed: 1 }], ['delta', { text: 'Do' }], ['error', { message: 'Stopped' }]
  ])
  same(entries.map(({ kind, text, status, approval }) => [kind, text ?? status, approval ?? '']), [
    ['user', 'Hi', ''], ['assistant', 'Hello', ''], ['approval', 'approved', ''], ['tool', 'ok', 'approved'], ['assistant', 'Do', ''], ['error', 'Stopped', '']
  ])
  assert.ok(!entries.some(entry => entry.streaming))
  assert.equal(chat.isThinking(play([['user', { text: 'Hi' }]])), true)
  assert.equal(chat.isThinking(play([['user', { text: 'Hi' }], ['confirm', { call_id: 'c1' }]])), false)
})

test('Apps: a setting Predbat rejected can be changed, and one it does not recognise cannot', async () => {
  const hooks = fakeHooks()
  const wrong = name => ({ key: name, path: name, type: 'list', children: [{ path: `${name}[0]`, type: 'string', value: 'sensor.wrong', entity_id: 'sensor.wrong', missing: true }] })
  const data = {
    settings: [wrong('import_today'), { key: 'load_forecast', path: 'load_forecast', type: 'string', value: 'sensor.gone' }],
    unmatched: [wrong('import_tody')],
    errors: { import_today: 'Invalid entity_id', load_forecast: 'Invalid entity_id' },
    plain_text_secrets: []
  }
  const { default: AppsPage } = loadTs(new URL('../src/pages/AppsPage.tsx', import.meta.url), {
    Error, Promise, Object,
    window: { addEventListener() {}, removeEventListener() {}, scrollTo() {} },
    fetch: async url => ({ ok: true, json: async () => url.endsWith('/apps') ? data : {} }),
    mocks: { react: hooks.react }
  })
  const render = () => { hooks.begin(); const tree = AppsPage(); hooks.flush(); return tree }
  render()
  await settle()
  const buttons = [...renderToStaticMarkup(render()).matchAll(/aria-label="((?:Edit|Delete|Add item to) [^"]+)"/g)].map(([, label]) => label)
  assert.deepEqual(buttons.sort(), ['Add item to import_today', 'Delete import_today Item 1', 'Edit import_today Item 1', 'Edit load_forecast'])
})

test('Chat: a stored conversation shows tool results, and approvals a restart lost', () => {
  const entries = chat.chatEntries({
    messages: [
      { role: 'user', content: 'Q' },
      { role: 'assistant', content: '', tool_calls: [{ id: 't1', function: { name: 'get_plan', arguments: '{"a":1}' } }, { id: 't2', function: { name: 'get_log', arguments: 'broken' } }] },
      { role: 'tool', tool_call_id: 't1', content: '{"success": false}' }
    ],
    approvals: [{ call_id: 'c9', name: 'set_config', status: 'unanswered' }, { call_id: 'c1', tool_call_id: 't1', name: 'get_plan', status: 'approved' }],
    last_error: { message: 'Failed' }
  })
  same(entries.map(({ kind, status, approval }) => [kind, status ?? '', approval ?? '']), [['user', '', ''], ['tool', 'error', 'approved'], ['tool', 'running', ''], ['approval', 'unanswered', ''], ['error', '', '']])
  same(entries[1].args, { a: 1 })
})

test('Chat: an approval loaded while it waits leaves no stray tool call once answered', () => {
  const call = (id) => ({ id, function: { name: 'set_config', arguments: '{}' } })
  const stored = {
    messages: [{ role: 'user', content: 'Q' }, { role: 'assistant', content: '', tool_calls: [call('t1'), call('t2')] }],
    approvals: [{ call_id: 'c1', tool_call_id: 't1', name: 'set_config', status: 'pending' }]
  }
  const play = (events) => events.reduce((entries, [type, data]) => chat.applyChatEvent(entries, type, data), chat.chatEntries(stored)).map(({ kind, id, status, approval }) => [kind, id ?? '', status ?? '', approval ?? ''])
  const second = [['tool_start', { call_id: 't2', name: 'set_config' }], ['tool_end', { call_id: 't2', ok: true }]]

  // t2 is stored too, and must not be added again when its turn comes
  same(play([]), [['user', '', '', ''], ['approval', 'c1', 'pending', ''], ['tool', 't2', 'running', '']])
  same(play([['confirm_result', { call_id: 'c1', approved: true }], ['tool_start', { call_id: 't1', name: 'set_config' }], ['tool_end', { call_id: 't1', ok: true }], ...second]),
    [['user', '', '', ''], ['approval', 'c1', 'approved', ''], ['tool', 't2', 'ok', ''], ['tool', 't1', 'ok', 'approved']])
  same(play([['confirm_result', { call_id: 'c1', approved: false }], ...second]),
    [['user', '', '', ''], ['approval', 'c1', 'rejected', ''], ['tool', 't2', 'ok', '']])
})

test('Chat: calls listed by a reload go when they never run, and a badge stays on its own call', () => {
  const call = (id, name = 'set_config') => ({ id, function: { name, arguments: '{}' } })
  const messages = [{ role: 'user', content: 'Q' }, { role: 'assistant', content: '', tool_calls: [call('t1'), call('t2')] }]
  const play = (events) => events.reduce((entries, [type, data]) => chat.applyChatEvent(entries, type, data), chat.chatEntries({ messages })).slice(1).map(({ kind, id, status }) => [kind, id, status])
  const first = ['tool_end', { call_id: 't1', ok: true }]
  same(play([first, ['done', {}]]), [['tool', 't1', 'ok']], 'stopped before t2 began')
  same(play([first, ['confirm', { call_id: 'c2', tool_call_id: 't2', name: 'set_config' }], ['confirm_result', { call_id: 'c2', approved: false }]]), [['tool', 't1', 'ok'], ['approval', 'c2', 'rejected']])

  const answer = { role: 'tool', tool_call_id: 't1', content: '{"success": true}' }
  const reused = chat.chatEntries({ messages: [{ role: 'assistant', tool_calls: [call('t1', 'get_plan')] }, answer, { role: 'assistant', tool_calls: [call('t1')] }, answer], approvals: [{ call_id: 'c1', tool_call_id: 't1', name: 'set_config', status: 'approved' }] })
  same(reused.map(({ name, approval }) => [name, approval ?? '']), [['get_plan', ''], ['set_config', 'approved']])
})

test('Chat: a reply cannot bring HTML, pictures or unsafe links', () => {
  const html = chat.renderChatMarkdown('<img src=x onerror=alert(1)> ![p](https://evil.example/p.png) [a](javascript:alert(1)) [b](data:text/html,x) [c](/restart) [ok](https://example.com)')
  assert.doesNotMatch(html, /<img|href="(?!https:)/)
  assert.match(html, /<a href="https:\/\/example\.com" target="_blank" rel="noopener noreferrer">ok<\/a>/)
  assert.equal(chat.sourceLink({ url: 'javascript:alert(1)' }), null)
})

test('Chat: prices, model search and provider edits', () => {
  assert.equal(chat.modelPrice({ prompt_price: '0.00000015', completion_price: '0.0000006' }), '$0.15 in, $0.6 out')
  assert.equal(chat.modelPrice({ prompt_price: 0, completion_price: 0 }), 'free')
  assert.equal(chat.modelPrice({ prompt_price: -1, completion_price: -1 }), 'varies')
  assert.equal(chat.modelPrice({}), '')
  const models = [{ id: 'a', free: true }, { id: 'b' }, { id: 'c' }]
  same(chat.filterModels(models, '', true, 'c').map(({ id }) => id), ['a', 'c'], 'the model in use stays listed')

  const types = [{ type: 'one', url: 'https://one', model: 'm1', needs_key: true }, { type: 'two', url: 'http://two', model: '', needs_key: false }]
  const provider = { name: 'mine', type: 'one', url: 'https://one', model: 'typed', needs_key: true }
  same(chat.changeProviderType(provider, 'two', types), { ...provider, type: 'two', url: 'http://two', needs_key: false })
  assert.equal(chat.changeProviderType({ ...provider, url: 'https://own' }, 'two', types).url, 'https://own')
  assert.equal(chat.uniqueProviderName('mine', [provider, { name: 'mine-2' }]), 'mine-3')
  assert.ok(chat.providerProblem(provider, [provider]))
  assert.ok(chat.providerProblem({ ...provider, url: 'ftp://x' }, []))
  assert.equal(chat.providerProblem(provider, []), '')
})
