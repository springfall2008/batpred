import type { ReactNode } from 'react'
import './Popup.css'

// The trigger's rect while any of it is inside the viewport and every scrolling or clipping ancestor; null once none is.
function visibleRect(trigger: HTMLElement, viewport: { left: number, top: number, right: number, bottom: number }) {
  const rect = trigger.getBoundingClientRect()
  let { left, top, right, bottom } = viewport
  for (let element = trigger.parentElement; element && element !== document.documentElement; element = element.parentElement) {
    if (getComputedStyle(element).overflow === 'visible') continue
    const clip = element.getBoundingClientRect()
    left = Math.max(left, clip.left)
    top = Math.max(top, clip.top)
    right = Math.min(right, clip.right)
    bottom = Math.min(bottom, clip.bottom)
  }
  return rect.right < left || rect.left > right || rect.bottom < top || rect.top > bottom ? null : rect
}

// Returns false when the trigger has scrolled out of view, so the popup is not left floating; shows it only to measure and place it.
function positionPopup(popup: HTMLElement, trigger: HTMLElement, show: (visible: boolean) => void) {
  const viewport = window.visualViewport
  const left = (viewport?.offsetLeft ?? 0) + 8
  const top = (viewport?.offsetTop ?? 0) + 8
  const width = (viewport?.width ?? window.innerWidth) - 16
  const bottom = top + (viewport?.height ?? window.innerHeight) - 16
  const anchor = visibleRect(trigger, { left: left - 8, top: top - 8, right: left + width + 8, bottom: bottom + 8 })
  if (!anchor) return false
  show(true)
  popup.style.maxWidth = `min(var(--popup-width, 320px), ${width}px)`
  popup.style.maxHeight = ''
  const box = popup.getBoundingClientRect()
  const roomAbove = anchor.top - 8 - top
  const roomBelow = bottom - anchor.bottom - 8
  const fitsAbove = box.height <= roomAbove
  const fitsBelow = box.height <= roomBelow
  // The preferred side if it fits, else the side that fits, else the side with more room (scrolling the rest).
  const openBelow = popup.dataset.placement === 'below'
    ? fitsBelow || (!fitsAbove && roomBelow >= roomAbove)
    : !fitsAbove && (fitsBelow || roomBelow > roomAbove)
  const height = Math.min(box.height, Math.max(0, openBelow ? roomBelow : roomAbove))
  if (height < box.height) popup.style.maxHeight = `${height}px`
  const wantedLeft = popup.dataset.align === 'start' ? anchor.left : anchor.left + (anchor.width - box.width) / 2
  popup.style.left = `${Math.max(left, Math.min(wantedLeft, left + width - box.width))}px`
  popup.style.top = `${Math.max(top, Math.min(openBelow ? anchor.bottom + 8 : anchor.top - 8 - height, bottom - height))}px`
  return true
}

/** Ref for an open menu or editor: places it by its parent in the top layer, above or below, so a scrolling card can't cut it off. */
export function anchorToParent(element: HTMLElement | null) {
  const trigger = element?.parentElement
  // On a phone the CSS makes it a sheet at the bottom of the screen
  if (!trigger || getComputedStyle(element!).position === 'fixed') return
  const menu = element!
  menu.popover = 'manual'
  menu.dataset.placement = 'below'
  menu.dataset.align = 'start'
  const show = (visible: boolean) => { menu.togglePopover?.(visible) }
  const update = (event?: Event) => {
    // Its own scrolling must not re-measure it
    if (event?.target !== menu && !positionPopup(menu, trigger, show)) show(false)
  }
  update()
  // New content, such as an error, changes its height
  const observer = new ResizeObserver(() => update())
  observer.observe(menu)
  window.addEventListener('scroll', update, true)
  window.addEventListener('resize', update)
  window.visualViewport?.addEventListener('resize', update)
  window.visualViewport?.addEventListener('scroll', update)
  return () => {
    observer.disconnect()
    window.removeEventListener('scroll', update, { capture: true })
    window.removeEventListener('resize', update)
    window.visualViewport?.removeEventListener('resize', update)
    window.visualViewport?.removeEventListener('scroll', update)
    menu.popover = null
  }
}

// Passive tips never take the pointer. Hovering a new trigger replaces even a keyboard-opened tip.
const PASSIVE_SHOW_MS = 180
const PASSIVE_HIDE_MS = 100
let closePassivePopup: (() => void) | undefined

