import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import test from 'node:test'
import vm from 'node:vm'

import { compile } from './load-ts.mjs'

const source = readFileSync(new URL('../src/components/Popup.tsx', import.meta.url), 'utf8')
const code = compile(source)

function setup(placement, left, top, height = 60, passive) {
  const window = Object.assign(new EventTarget(), { visualViewport: Object.assign(new EventTarget(), { offsetLeft: 20, offsetTop: 10, width: 400, height: 300 }) })
  const document = new EventTarget()
  // Run one round of pending timers, leaving timers created by their callbacks for the next flush.
  const timers = new Set()
  const context = {
    window, document, exports: {}, require: () => ({}),
    setTimeout(callback) { timers.add(callback); return callback },
    clearTimeout(callback) { timers.delete(callback) }
  }
  const flush = () => {
    for (const run of [...timers]) if (timers.delete(run)) run()
  }
  vm.runInNewContext(code, context)
  return { ...bind(context, placement, left, top, height, passive), window, document, flush, context }
}

function bind(context, placement, left, top, height, passive) {
  const trigger = Object.assign(new EventTarget(), {
    matches: () => false,
    contains: (node) => node === trigger,
    getBoundingClientRect: () => ({ left, top, bottom: top + 20, right: left + 20, width: 20 })
  })
  const popup = Object.assign(new EventTarget(), {
    matches: () => false,
    parentElement: trigger, hidden: true, style: {}, dataset: { placement, passive },
    getBoundingClientRect: () => ({ width: 200, height: popup.style.maxHeight ? Math.min(height, parseFloat(popup.style.maxHeight)) : height })
  })
  const cleanup = context.bindPopup(popup)
  return { popup, trigger, cleanup }
}

const hover = target => target.dispatchEvent(Object.assign(new Event('pointerenter'), { pointerType: 'mouse' }))

test('passive tips ignore fly-bys, tolerate a brief exit and disappear when crossed', () => {
  const { popup, trigger, flush, document } = setup('above', 100, 200, 60, 'true')
  popup.getBoundingClientRect = () => ({ left: 28, right: 228, top: 132, bottom: 192, width: 200, height: 60 })
  hover(trigger)
  assert.equal(popup.hidden, true)
  trigger.dispatchEvent(new Event('mouseleave'))
  flush()
  assert.equal(popup.hidden, true, 'leaving cancels the pending reveal')
  hover(trigger)
  flush()
  assert.equal(popup.hidden, false)
  trigger.dispatchEvent(new Event('mouseleave'))
  assert.equal(popup.hidden, false)
  hover(trigger)
  flush()
  assert.equal(popup.hidden, false, 're-entry cancels dismissal')
  trigger.dispatchEvent(new Event('mouseleave'))
  flush()
  assert.equal(popup.hidden, true)
  hover(trigger)
  flush()
  trigger.dispatchEvent(new Event('mouseleave'))
  document.dispatchEvent(Object.assign(new Event('pointermove'), { clientX: 110, clientY: 160 }))
  assert.equal(popup.hidden, true, 'crossing the tip dismisses it without waiting')
})

test('a new passive trigger replaces the old one, and Escape cancels a pending reveal', () => {
  const { popup, trigger, cleanup, context, document, flush } = setup('above', 100, 200, 60, 'true')
  const { popup: next, trigger: other } = bind(context, 'above', 100, 240, 60, 'true')
  trigger.dispatchEvent(new Event('focusin'))
  assert.equal(popup.hidden, false, 'keyboard focus opens immediately')
  hover(other)
  assert.equal(popup.hidden, true)
  assert.equal(next.hidden, true)
  document.dispatchEvent(Object.assign(new Event('keydown'), { key: 'Escape' }))
  flush()
  assert.equal(next.hidden, true)
  hover(trigger)
  flush()
  trigger.dispatchEvent(new Event('mouseleave'))
  hover(other)
  assert.equal(popup.hidden, true, 'switching rows skips the grace period')
  cleanup()
  flush()
  assert.equal(next.hidden, false, 'removing the old row leaves the new timer alone')
})

