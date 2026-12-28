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
  const buttons = label => {
    hooks.begin()
    const choice = nodes(PlanOptions()).find(node => node.props?.label === label)
    hooks.flush()
    return nodes(choice.type(choice.props)).filter(node => node.type === 'button')
  }
  return {
    stored,
    selected: (label = 'Layout on phones and tablets') => buttons(label).filter(button => button.props['aria-pressed']).map(text),
    choose: (name, label = 'Layout on phones and tablets') => buttons(label).find(button => text(button) === name).props.onClick(),
  }
}

test('the plan layout shows the default for the screen, and is saved only when chosen (#7044)', () => {
  const tablet = mount(false)
  assert.deepEqual(tablet.selected(), ['Fit to width'])
  assert.deepEqual(tablet.stored, {})

  const phone = mount(true)
  assert.deepEqual(phone.selected(), ['Compact'])
  assert.deepEqual(phone.stored, {}, 'opening the page does not save the default')
  phone.choose('Fit to width')
  assert.deepEqual(phone.selected(), ['Fit to width'])
  assert.deepEqual(phone.stored, { 'predbat-plan-small-screen-layout': 'fit' })
})

test('the plan colours show Cells until Dots is chosen, and are saved only when chosen (#7047)', () => {
  const options = mount(false)
  assert.deepEqual(options.selected('Plan colours'), ['Cells'])
  assert.deepEqual(options.stored, {}, 'opening the page does not save the default')
  options.choose('Dots', 'Plan colours')
  assert.deepEqual(options.selected('Plan colours'), ['Dots'])
  assert.deepEqual(options.stored, { 'predbat-plan-colours': 'dots' })
  assert.deepEqual(mount(false, options.stored).selected('Plan colours'), ['Dots'])
})
