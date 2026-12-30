import assert from 'node:assert/strict'
import { test } from 'node:test'

import { fakeHooks, loadTs, nodes, settle, text } from './load-ts.mjs'

function setup(fetch) {
  const hooks = fakeHooks()
  const timers = []
  const { default: InverterRefresh } = loadTs(new URL('../src/components/InverterRefresh.tsx', import.meta.url), {
    mocks: { react: hooks.react, '@fortawesome/react-fontawesome': { FontAwesomeIcon: () => null } },
    fetch, Error, window: { setTimeout: (run, ms) => timers.push({ run, ms }), clearTimeout: id => { if (id) timers[id - 1].cleared = true } }
  })
  const render = () => {
    hooks.begin()
    const tree = InverterRefresh()
    hooks.flush()
    const said = role => text(nodes(tree).find(node => node.props?.role === role))
    return { button: nodes(tree).find(node => node.type === 'button'), status: said('status'), alert: said('alert') }
  }
  return { render, timers, hooks }
}

test('refresh asks Predbat to read the inverter once, and says so without claiming it is done', async () => {
  const calls = []
  let answer
  const { render, timers } = setup((url, options) => { calls.push([url, options.method]); return new Promise(resolve => { answer = resolve }) })
  assert.equal(render().button.props.disabled, false)
  assert.equal(render().status, '')
  render().button.props.onClick()
  assert.equal(render().button.props.disabled, true)
  answer({ ok: true, json: async () => ({ success: true }) })
  await settle()
  assert.deepEqual(calls, [['../inverter_refresh', 'POST']])
  assert.match(render().status, /Refresh requested/)
  assert.equal(render().alert, '')
  assert.equal(render().button.props.disabled, true)
  // The note goes, and the button comes back, once new readings have had time to arrive
  const timer = timers.findLast(timer => !timer.cleared)
  assert.equal(timer.ms, 20_000)
  timer.run()
  assert.equal(render().status, '')
  assert.equal(render().button.props.disabled, false)
})

test('a failed refresh shows why and can be tried again', async () => {
  for (const [fetch, reason] of [
    [async () => ({ ok: false, status: 500, json: async () => ({ success: false, message: 'no inverter' }) }), /no inverter/],
    [async () => ({ ok: false, status: 401, json: async () => { throw new Error('not JSON') } }), /HTTP 401/],
    [async () => { throw new Error('offline') }, /offline/]
  ]) {
    const { render } = setup(fetch)
    render().button.props.onClick()
    await settle()
    assert.match(render().alert, reason)
    assert.equal(render().status, '')
    assert.equal(render().button.props.disabled, false)
  }
})