test('hover flips above the bottom edge and clamps to the zoomed viewport', () => {
  const { popup, trigger, window, flush } = setup('below', 330, 260)
  trigger.dispatchEvent(Object.assign(new Event('pointerenter'), { pointerType: 'mouse' }))
  assert.equal(popup.hidden, false)
  assert.equal(popup.style.left, '212px')
  assert.equal(popup.style.top, '192px')
  window.visualViewport.width = 350
  window.visualViewport.dispatchEvent(new Event('resize'))
  assert.equal(popup.style.left, '162px')
  trigger.dispatchEvent(new Event('mouseleave'))
  flush()
  assert.equal(popup.hidden, true)
})

test('focus flips below the top edge, Escape dismisses and cleanup detaches listeners', () => {
  const { popup, trigger, document, cleanup } = setup('above', 30, 20)
  trigger.dispatchEvent(new Event('focusin'))
  assert.equal(popup.style.top, '48px')
  assert.equal(popup.style.left, '28px')
  document.dispatchEvent(Object.assign(new Event('keydown'), { key: 'Escape' }))
  assert.equal(popup.hidden, true)
  cleanup()
  trigger.dispatchEvent(new Event('focusin'))
  assert.equal(popup.hidden, true)
})

test('a touch tap does not open on hover, but focus still does', () => {
  const { popup, trigger } = setup('below', 100, 100)
  trigger.dispatchEvent(Object.assign(new Event('pointerenter'), { pointerType: 'touch' }))
  assert.equal(popup.hidden, true)
  trigger.dispatchEvent(new Event('focusin'))
  assert.equal(popup.hidden, false)
})

