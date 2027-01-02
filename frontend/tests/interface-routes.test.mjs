import assert from 'node:assert/strict'
import fs from 'node:fs'
import vm from 'node:vm'
import test from 'node:test'

const main = fs.readFileSync(new URL('../src/main.tsx', import.meta.url), 'utf8')
const remember = main.slice(main.indexOf('const uiPath'), main.indexOf('createRoot('))
const backend = fs.readFileSync(new URL('../../apps/predbat/web.py', import.meta.url), 'utf8')
const landingScript = backend.slice(backend.indexOf('const key ='), backend.indexOf('</script>', backend.indexOf('const key =')))
const landing = landingScript.replace('MODERN_AVAILABLE', 'true').replace('DESTINATION', '"./plan"')

/** Run the page at the main address and return where it goes. */
function openMainAddress({ base = '/', search = '', localStorage, script = landing }) {
  let destination
  vm.runInNewContext(script, { localStorage, URLSearchParams, location: { pathname: base, search, replace: (value) => { destination = value } } })
  return destination
}

for (const base of ['/', '/api/hassio_ingress/example/', '/another-instance/']) {
  test(`opens the modern interface unless classic was chosen under ${base}`, () => {
    const values = new Map()
    const localStorage = {
      setItem: (key, value) => values.set(key, value),
      getItem: (key) => values.get(key) ?? null,
    }
    const open = (search) => openMainAddress({ base, search, localStorage })
    const openModernPage = () => vm.runInNewContext(remember, { window: { location: { pathname: `${base}ui/plan` } }, localStorage })

    assert.equal(new URL(open(''), `https://example.test${base}`).pathname, `${base}ui/`)
    assert.equal(values.size, 0)
    assert.equal(open('?ui=classic'), './plan')
    assert.equal(open(''), './plan', 'the classic choice is remembered')
    openModernPage()
    assert.equal(open(''), './ui/', 'opening the modern interface switches back')
    assert.deepEqual([...values], [[`predbat-interface:${base}`, 'modern']])
    assert.equal(new URL('../api/plan_data', `https://example.test${base}ui/plan`).pathname, `${base}api/plan_data`)
    assert.equal(new URL('./charts', `https://example.test${base}ui/plan`).pathname, `${base}ui/charts`)
  })
}

test('both interfaces can be opened when browser storage is blocked', () => {
  const blocked = () => { throw new Error('Storage blocked') }
  const localStorage = { getItem: blocked, setItem: blocked }
  assert.equal(openMainAddress({ localStorage }), './ui/')
  assert.equal(openMainAddress({ localStorage, search: '?ui=classic' }), './plan')
})

test('the classic interface opens when the modern files are missing', () => {
  const localStorage = { getItem: () => 'modern', setItem() {} }
  assert.equal(openMainAddress({ localStorage, script: landingScript.replace('MODERN_AVAILABLE', 'false').replace('DESTINATION', '"./plan"') }), './plan')
})
