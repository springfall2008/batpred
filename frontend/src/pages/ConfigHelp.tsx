import { useId, useLayoutEffect, useRef, useState } from 'react'
import { createPortal } from 'react-dom'

import { FontAwesomeIcon } from '@fortawesome/react-fontawesome'
import { faCircleInfo } from '@fortawesome/free-solid-svg-icons'

type Bounds = Pick<DOMRect, 'left' | 'top' | 'right' | 'bottom'>

const viewportPadding = 8

/** Prefer opening above the trigger, with the larger side available for long help text. */
function helpPlacement(anchor: Bounds, viewport: Bounds, width: number, height: number) {
  const upperEdge = Math.min(anchor.top, viewport.bottom - viewportPadding)
  const lowerEdge = Math.max(anchor.bottom, viewport.top + viewportPadding)
  const above = upperEdge - viewport.top - viewportPadding
  const below = viewport.bottom - lowerEdge - viewportPadding
  const openAbove = height <= above || above >= below
  const maxHeight = Math.max(0, openAbove ? above : below)
  return {
    left: Math.max(viewport.left + viewportPadding, Math.min(anchor.left, viewport.right - viewportPadding - width)),
    top: openAbove ? upperEdge - Math.min(height, maxHeight) : lowerEdge,
    maxHeight,
  }
}

export default function ConfigHelp({ label, description }: { label: string, description: string }) {
  const id = useId()
  const trigger = useRef<HTMLButtonElement>(null)
  const tooltip = useRef<HTMLDivElement>(null)
  const [mode, setMode] = useState<'hover' | 'focus' | 'pinned' | null>(null)
  const open = mode !== null

  useLayoutEffect(() => {
    const button = trigger.current
    const popup = tooltip.current
    if (!open || !button || !popup) return

    const table = button.closest('.config-table-wrap')
    const visual = window.visualViewport
    function position(button: HTMLButtonElement, popup: HTMLDivElement) {
      const left = visual?.offsetLeft ?? 0
      const top = visual?.offsetTop ?? 0
      const width = visual?.width ?? document.documentElement.clientWidth
      const height = visual?.height ?? document.documentElement.clientHeight
      const viewport = { left, top, right: left + width, bottom: top + height }
      const anchor = button.getBoundingClientRect()
      const clip = table?.getBoundingClientRect() ?? viewport
      const visible = anchor.right > Math.max(left, clip.left) && anchor.left < Math.min(viewport.right, clip.right)
        && anchor.bottom > Math.max(top, clip.top) && anchor.top < Math.min(viewport.bottom, clip.bottom)
      if (!visible) {
        popup.style.visibility = 'hidden'
        return false
      }

      popup.style.setProperty('--config-help-viewport-width', `${Math.max(0, width - 2 * viewportPadding)}px`)
      const placement = helpPlacement(anchor, viewport, popup.offsetWidth, popup.scrollHeight)
      popup.style.left = `${placement.left}px`
      popup.style.top = `${placement.top}px`
      popup.style.maxHeight = `${placement.maxHeight}px`
      popup.style.visibility = 'visible'
      return true
    }

    position(button, popup)
    const reposition = (event: Event) => {
      if (event.target !== popup && !position(button, popup)) setMode(null)
    }
    const dismissOutside = (event: PointerEvent) => {
      if (event.target instanceof Node && !button.contains(event.target) && !popup.contains(event.target)) setMode(null)
    }
    const dismissOnEscape = (event: KeyboardEvent) => {
      if (event.key === 'Escape') setMode(null)
    }
    window.addEventListener('scroll', reposition, true)
    window.addEventListener('resize', reposition)
    visual?.addEventListener('scroll', reposition)
    visual?.addEventListener('resize', reposition)
    document.addEventListener('pointerdown', dismissOutside)
    document.addEventListener('keydown', dismissOnEscape)
    return () => {
      window.removeEventListener('scroll', reposition, true)
      window.removeEventListener('resize', reposition)
      visual?.removeEventListener('scroll', reposition)
      visual?.removeEventListener('resize', reposition)
      document.removeEventListener('pointerdown', dismissOutside)
      document.removeEventListener('keydown', dismissOnEscape)
    }
  }, [open, description])

  return (
    <span
      onPointerEnter={(event) => event.pointerType === 'mouse' && setMode((current) => current ?? 'hover')}
      onPointerLeave={() => setMode((current) => current === 'hover' ? null : current)}
    >
      <button
        ref={trigger}
        type="button"
        className="config-help"
        aria-label={`Help for ${label}`}
        aria-describedby={id}
        onFocus={(event) => event.currentTarget.matches(':focus-visible') && setMode('focus')}
        onBlur={() => setMode(null)}
        onClick={() => setMode((current) => current === 'pinned' ? null : 'pinned')}
      >
        <FontAwesomeIcon icon={faCircleInfo} />
      </button>
      {open ? createPortal(
        <div ref={tooltip} id={id} role="tooltip" className="config-help-tooltip">{description}</div>,
        document.body
      ) : <span id={id} hidden>{description}</span>}
    </span>
  )
}
