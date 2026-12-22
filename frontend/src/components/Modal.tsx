import { useLayoutEffect, useRef, type KeyboardEvent, type ReactNode } from 'react'

import { FontAwesomeIcon } from '@fortawesome/react-fontawesome'
import { faXmark } from '@fortawesome/free-solid-svg-icons'

import './Modal.css'

type ModalProps = {
  title: string
  onClose: () => void
  children: ReactNode
  footer?: ReactNode
  wide?: boolean
}

/** The open dialogs, lowest first. */
const stack: HTMLDialogElement[] = []

/** A dialog over the page: closes on Escape, on the close button and on a click outside it. */
export default function Modal({ title, onClose, children, footer, wide = false }: ModalProps) {
  const ref = useRef<HTMLDialogElement>(null)

  // showModal() keeps keyboard focus inside, and close() gives it back to the control that opened the dialog.
  // A layout effect, so close() still runs while the dialog is in the document.
  useLayoutEffect(() => {
    const dialog = ref.current
    if (!dialog) return
    dialog.showModal()
    dialog.focus()
    stack.push(dialog)
    return () => {
      stack.splice(stack.indexOf(dialog), 1)
      dialog.close()
    }
  }, [])

  // Escape is handled here, not left to the browser: an owner may refuse to close, and the browser would hide the dialog anyway.
  function onKeyDown(event: KeyboardEvent) {
    if (event.key !== 'Escape') return
    event.preventDefault()
    onClose()
  }

  // After several refusals in a row (Android's Back button) the browser closes the dialog itself. The owner still has it
  // open, so show it again, putting back any others that were above it.
  function onNativeClose() {
    if (!ref.current || ref.current.open) return
    for (const dialog of [...stack].reverse()) dialog.close()
    for (const dialog of stack) {
      dialog.showModal()
      dialog.focus()
    }
  }

  return (
    <dialog
      className={`modal-dialog${wide ? ' is-wide' : ''}`}
      aria-label={title}
      tabIndex={-1}
      ref={ref}
      onKeyDown={onKeyDown}
      onCancel={(event) => { if (event.target === event.currentTarget) { event.preventDefault(); onClose() } }}
      onClose={onNativeClose}
      onMouseDown={(event) => { if (event.target === event.currentTarget) onClose() }}
    >
      <div className="modal-content">
        <header className="modal-header">
          <h2>{title}</h2>
          <button type="button" className="modal-close" onClick={onClose} aria-label="Close"><FontAwesomeIcon icon={faXmark} /></button>
        </header>
        <div className="modal-body">{children}</div>
        {footer && <footer className="modal-footer">{footer}</footer>}
      </div>
    </dialog>
  )
}
