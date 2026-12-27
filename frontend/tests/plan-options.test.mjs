import assert from 'node:assert/strict'
import test from 'node:test'
import { fakeHooks, loadTs, nodes, text } from './load-ts.mjs'

/** The Theme & UI page's plan options, on a phone or a wider screen, with some choices already saved. */
function mount(phone, stored = {}) {
  const hooks = fakeHooks()
  const { PlanOptions } = loadTs(new URL('../src/components/DisplayOptions.tsx', import.meta.url), {
    mocks: { react: hooks.react },
    localStorage: { getItem: key => stored[key] ?? null, setItem: (key, value) => { stored[key] = value } },
    window: { matchMedia: query => ({ matches: phone && query === '(max-width: 700px)' }) },
  })
  const layouts = () => {
    hooks.begin()
    const choice = nodes(PlanOptions()).find(node => node.props?.label === 'On phones and tablets')
    hooks.flush()
    return nodes(choice.type(choice.props)).filter(node => node.type === 'button')
  }
  return {
    stored,
    selected: () => layouts().filter(button => button.props['aria-pressed']).map(text),
    choose: name => layouts().find(button => text(button) === name).props.onClick(),
  }
}

test('the plan layout shows the default for the screen, and is saved only when chosen (#7044)', () => {
  const layoutKeys = stored => Object.keys(stored).filter(key => key.includes('layout'))
  const tablet = mount(false)
  assert.deepEqual(tablet.selected(), ['Fit to width'])
  assert.deepEqual(layoutKeys(tablet.stored), [])

  const phone = mount(true)
  assert.deepEqual(phone.selected(), ['Compact'])
  assert.deepEqual(layoutKeys(phone.stored), [], 'opening the page does not save the default')
  phone.choose('Fit to width')
  assert.deepEqual(phone.selected(), ['Fit to width'])
  assert.equal(phone.stored['predbat-plan-small-screen-layout'], 'fit')
  assert.deepEqual(layoutKeys(phone.stored), ['predbat-plan-small-screen-layout'])
})
