import { memo, useEffect, useRef, useState } from 'react'

import type { ChatBusy, ChatRetry } from '../hooks/useChat'
import { formatElapsed, isThinking, renderChatMarkdown, sourceLink, type ChatEntry } from '../utils/chat'

const APPROVALS = { pending: '', approved: '✓ approved', rejected: '✗ rejected', unanswered: '⚠ never answered' }
const json = (value: unknown) => JSON.stringify(value ?? {}, null, 2)

/** The wait for the model, with the time so far and any retry. */
function Thinking({ startedAt, retry }: { startedAt: number, retry: ChatRetry | null }) {
  const [now, setNow] = useState(startedAt)
  useEffect(() => {
    // oxlint-disable-next-line react/set-state-in-effect -- show the time already gone at once
    setNow(Date.now())
    const timer = window.setInterval(() => setNow(Date.now()), 1000)
    return () => window.clearInterval(timer)
  }, [startedAt])
  const wait = retry ? Math.ceil((retry.until - now) / 1000) : 0
  return (
    <div className="chat-entry chat-thinking">
      Thinking<i aria-hidden="true" /> <span aria-hidden="true">{formatElapsed(now - startedAt)}</span>
      {retry && wait > 0 && <small>{retry.reason}. Trying again in {wait}s ({retry.attempt} of {retry.of})…</small>}
    </div>
  )
}

const Entry = memo(function Entry({ entry, active, onAnswer }: { entry: ChatEntry, active: boolean, onAnswer: (id: string, approve: boolean) => Promise<boolean> }) {
  const [answering, setAnswering] = useState(false)
  if (entry.kind === 'user') return <div className="chat-entry chat-user"><span className="visually-hidden">You: </span>{entry.text}</div>
  if (entry.kind === 'assistant') {
    return (
      <div className="chat-entry chat-assistant">
        {/* renderChatMarkdown lets no HTML, images or unsafe links through */}
        <div className="chat-markdown" dangerouslySetInnerHTML={{ __html: renderChatMarkdown(entry.text) }} />
        {Boolean(entry.sources?.length) && <div className="chat-sources"><strong>Sources</strong><ul>{entry.sources?.map((source, index) => {
          const link = sourceLink(source)
          const title = source.title || source.url || 'Untitled'
          return <li key={index}>{link ? <a href={link} target="_blank" rel="noopener noreferrer">{title}</a> : title}</li>
        })}</ul></div>}
      </div>
    )
  }
  if (entry.kind === 'error') {
    return <div className="chat-entry chat-error" role="alert">{entry.text}{entry.detail && <details><summary>Details</summary><pre>{entry.detail}</pre></details>}</div>
  }
  if (entry.kind === 'tool') {
    // A restart can cut a call off, leaving it with no result
    const lost = entry.status === 'running' && !active
    const label = lost ? 'no result' : entry.status === 'running' ? 'running' : entry.status === 'ok' ? 'done' : 'failed'
    return (
      <details className="chat-tool">
        <summary><span className={`chat-tool-status is-${lost ? 'error' : entry.status}`}><span aria-hidden="true">{lost || entry.status === 'error' ? '✗' : entry.status === 'ok' ? '✓' : '…'}</span><span className="visually-hidden">{label}</span></span> Used <code>{entry.name}</code>{entry.approval && <b className={`chat-approval is-${entry.approval}`}>{APPROVALS[entry.approval]}</b>}</summary>
        <h3>Request</h3><pre>{json(entry.args)}</pre>
        <h3>Result{entry.elapsed ? ` (${entry.elapsed}s)` : ''}</h3><pre>{lost ? 'No result was recorded.' : entry.status === 'running' ? 'Running…' : entry.preview}</pre>
      </details>
    )
  }
  if (entry.status !== 'pending') {
    // An approved change shows on the tool call that made it
    if (entry.status === 'approved') return null
    return <details className="chat-tool"><summary>{entry.status === 'rejected' ? 'You rejected' : 'Predbat restarted before you answered'} <code>{entry.name}</code></summary><pre>{json(entry.args)}</pre></details>
  }
  async function answer(approve: boolean) {
    setAnswering(true)
    if (!await onAnswer(entry.kind === 'approval' ? entry.id : '', approve)) setAnswering(false)
  }
  return (
    <div className="chat-entry chat-confirm" role="group" aria-label={`Approve ${entry.name}?`}>
      <strong>Allow the model to run <code>{entry.name}</code>?</strong>
      <pre>{json(entry.args)}</pre>
      <div><button type="button" className="chat-button is-primary" disabled={answering} onClick={() => void answer(true)}>Approve</button><button type="button" className="chat-button" disabled={answering} onClick={() => void answer(false)}>Reject</button></div>
    </div>
  )
})

type ChatTranscriptProps = {
  entries: ChatEntry[]
  /** The reply being written in this conversation. */
  busy: ChatBusy | null
  retry: ChatRetry | null
  onAnswer: (id: string, approve: boolean) => Promise<boolean>
}

/** A conversation, kept at the newest message unless the reader has scrolled up. */
export default function ChatTranscript({ entries, busy, retry, onAnswer }: ChatTranscriptProps) {
  const ref = useRef<HTMLDivElement>(null)
  const followRef = useRef(true)
  const thinking = busy !== null && isThinking(entries)

  useEffect(() => {
    if (!entries.length || entries.at(-1)?.kind === 'user') followRef.current = true
    if (ref.current && followRef.current) ref.current.scrollTop = ref.current.scrollHeight
  }, [entries, thinking])

  return (
    <div className="chat-transcript" ref={ref} role="log" aria-label="Conversation" aria-busy={busy !== null} tabIndex={0} onScroll={({ currentTarget: box }) => { followRef.current = box.scrollHeight - box.scrollTop - box.clientHeight < 60 }}>
      {!entries.length && !busy && <p className="chat-empty">Ask about your plan, your battery, your rates or your settings.</p>}
      {/* An approval keeps whether it was answered, so another card must never take its place */}
      {entries.map((entry, index) => <Entry key={entry.kind === 'approval' ? entry.id : index} entry={entry} active={busy !== null} onAnswer={onAnswer} />)}
      {thinking && <Thinking startedAt={busy.startedAt} retry={retry} />}
    </div>
  )
}
