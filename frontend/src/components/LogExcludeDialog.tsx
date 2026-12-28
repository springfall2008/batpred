import { useState } from 'react'

import Modal from './Modal'

type LogExcludeDialogProps = {
  value: string
  onSave: (value: string) => void
  onClose: () => void
}

/** Edit the phrases that hide log entries. */
export default function LogExcludeDialog({ value, onSave, onClose }: LogExcludeDialogProps) {
  const [text, setText] = useState(value)

  return (
    <Modal
      title="Exclude from the log"
      onClose={onClose}
      footer={
        <>
          <button type="button" onClick={onClose}>Cancel</button>
          <button type="button" className="is-primary" onClick={() => { onSave(text); onClose() }}>Save</button>
        </>
      }
    >
      <div className="log-exclude">
        <label htmlFor="log-exclude-text">Hide entries containing any of these, one per line</label>
        <textarea
          id="log-exclude-text"
          rows={6}
          maxLength={2000}
          autoComplete="off"
          autoCapitalize="none"
          spellCheck={false}
          placeholder="charge rate grid"
          aria-describedby="log-exclude-help"
          value={text}
          onChange={(event) => setText(event.target.value)}
        />
        <p id="log-exclude-help">
          Capital letters don&rsquo;t matter. This works together with the level buttons and the search, and also hides errors that match. It is saved in this browser only, and the downloaded log still has every entry.
        </p>
      </div>
    </Modal>
  )
}
