import { useEffect, useState } from 'react'
import { FontAwesomeIcon } from '@fortawesome/react-fontawesome'
import { faRotate } from '@fortawesome/free-solid-svg-icons'

/** How long the note stays, which covers Predbat reading the inverter and the next power flow poll. */
const REQUESTED_MS = 20_000

/** Ask Predbat to read the inverter now rather than at its next scheduled read. The new readings arrive with the normal polling. */
export default function InverterRefresh() {
  const [state, setState] = useState<'idle' | 'sending' | 'requested'>('idle')
  const [error, setError] = useState('')

  useEffect(() => {
    if (state !== 'requested') return
    const timer = window.setTimeout(() => setState('idle'), REQUESTED_MS)
    return () => window.clearTimeout(timer)
  }, [state])

  async function refresh() {
    setState('sending')
    setError('')
    try {
      const response = await fetch('../inverter_refresh', { method: 'POST' })
      const result = await response.json().catch(() => null) as { success?: boolean; message?: string } | null
      if (!response.ok || !result?.success) throw new Error(result?.message || `HTTP ${response.status}`)
      setState('requested')
    } catch (reason) {
      setState('idle')
      setError(reason instanceof Error ? reason.message : 'Unknown error')
    }
  }

  return (
    <div className="inverter-refresh">
      <span role="status" className={error ? 'is-error' : undefined}>
        {error ? `Unable to refresh: ${error}` : state === 'requested' ? 'Refresh requested. New readings will appear shortly.' : ''}
      </span>
      <button type="button" disabled={state !== 'idle'} onClick={() => void refresh()} title="Read the inverter now instead of waiting for the next scheduled read">
        <FontAwesomeIcon icon={faRotate} aria-hidden="true" />
        Refresh
      </button>
    </div>
  )
}
