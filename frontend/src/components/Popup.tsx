import type { ReactNode } from 'react'
import './Popup.css'

// The part of the trigger not cut off by the viewport or by a scrolling or clipping ancestor; null once none is left.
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

// Returns false when the trigger has scrolled out of view, so the popup is not left floating.
function positionPopup(popup: HTMLElement, trigger: HTMLElement) {
  const viewport = window.visualViewport
  const left = (viewport?.offsetLeft ?? 0) + 8
  const top = (viewport?.offsetTop ?? 0) + 8
  const width = (viewport?.width ?? window.innerWidth) - 16
  const bottom = top + (viewport?.height ?? window.innerHeight) - 16
  const anchor = visibleRect(trigger, { left: left - 8, top: top - 8, right: left + width + 8, bottom: bottom + 8 })
  if (!anchor) return false
  popup.style.maxWidth = `min(var(--popup-width, 320px), ${width}px)`
  const box = popup.getBoundingClientRect()
  const above = anchor.top - box.height - 8
  const below = anchor.bottom + 8
  const openBelow = above < top || (popup.dataset.placement === 'below' && below + box.height <= bottom)
  popup.style.left = `${Math.max(left, Math.min(anchor.left + (anchor.width - box.width) / 2, left + width - box.width))}px`
  popup.style.top = `${Math.max(top, Math.min(openBelow ? below : above, bottom - box.height))}px`
  return true
}

// The parent is the existing hover/focus target. The browser's top layer escapes scrolling cards.
function bindPopup(popup: HTMLSpanElement | null) {
  if (!popup?.parentElement) return
  const trigger = popup.parentElement
  let active = false
  let pointerType = ''
  let wasOpen = false
  const show = (visible: boolean) => {
    if (visible === !popup.hidden) return
    popup.hidden = !visible
    if (visible) popup.showPopover?.()
    else popup.hidePopover?.()
  }
  // While the trigger is scrolled out of view the popup hides, but stays active so it returns when scrolled back.
  const update = () => {
    show(true)
    if (!positionPopup(popup, trigger)) show(false)
  }
  const listeners: [EventTarget | null, string, EventListener, boolean?][] = [
    [window, 'scroll', update, true],
    [window, 'resize', update],
    [window.visualViewport, 'resize', update],
    [window.visualViewport, 'scroll', update],
    [document, 'keydown', (event) => { if ((event as KeyboardEvent).key === 'Escape') close() }],
    // A tap elsewhere closes it even when the trigger cannot take focus.
    [document, 'pointerdown', (event) => { if (!trigger.contains(event.target as Node)) close() }]
  ]
  const close = () => {
    if (!active) return
    active = false
    show(false)
    listeners.forEach(([target, type, listener, capture]) => target?.removeEventListener(type, listener, capture))
  }
  const open = () => {
    if (active) return
    active = true
    update()
    listeners.forEach(([target, type, listener, capture]) => target?.addEventListener(type, listener, capture))
  }
  // Only a real mouse or trackpad opens on hover: opening on a touch tap makes iOS hold back the tap's click.
  const hover = (event: PointerEvent) => {
    if (event.pointerType === 'mouse') open()
  }
  const press = (event: PointerEvent) => {
    pointerType = event.pointerType
    wasOpen = active
  }
  // A tap toggles it, so triggers that never take focus (an icon inside a button, a button on iOS) still open it.
  // It checks the state from before the tap, as focusing the trigger during the tap may already have opened it.
  const tap = () => {
    if (pointerType && pointerType !== 'mouse') {
      if (wasOpen) close()
      else open()
    }
  }
  const leave = () => {
    if (!trigger.matches(':hover, :focus-within')) close()
  }
  trigger.addEventListener('pointerenter', hover)
  trigger.addEventListener('pointerdown', press)
  trigger.addEventListener('click', tap)
  trigger.addEventListener('mouseleave', leave)
  trigger.addEventListener('focusin', open)
  trigger.addEventListener('focusout', leave)
  return () => {
    close()
    trigger.removeEventListener('pointerenter', hover)
    trigger.removeEventListener('pointerdown', press)
    trigger.removeEventListener('click', tap)
    trigger.removeEventListener('mouseleave', leave)
    trigger.removeEventListener('focusin', open)
    trigger.removeEventListener('focusout', leave)
  }
}

export default function Popup({ children, placement = 'below', className = '', id }: {
  children: ReactNode
  id?: string
  placement?: 'above' | 'below'
  className?: string
}) {
  return <span ref={bindPopup} id={id} hidden popover="manual" role="tooltip" className={`popup ${className}`} data-placement={placement}>{children}</span>
}
