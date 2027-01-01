import type { ReactNode } from 'react'

import Modal from './Modal'

type ConfirmDialogProps = {
  title: string
  confirmLabel: string
  onConfirm: () => void
  onClose: () => void
  children: ReactNode
}

/** Ask before an action. Used instead of window.confirm(), which some WebViews suppress so it always returns false. */
export default function ConfirmDialog({ title, confirmLabel, onConfirm, onClose, children }: ConfirmDialogProps) {
  return (
    <Modal
      title={title}
      onClose={onClose}
      footer={
        <>
          <button type="button" onClick={onClose}>Cancel</button>
          <button type="button" className="is-primary" onClick={() => { onClose(); onConfirm() }}>{confirmLabel}</button>
        </>
      }
    >
      {children}
    </Modal>
  )
}