test('the Config page help renders through Popup, not a clipped ::after', () => {
  const page = readFileSync(new URL('../src/pages/ConfigPage.tsx', import.meta.url), 'utf8')
  const css = readFileSync(new URL('../src/pages/ConfigPage.css', import.meta.url), 'utf8')
  assert.match(page, /\{item\.description && <button type="button" className="config-help" aria-label=\{`Help for \$\{item\.friendly_name\}`\} aria-describedby=\{`config-help-\$\{item\.name\}`\}>/)
  assert.match(page, /<Popup id=\{`config-help-\$\{item\.name\}`\} className="config-help-popup">\{item\.description\}<\/Popup>/)
  assert.doesNotMatch(page, /data-tooltip/)
  assert.doesNotMatch(css, /config-help::after/)
})

test('the Plan column help is a labelled button described by its Popup', () => {
  const table = readFileSync(new URL('../src/components/PlanTable.tsx', import.meta.url), 'utf8')
  // Just "Help": the column header already names the column, and a header's name includes its button's.
  assert.match(table, /<button type="button" className="plan-tooltip-trigger" aria-label="Help" aria-describedby=\{helpId\}>/)
  assert.match(table, /<Popup id=\{helpId\}>\{help\}<\/Popup>/)
  assert.doesNotMatch(table, /tabIndex=\{0\} aria-label=\{help\}/)
  // The icon and short mobile label are visual only, so the column is named once by its full label.
  assert.equal(table.match(/className=\{\['plan-column-(?:icon|label-mobile)'[^\n]*\n\s*aria-hidden="true"/g)?.length, 2)
})

test('scrolling the trigger out of view hides the popup until it scrolls back', () => {
  const { popup, trigger, window } = setup('below', 100, 100)
  const visible = trigger.getBoundingClientRect
  trigger.dispatchEvent(new Event('focusin'))
  assert.equal(popup.hidden, false)
  trigger.getBoundingClientRect = () => ({ left: 100, top: -40, bottom: -20, right: 120, width: 20 })
  window.dispatchEvent(new Event('scroll'))
  assert.equal(popup.hidden, true)
  trigger.getBoundingClientRect = visible
  window.dispatchEvent(new Event('scroll'))
  assert.equal(popup.hidden, false)
})

test('a tap toggles the popup, also when the tap focused the trigger, and a tap elsewhere closes it', () => {
  const { popup, trigger, document } = setup('below', 100, 100)
  const tap = (focus) => {
    trigger.dispatchEvent(Object.assign(new Event('pointerdown'), { pointerType: 'touch' }))
    if (focus) trigger.dispatchEvent(new Event('focusin'))
    trigger.dispatchEvent(new Event('click'))
  }
  trigger.dispatchEvent(Object.assign(new Event('pointerdown'), { pointerType: 'mouse' }))
  trigger.dispatchEvent(new Event('click'))
  assert.equal(popup.hidden, true, 'a mouse click leaves it to hover')
  tap(true)
  assert.equal(popup.hidden, false, 'focus opened it and the same tap keeps it open')
  tap(false)
  assert.equal(popup.hidden, true, 'a second tap closes it')
  tap(false)
  assert.equal(popup.hidden, false, 'a trigger that never takes focus opens on a tap')
  const tapOn = (target) => document.dispatchEvent(Object.defineProperty(new Event('pointerdown'), 'target', { value: target }))
  tapOn(trigger)
  assert.equal(popup.hidden, false, 'a tap on the trigger keeps it open')
  tapOn({})
  assert.equal(popup.hidden, true)
})

test('a tap elsewhere is seen in the capture phase, so a control that stops pointerdown bubbling still closes it', () => {
  const { trigger, document } = setup('below', 100, 100)
  const added = []
  const add = document.addEventListener.bind(document)
  document.addEventListener = (type, listener, capture) => { added.push([type, capture]); add(type, listener, capture) }
  trigger.dispatchEvent(new Event('focusin'))
  assert.deepEqual(added.find(([type]) => type === 'pointerdown'), ['pointerdown', true])
})

test('the predicted-rate icon takes its pointer type from pointerdown, as a click is not a PointerEvent everywhere', () => {
  const table = readFileSync(new URL('../src/components/PlanTable.tsx', import.meta.url), 'utf8')
  assert.match(table, /onPointerDown=\{\(event\) => \{\s*predictedPointerType\.current = event\.pointerType/)
  assert.match(table, /if \(predictedPointerType\.current !== 'mouse'\) event\.stopPropagation\(\)/)
  assert.doesNotMatch(table, /nativeEvent as PointerEvent/)
})

test('Enter or Space (a click with no pointer) reopens the popup after Escape', () => {
  const { popup, trigger, document } = setup('below', 100, 100)
  trigger.dispatchEvent(new Event('focusin'))
  document.dispatchEvent(Object.assign(new Event('keydown'), { key: 'Escape' }))
  assert.equal(popup.hidden, true)
  trigger.dispatchEvent(Object.assign(new Event('click'), { detail: 0 }))
  assert.equal(popup.hidden, false)
  trigger.dispatchEvent(Object.assign(new Event('click'), { detail: 0 }))
  assert.equal(popup.hidden, false, 'a second key press keeps it open; Escape or leaving closes it')
})

test('Enter or Space reopens a trigger that is not a button, which gets no click from the keyboard', () => {
  const { popup, trigger, document, cleanup } = setup('below', 100, 100)
  trigger.dispatchEvent(new Event('focusin'))
  document.dispatchEvent(Object.assign(new Event('keydown'), { key: 'Escape' }))
  assert.equal(popup.hidden, true)
  trigger.dispatchEvent(Object.assign(new Event('keydown'), { key: 'Tab' }))
  assert.equal(popup.hidden, true)
  trigger.dispatchEvent(Object.assign(new Event('keydown'), { key: ' ' }))
  assert.equal(popup.hidden, false)
  cleanup()
  trigger.dispatchEvent(Object.assign(new Event('keydown'), { key: 'Enter' }))
  assert.equal(popup.hidden, true, 'cleanup detaches the key listener')
})

test('help taller than either side opens on the side with more room and scrolls', () => {
  // Viewport 18..302 (after the 8 px inset), trigger at 120..140: 94 px above, 154 px below.
  const { popup, trigger } = setup('above', 100, 120, 500)
  trigger.dispatchEvent(new Event('focusin'))
  assert.equal(popup.style.maxHeight, '154px')
  assert.equal(popup.style.top, '148px')
})

test('scrolling inside the popup does not re-measure it, and clicks on it stay with the popup', () => {
  const { popup, trigger, window } = setup('below', 100, 100)
  trigger.dispatchEvent(new Event('focusin'))
  popup.style.top = 'kept'
  window.dispatchEvent(Object.defineProperty(new Event('scroll'), 'target', { value: popup }))
  assert.equal(popup.style.top, 'kept')
  let reached = false
  trigger.addEventListener('click', () => { reached = true })
  const click = new Event('click', { bubbles: true })
  popup.dispatchEvent(click)
  assert.equal(click.cancelBubble, true, 'the click is stopped at the popup')
  assert.equal(reached, false)
})

test('the pointer can move from the trigger onto the popup without closing it', () => {
  const { popup, trigger, flush } = setup('below', 100, 100)
  trigger.dispatchEvent(Object.assign(new Event('pointerenter'), { pointerType: 'mouse' }))
  popup.matches = (selector) => selector === ':hover'
  trigger.dispatchEvent(new Event('mouseleave'))
  flush()
  assert.equal(popup.hidden, false)
  popup.matches = () => false
  popup.dispatchEvent(new Event('mouseleave'))
  flush()
  assert.equal(popup.hidden, true)
})

test('pressing the popup keeps it open when focus leaves, until a press elsewhere', () => {
  const { popup, trigger, document, flush } = setup('below', 100, 100)
  trigger.dispatchEvent(new Event('focusin'))
  popup.dispatchEvent(new Event('pointerdown'))
  trigger.dispatchEvent(new Event('focusout'))
  flush()
  assert.equal(popup.hidden, false)
  document.dispatchEvent(Object.defineProperty(new Event('pointerdown'), 'target', { value: {} }))
  assert.equal(popup.hidden, true)
})

test('a slow crossing of the gap keeps the popup open for as long as the pointer is in it', () => {
  // Trigger 100..120 x 100..120; the popup opens below at top 128, so the gap is y 120..128.
  const { popup, trigger, document, flush } = setup('below', 100, 100)
  popup.getBoundingClientRect = () => ({ left: 10, right: 210, top: popup.style.top === '128px' ? 128 : 0, bottom: 188, width: 200, height: 60 })
  trigger.dispatchEvent(Object.assign(new Event('pointerenter'), { pointerType: 'mouse' }))
  assert.equal(popup.style.top, '128px')
  const move = (x, y) => document.dispatchEvent(Object.assign(new Event('pointermove'), { clientX: x, clientY: y }))
  move(110, 124)
  trigger.dispatchEvent(new Event('mouseleave'))
  flush()
  flush()
  assert.equal(popup.hidden, false, 'still crossing after two waits')
  move(400, 124)
  flush()
  assert.equal(popup.hidden, true, 'left the gap sideways')
})

test('a crossing upwards still counts just inside a fractional popup edge', () => {
  // Trigger 100..120 at y 260..280 near the bottom, so the popup opens above it, ending at y 252.
  const { popup, trigger, document, flush } = setup('below', 100, 260)
  popup.getBoundingClientRect = () => ({ left: 10, right: 210, top: 192, bottom: 252.39, width: 200, height: 60 })
  trigger.dispatchEvent(Object.assign(new Event('pointerenter'), { pointerType: 'mouse' }))
  document.dispatchEvent(Object.assign(new Event('pointermove'), { clientX: 108, clientY: 252.28 }))
  trigger.dispatchEvent(new Event('mouseleave'))
  flush()
  assert.equal(popup.hidden, false)
})

test('an open menu goes below its button, or above it near the bottom, lined up with its left edge', () => {
  const { window, context } = setup('below', 100, 200)
  class ResizeObserver { observe() {} disconnect() {} }
  const open = (left, top, position = 'absolute') => {
    Object.assign(context, { ResizeObserver, getComputedStyle: () => ({ position }) })
    const trigger = { getBoundingClientRect: () => ({ left, top, bottom: top + 20, right: left + 20, width: 20 }) }
    const menu = {
      parentElement: trigger, style: {}, dataset: {}, shown: false,
      togglePopover(visible) { this.shown = visible },
      getBoundingClientRect: () => ({ width: 200, height: 100 })
    }
    return { trigger, menu, cleanup: context.exports.anchorToParent(menu) }
  }
  // The visual viewport runs from 20 to 420 across and 10 to 310 down
  const { menu, trigger, cleanup } = open(100, 100)
  assert.deepEqual([menu.shown, menu.style.left, menu.style.top], [true, '100px', '128px'])
  assert.equal(open(100, 280).menu.style.top, '172px')
  assert.equal(open(400, 100).menu.style.left, '212px')
  // It hides while its button is scrolled out of sight, and stops following once closed
  trigger.getBoundingClientRect = () => ({ left: 100, top: -60, bottom: -40, right: 120, width: 20 })
  window.dispatchEvent(new Event('scroll'))
  assert.equal(menu.shown, false)
  cleanup()
  trigger.getBoundingClientRect = () => ({ left: 100, top: 100, bottom: 120, right: 120, width: 20 })
  window.dispatchEvent(new Event('scroll'))
  assert.equal(menu.shown, false)
  // A phone's bottom sheet keeps its CSS position
  const sheet = open(100, 100, 'fixed').menu
  assert.deepEqual([sheet.popover, sheet.style], [undefined, {}])
})
