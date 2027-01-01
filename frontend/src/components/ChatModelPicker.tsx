import { useState } from 'react'

import { filterModels, modelPrice, type ChatModel } from '../utils/chat'
import Modal from './Modal'

const FREE_ONLY_KEY = 'predbatChatFreeOnly'
const MAX_RESULTS = 60

function readFreeOnly() {
  try { return localStorage.getItem(FREE_ONLY_KEY) !== '0' } catch { return true }
}

type ChatModelPickerProps = {
  models: ChatModel[]
  current: string
  defaultModel: string
  onChoose: (id: string) => void
  onClose: () => void
}

/** Search the provider's models. A catalogue can hold hundreds, too many for a drop-down. */
export default function ChatModelPicker({ models, current, defaultModel, onChoose, onClose }: ChatModelPickerProps) {
  const [search, setSearch] = useState('')
  const [freeOnly, setFreeOnly] = useState(readFreeOnly)
  const found = filterModels(models, search, freeOnly, current)
  const hidden = freeOnly ? filterModels(models, search, false, current).length - found.length : 0
  const choose = (id: string) => { onChoose(id); onClose() }

  function changeFreeOnly(only: boolean) {
    setFreeOnly(only)
    try { localStorage.setItem(FREE_ONLY_KEY, only ? '1' : '0') } catch { /* it just isn't remembered */ }
  }

  return (
    <Modal title="Choose a model" onClose={onClose}>
      <div className="chat-models">
        <input type="search" autoFocus autoComplete="off" spellCheck={false} data-1p-ignore data-lpignore="true" data-bwignore value={search} placeholder="Search models…" aria-label="Search models" onChange={(event) => setSearch(event.target.value)} />
        <label className="chat-check"><input type="checkbox" checked={freeOnly} onChange={(event) => changeFreeOnly(event.target.checked)} /> Show only free models</label>
        <ul>
          {defaultModel && !search && <li><button type="button" onClick={() => choose('')}><span>Default ({defaultModel})</span></button></li>}
          {found.slice(0, MAX_RESULTS).map((model) => (
            <li key={model.id}><button type="button" aria-pressed={model.id === current} onClick={() => choose(model.id)}>
              <span>{model.name || model.id}</span>
              <small>{[modelPrice(model), model.context_length && `${Math.round(model.context_length / 1000)}k context`].filter(Boolean).join(' · ')}</small>
            </button></li>
          ))}
        </ul>
        <p role="status">{found.length > MAX_RESULTS ? `Showing ${MAX_RESULTS} of ${found.length}. Type more to narrow the list.`
          : found.length ? 'Prices are US dollars for each million tokens, in and out.'
            : 'No model matches.'}{hidden > 0 && ` ${hidden} more cost money. Untick “Show only free models” to see them.`}</p>
      </div>
    </Modal>
  )
}
