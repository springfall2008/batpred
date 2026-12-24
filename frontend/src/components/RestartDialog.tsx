import { useState } from 'react'

import Modal from './Modal'
import { requestRestart } from '../utils/restart'

type RestartDialogProps = {
  onClose: () => void
}

/** Confirmation pop-up for restarting Predbat, shared by the System menu and the Debug panel. */
export default function RestartDialog({ onClose }: RestartDialogProps) {
  const [restarting, setRestarting] = useState(false)
  const [message, setMessage] = useState<string | null>(null)
  const [failed, setFailed] = useState(false)
  const done = message !== null && !failed

  async function restart() {
    setRestarting(true)
    setMessage(null)
    setFailed(false)
    try {
      setMessage(await requestRestart())
    } catch (error) {
      setFailed(true)
      setMessage(error instanceof Error ? `Restart failed: ${error.message}` : 'Restart failed.')
    } finally {
      setRestarting(false)
    }
  }

  const footer = done ? (
    <button type="button" className="is-primary" onClick={onClose}>Close</button>
  ) : (
    <>
      <button type="button" onClick={onClose} disabled={restarting}>Cancel</button>
      <button type="button" className="is-primary" onClick={restart} disabled={restarting}>{restarting ? 'Restarting…' : 'Restart'}</button>
    </>
  )

  return (
    <Modal title="Restart Predbat" onClose={onClose} footer={footer}>
      {message ? (
        <p role={failed ? 'alert' : 'status'}>{message}</p>
      ) : (
        <p>Are you sure you want to restart Predbat? The plan will be recalculated once it is running again.</p>
      )}
    </Modal>
  )
}