// The parent is the existing hover/focus target. The browser's top layer escapes scrolling cards.
function bindPopup(popup: HTMLSpanElement | null) {
  if (!popup?.parentElement) return
  const trigger = popup.parentElement
  const passive = popup.dataset.passive === 'true'
  let active = false
  let pointerType = ''
  let wasOpen = false
  let opening: ReturnType<typeof setTimeout> | undefined
  let leaving: ReturnType<typeof setTimeout> | undefined
  // Pressing the popup itself (to read, select or scroll it) moves focus away; keep it until Escape or a press elsewhere.
  let held = false
  let pointer: { x: number, y: number } | undefined
  const show = (visible: boolean) => {
    if (visible === !popup.hidden) return
    popup.hidden = !visible
    if (visible) popup.showPopover?.()
    else popup.hidePopover?.()
  }
  // While the trigger is scrolled out of view the popup hides, but stays active so it returns when scrolled back.
  const update = () => {
    if (opening !== undefined) return
    if (!positionPopup(popup, trigger, show)) show(false)
  }
  const trackPointer = (event: Event) => {
    const { clientX: x, clientY: y } = event as PointerEvent
    if (!passive) {
      pointer = { x, y }
    } else if (leaving !== undefined && !popup.hidden) {
      // A passive tip ignores pointer events, so detect crossing its text on the document.
      const box = popup.getBoundingClientRect()
      if (x >= box.left && x <= box.right && y >= box.top && y <= box.bottom) close()
    }
  }
  const listeners: [EventTarget | null, string, EventListener, boolean?][] = [
    // Scrolling the popup's own overflow must not re-measure it, which would reset that scroll.
    [window, 'scroll', (event) => { if (event.target !== popup) update() }, true],
    [window, 'resize', update],
    [window.visualViewport, 'resize', update],
    [window.visualViewport, 'scroll', update],
    [document, 'keydown', (event) => { if ((event as KeyboardEvent).key === 'Escape') close() }],
    // A tap elsewhere closes it even when the trigger cannot take focus; capture, as the plan's action control stops pointerdown bubbling.
    [document, 'pointerdown', (event) => { if (!trigger.contains(event.target as Node)) close() }, true],
    [document, 'pointermove', trackPointer, true]
  ]
  const cancelTimers = () => {
    clearTimeout(opening)
    clearTimeout(leaving)
    opening = leaving = undefined
  }
  const close = () => {
    cancelTimers()
    held = false
    if (!active) return
    active = false
    if (closePassivePopup === close) closePassivePopup = undefined
    show(false)
    listeners.forEach(([target, type, listener, capture]) => target?.removeEventListener(type, listener, capture))
  }
  const activate = (delay: boolean) => {
    if (passive) cancelTimers()
    if (!active) {
      if (passive) {
        closePassivePopup?.()
        closePassivePopup = close
      }
      active = true
      listeners.forEach(([target, type, listener, capture]) => target?.addEventListener(type, listener, capture))
    }
    if (delay && popup.hidden) {
      opening = setTimeout(() => {
        opening = undefined
        update()
      }, PASSIVE_SHOW_MS)
    } else if (popup.hidden) update()
  }
  const open = () => activate(false)
  // Only a real mouse or trackpad opens on hover: opening on a touch tap makes iOS hold back the tap's click.
  const hover = (event: PointerEvent) => {
    if (event.pointerType === 'mouse') activate(passive)
  }
  const press = (event: PointerEvent) => {
    pointerType = event.pointerType
    wasOpen = active
  }
  // A tap toggles it, so triggers that never take focus (an icon inside a button, a button on iOS) still open it.
  // It checks the state from before the tap, as focusing the trigger during the tap may already have opened it.
  // Enter or Space on a button (a click with no pointer, detail 0) opens it again after Escape.
  const tap = (event: MouseEvent) => {
    if (event.detail === 0) open()
    else if (pointerType && pointerType !== 'mouse') {
      if (wasOpen) close()
      else open()
    }
  }
  // Triggers that are not buttons (a focusable legend span) get no click from the keyboard, so Enter or Space reopens them after Escape.
  const key = (event: KeyboardEvent) => {
    if (event.key === 'Enter' || event.key === ' ') open()
  }
  // The pointer is in the gap between the trigger and the popup, however slowly it is crossing it. The edges overlap
  // by 2 px, as at a fractional edge the browser can report neither the trigger nor the popup as hovered.
  const crossing = () => {
    if (!pointer || popup.hidden) return false
    const from = trigger.getBoundingClientRect()
    const to = popup.getBoundingClientRect()
    return pointer.x >= Math.min(from.left, to.left) - 2 && pointer.x <= Math.max(from.right, to.right) + 2
      && pointer.y >= Math.min(from.bottom, to.bottom) - 2 && pointer.y <= Math.max(from.top, to.top) + 2
  }
  // Hovering the popup keeps it open (a top-layer popup does not count as hovering its trigger); the short wait lets the pointer cross the gap.
  const leave = (event?: Event) => {
    if (passive) {
      if (popup.hidden || event?.type === 'focusout') return close()
      clearTimeout(leaving)
      leaving = setTimeout(close, PASSIVE_HIDE_MS)
      return
    }
    clearTimeout(leaving)
    leaving = setTimeout(() => {
      if (held || trigger.matches(':hover, :focus-within') || popup.matches(':hover')) return
      if (crossing()) leave()
      else close()
    }, 150)
  }
  // A click on the popup's text is not a click on the control it belongs to, nor on whatever lies under it.
  const keep = (event: MouseEvent) => event.stopPropagation()
  const hold = () => {
    held = true
  }
  trigger.addEventListener('pointerenter', hover)
  trigger.addEventListener('pointerdown', press)
  trigger.addEventListener('click', tap)
  trigger.addEventListener('keydown', key)
  trigger.addEventListener('mouseleave', leave)
  trigger.addEventListener('focusin', open)
  trigger.addEventListener('focusout', leave)
  popup.addEventListener('click', keep)
  popup.addEventListener('mouseleave', leave)
  popup.addEventListener('pointerdown', hold)
  return () => {
    popup.removeEventListener('pointerdown', hold)
    popup.removeEventListener('click', keep)
    popup.removeEventListener('mouseleave', leave)
    close()
    trigger.removeEventListener('pointerenter', hover)
    trigger.removeEventListener('pointerdown', press)
    trigger.removeEventListener('click', tap)
    trigger.removeEventListener('keydown', key)
    trigger.removeEventListener('mouseleave', leave)
    trigger.removeEventListener('focusin', open)
    trigger.removeEventListener('focusout', leave)
  }
}

export default function Popup({ children, placement = 'below', className = '', id, passive }: {
  passive?: boolean
  children: ReactNode
  id?: string
  placement?: 'above' | 'below'
  className?: string
}) {
  return <span ref={bindPopup} id={id} hidden popover="manual" role="tooltip" className={`popup ${className}`} data-placement={placement} data-passive={passive}>{children}</span>
}
