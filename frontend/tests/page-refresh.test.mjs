import assert from 'node:assert/strict'
import fs from 'node:fs'
import vm from 'node:vm'
import { test } from 'node:test'

// The classic pages' auto-refresh script lives in web_helper.py; run it against a fake page (batpred#6713)
const helper = fs.readFileSync(new URL('../../apps/predbat/web_helper.py', import.meta.url), 'utf8')
const refreshFunction = helper.slice(helper.indexOf('def get_page_refresh_js'))
const script = refreshFunction.match(/<script>([\s\S]*?)<\/script>/)[1].replace('REFRESH_MS', '60000')
const app = fs.readFileSync(new URL('../src/App.tsx', import.meta.url), 'utf8')

function page({ hidden = false, replies }) {
  const timers = new Map()
  let nextTimer = 1
  const listeners = {}
  const state = { pings: 0, replaced: null, notice: null }
  const document = {
    hidden,
    addEventListener: (name, handler) => { listeners[name] = handler },
    getElementById: () => state.notice,
    createElement: () => ({ style: {}, setAttribute() {}, appendChild() {} }),
    body: { appendChild: node => { state.notice = node } }
  }
  const window = { location: { href: 'http://predbat/compare#top', replace: url => { state.replaced = url }, reload() {} } }
  window.top = window
  vm.runInNewContext(script, {
    document, window, AbortSignal, Error,
    setTimeout: (handler, delay) => { timers.set(nextTimer, { handler, delay }); return nextTimer++ },
    clearTimeout: id => timers.delete(id),
    fetch: async () => {
      const reply = replies[Math.min(state.pings++, replies.length - 1)]
      return { json: async () => { if (reply.html) throw new SyntaxError('Unexpected token <'); return reply.json } }
    }
  })
  return {
    state,
    document,
    async tick() {
      const [id, timer] = timers.entries().next().value
      timers.delete(id)
      timer.handler()
      await new Promise(resolve => setImmediate(resolve))
      return timer.delay
    },
    async show() {
      document.hidden = false
      listeners.visibilitychange()
      await new Promise(resolve => setImmediate(resolve))
    },
    pendingDelays: () => [...timers.values()].map(timer => timer.delay)
  }
}

test('any JSON reply from Predbat reloads the page with GET, even a 500 health failure', async () => {
  const fake = page({ replies: [{ json: { result: 'error' } }] })
  assert.equal(await fake.tick(), 60000)
  assert.equal(fake.state.replaced, 'http://predbat/compare')
  assert.equal(fake.state.notice, null)
})

test('an ingress error page keeps the page, retries once quietly, then shows the notice', async () => {
  const fake = page({ replies: [{ html: true }] })
  await fake.tick()
  assert.equal(fake.state.replaced, null)
  assert.equal(fake.state.notice, null)
  assert.deepEqual(fake.pendingDelays(), [3000])
  await fake.tick()
  assert.notEqual(fake.state.notice, null)
  assert.equal(fake.state.replaced, null)
})

test('the page reloads by itself once the session is back', async () => {
  const fake = page({ replies: [{ html: true }, { html: true }, { json: { result: 'ok' } }] })
  await fake.tick()
  await fake.tick()
  await fake.tick()
  assert.equal(fake.state.replaced, 'http://predbat/compare')
})

test('a hidden tab does not ping until it is shown', async () => {
  const fake = page({ hidden: true, replies: [{ json: { result: 'ok' } }] })
  await fake.tick()
  assert.equal(fake.state.pings, 0)
  await fake.show()
  assert.equal(fake.state.pings, 1)
  assert.equal(fake.state.replaced, 'http://predbat/compare')
})

test('the modern UI polls when the tab is shown and cleans the listener up', () => {
  assert.match(app, /document\.addEventListener\('visibilitychange', refreshOnVisible\)/)
  assert.match(app, /document\.removeEventListener\('visibilitychange', refreshOnVisible\)/)
  assert.match(app, /function refreshOnVisible\(\) \{\s*if \(!document\.hidden\)/)
  // Each dashboard poll is skipped while the tab is hidden; refreshOnVisible catches up when it returns.
  for (const [fetcher, source] of [['fetchStatus', 'status'], ['fetchPlan', 'plan'], ['fetchPowerFlow', 'powerFlow']]) {
    assert.match(app, new RegExp(`Timer = window\\.setInterval\\(\\(\\) => \\{\\s*if \\(document\\.hidden \\|\\| inFlightRef\\.current\\.${source}\\) return\\s*${fetcher}\\(\\)`))
  }
})

test('the modern UI warning offers a Reload of the HA page', () => {
  assert.match(app, /window\.top!\.location\.reload\(\)/)
  assert.match(app, /className="api-error-notice"[\s\S]{0,400}onClick=\{reloadHomeAssistant\}/)
})
