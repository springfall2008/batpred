import assert from 'node:assert/strict'
import test from 'node:test'
import { fakeHooks, loadTs, nodes, text } from './load-ts.mjs'

/** The Theme & UI page's plan options, on a phone or a wider screen, with some choices already saved. */
function mount(phone, stored = {}, onSaved = () => {}) {
  const hooks = fakeHooks()
  const turned = []
  const { PlanOptions } = loadTs(new URL('../src/components/DisplayOptions.tsx', import.meta.url), {
    mocks: { react: hooks.react },
    localStorage: { getItem: key => stored[key] ?? null, setItem: (key, value) => { stored[key] = value } },
    window: { matchMedia: query => ({ get matches() { return phone && query === '(max-width: 700px)' }, addEventListener: (_, update) => turned.push(update), removeEventListener() {} }), dispatchEvent: onSaved },
    Event,
  })
  const buttons = label => {
    hooks.begin()
    const choice = nodes(PlanOptions({})).find(node => node.props?.label === label)
    hooks.flush()
    return nodes(choice.type(choice.props)).filter(node => node.type === 'button')
  }
  const ticks = (name = 'VisibleColumns') => {
    hooks.begin()
    const picker = nodes(PlanOptions({})).find(node => node.type?.name === name)
    const labels = nodes(picker.type(picker.props)).filter(node => node.type === 'label')
    hooks.flush()
    return Object.fromEntries(labels.map(label => [text(label), nodes(label).find(node => node.type === 'input').props]))
  }
  return {
    stored,
    turn: () => { phone = !phone; turned.forEach(update => update()) },
    ticked: section => Object.entries(ticks(section)).filter(([, input]) => input.checked).map(([name]) => name),
    tick: (name, checked, section) => ticks(section)[name].onChange({ target: { checked } }),
    selected: (label = 'Layout on phones and tablets') => buttons(label).filter(button => button.props['aria-pressed']).map(text),
    choose: (name, label = 'Layout on phones and tablets') => buttons(label).find(button => text(button) === name).props.onClick(),
  }
}

test('the plan layout, row height and table width are saved only when chosen (#7044, #7079)', () => {
  const phone = mount(true)
  assert.deepEqual(phone.selected(), ['Fit to width'])
  assert.deepEqual(phone.selected('Row height'), ['Comfortable'])
  assert.deepEqual(phone.stored, {}, 'opening the page does not save the defaults')
  phone.choose('Scroll')
  phone.choose('Compact', 'Row height')
  assert.deepEqual(phone.selected('Table width on desktop'), ['Fit content'])
  phone.choose('Fit page', 'Table width on desktop')
  assert.deepEqual(phone.selected('Table width on desktop'), ['Fit page'])
  assert.deepEqual(phone.selected(), ['Scroll'])
  assert.deepEqual(phone.selected('Row height'), ['Compact'])
  assert.deepEqual(phone.stored, { 'predbat-plan-phone-layout': 'scroll', 'predbat-plan-row-height': 'compact', 'predbat-plan-table-width': 'page' })
})

test('only the column ticks that were changed are saved, so a wider screen keeps its own defaults', () => {
  const phone = mount(true)
  assert.deepEqual(phone.ticked(), ['Export', 'Cost'])
  phone.turn()
  assert.deepEqual(phone.ticked(), ['Export', 'PV', 'Car', 'iBoost', 'Cost', 'CO₂ intensity', 'CO₂ total'])
  phone.turn()
  phone.tick('Battery kW', true)
  phone.tick('Export', false)
  assert.deepEqual(phone.ticked(), ['Battery kW', 'Cost'])
  assert.deepEqual(JSON.parse(phone.stored['predbat-plan-columns']), { 'battery-power': true, export: false })
  assert.deepEqual(mount(false, phone.stored).ticked(), ['PV', 'Car', 'iBoost', 'Battery kW', 'Cost', 'CO₂ intensity', 'CO₂ total'])
})

test('the plan colours show Cells until another choice is made, and are saved only when chosen (#7047)', () => {
  const options = mount(false)
  assert.deepEqual(options.selected('Plan colours'), ['Cells'])
  assert.deepEqual(options.stored, {}, 'opening the page does not save the default')
  for (const [label, value] of [['Dots', 'dots'], ['Underline', 'underline']]) {
    options.choose(label, 'Plan colours')
    assert.deepEqual(options.selected('Plan colours'), [label])
    assert.deepEqual(options.stored, { 'predbat-plan-colours': value })
    assert.deepEqual(mount(false, options.stored).selected('Plan colours'), [label])
  }
})

test('Show debug is off until chosen, and saved only when chosen (#7085)', () => {
  const options = mount(false)
  assert.deepEqual(options.selected('Show debug'), ['Off'])
  assert.deepEqual(options.stored, {})
  options.choose('On', 'Show debug')
  assert.deepEqual(options.selected('Show debug'), ['On'])
  assert.deepEqual(options.stored, { 'predbat-plan-debug': 'on' })
})

test('the sections above the plan show until unticked, and are saved only when changed', () => {
  const options = mount(true)
  assert.deepEqual(options.ticked('VisibleSections'), ['Plan Summary', 'Plan Timeline'])
  assert.deepEqual(options.stored, {})
  options.tick('Plan Timeline', false, 'VisibleSections')
  assert.deepEqual(options.ticked('VisibleSections'), ['Plan Summary'])
  assert.deepEqual(options.stored, { 'predbat-plan-timeline': 'off' })
  options.tick('Plan Timeline', true, 'VisibleSections')
  assert.deepEqual(options.ticked('VisibleSections'), ['Plan Summary', 'Plan Timeline'])
})

test('each choice tells the plans it changed, after it is saved', () => {
  const seen = []
  const stored = {}
  const options = mount(false, stored, () => seen.push({ ...stored }))
  options.choose('On', 'Show debug')
  options.tick('Export', false)
  assert.deepEqual(seen, [{ 'predbat-plan-debug': 'on' }, { 'predbat-plan-debug': 'on', 'predbat-plan-columns': '{"export":false}' }])
})

test('the plan stays a table until Cards is chosen', () => {
  const options = mount(true)
  assert.deepEqual(options.selected('View'), ['Table'])
  options.choose('Cards', 'View')
  assert.deepEqual(options.selected('View'), ['Cards'])
  assert.throws(() => options.selected(), 'cards have no use for the layout option')
  assert.deepEqual(options.stored, { 'predbat-plan-view': 'cards' })
})
