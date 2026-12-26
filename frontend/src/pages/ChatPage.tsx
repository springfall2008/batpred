import { useCallback, useEffect, useId, useRef, useState, type FormEvent } from 'react'
import { FontAwesomeIcon } from '@fortawesome/react-fontawesome'
import { faBars, faGear, faPen, faPlus, faTrash } from '@fortawesome/free-solid-svg-icons'

import ChatModelPicker from '../components/ChatModelPicker'
import ChatSettings from '../components/ChatSettings'
import ChatTranscript from '../components/ChatTranscript'
import ConfirmDialog from '../components/ConfirmDialog'
import Modal from '../components/Modal'
import { useChat } from '../hooks/useChat'
import { formatChatCost, relativeTime, type ChatConversation, type ChatModel, type ChatProviders } from '../utils/chat'
import { chatRequest, requestMessage } from '../utils/chatRequest'

import './ChatPage.css'

const PRIVACY_KEY = 'predbatChatPrivacyDismissed'
const NOTICE_MS = 25_000
const MINUTE_MS = 60_000

type ModelList = { models: ChatModel[], default_model?: string | null, selected_model?: string | null, catalogue_available: boolean, catalogue_error?: string | null }
type Dialog = { kind: 'settings' | 'model' } | { kind: 'rename' | 'delete', chat: ChatConversation }

const title = (chat?: { title?: string | null }) => chat?.title || 'New chat'
const count = (tokens: number) => tokens.toLocaleString()

function RenameDialog({ chat, onRename, onClose }: { chat: ChatConversation, onRename: (title: string) => void, onClose: () => void }) {
  const id = useId()
  const [name, setName] = useState(title(chat))
  const submit = (event: FormEvent) => { event.preventDefault(); if (!name.trim()) return; onRename(name.trim()); onClose() }
  return (
    <Modal title="Rename chat" onClose={onClose} footer={<><button type="button" onClick={onClose}>Cancel</button><button type="submit" className="is-primary" form={id} disabled={!name.trim()}>Rename</button></>}>
      <form id={id} className="chat-form" onSubmit={submit}><label>Name<input type="text" autoFocus autoComplete="off" value={name} onChange={(event) => setName(event.target.value)} /></label></form>
    </Modal>
  )
}

/** Ask a language model about Predbat, with its tools and your approval for any change. */
export default function ChatPage() {
  const [settings, setSettings] = useState<ChatProviders | null>(null)
  const [models, setModels] = useState<ModelList | null>(null)
  const [dialog, setDialog] = useState<Dialog | null>(null)
  const [notice, setNotice] = useState('')
  const [draft, setDraft] = useState('')
  const [sending, setSending] = useState(false)
  const [listOpen, setListOpen] = useState(false)
  const [now, setNow] = useState(() => Date.now())
  const [privacy, setPrivacy] = useState(() => { try { return localStorage.getItem(PRIVACY_KEY) !== '1' } catch { return true } })
  const inputRef = useRef<HTMLTextAreaElement>(null)

  const loadProvider = useCallback(async () => {
    // Each is shown as it arrives; asking an endpoint for its models can be slow
    await Promise.allSettled([
      chatRequest<ChatProviders>('providers').then(setSettings),
      chatRequest<ModelList>('models').then(setModels)
    ])
  }, [])
  useEffect(() => {
    // oxlint-disable-next-line react/set-state-in-effect -- initial API load
    void loadProvider()
  }, [loadProvider])

  const chat = useChat(loadProvider)
  const current = chat.conversations.find(({ id }) => id === chat.conversation)
  const here = chat.busy !== null && chat.busy.conversation === chat.conversation
  const locked = chat.busy !== null || sending

  useEffect(() => {
    const timer = window.setInterval(() => setNow(Date.now()), MINUTE_MS)
    return () => window.clearInterval(timer)
  }, [])

  useEffect(() => {
    if (!notice) return
    const timer = window.setTimeout(() => setNotice(''), NOTICE_MS)
    return () => window.clearTimeout(timer)
  }, [notice])

  // A model only means something to the provider that serves it, so one this provider doesn't list is not used
  const offered = (id?: string | null) => id && (!models?.catalogue_available || models.models.some((entry) => entry.id === id)) ? id : ''
  const model = offered(chat.model) || offered(models?.selected_model) || models?.default_model || ''
  const modelEntry = models?.models.find(({ id }) => id === model)

  async function send() {
    const text = draft.trim()
    if (!text || locked) return
    setDraft('')
    setSending(true)
    inputRef.current?.focus()
    // The message comes back if Predbat didn't take it, before anything typed since
    if (!await chat.send(text)) setDraft((typed) => typed ? `${text}\n${typed}` : text)
    setSending(false)
  }

  async function chooseModel(id: string) {
    // Predbat remembers the choice for new chats too; Default forgets it
    if (await chat.chooseModel(id)) setModels((list) => list && { ...list, selected_model: id || null })
  }

  async function chooseProvider(name: string) {
    try {
      await chatRequest('provider', { name })
      setModels(null)
      await loadProvider()
    } catch (reason) {
      setNotice(`Unable to switch provider: ${requestMessage(reason)}`)
    }
  }

  const openChat = (id: string) => { setListOpen(false); void chat.open(id) }

  if (chat.running === false && !chat.conversations.length) {
    return (
      <section className="chat-page"><div className="chat-stopped">
        <h1>Chat is not running</h1>
        <p>If Predbat has only just started, wait a moment. Chat is one of the last parts to start, and this page will open it when it is ready.</p>
        <p>Otherwise, see the <a href="./log">log</a> for why it did not start, and <a href="./components">Components</a> for its health.</p>
      </div></section>
    )
  }

  const { usage } = chat
  return (
    <section className="chat-page">
      <aside className={`chat-list ${listOpen ? 'is-open' : ''}`} id="chat-list" aria-label="Chats">
        <button type="button" className="chat-button is-primary" onClick={() => { setListOpen(false); void chat.create() }}><FontAwesomeIcon icon={faPlus} /> New chat</button>
        <ul>{chat.conversations.map((entry) => (
          <li key={entry.id} className={entry.id === chat.conversation ? 'is-current' : ''}>
            <button type="button" aria-current={entry.id === chat.conversation || undefined} onClick={() => openChat(entry.id)}>
              <strong>{title(entry)}</strong>
              <small>{relativeTime(entry.updated, now)} · {formatChatCost(entry.cost)}{entry.pending_confirm && <b className="chat-badge">needs approval</b>}</small>
            </button>
            <button type="button" className="chat-icon" aria-label={`Rename ${title(entry)}`} onClick={() => setDialog({ kind: 'rename', chat: entry })}><FontAwesomeIcon icon={faPen} /></button>
            <button type="button" className="chat-icon" aria-label={`Delete ${title(entry)}`} onClick={() => setDialog({ kind: 'delete', chat: entry })}><FontAwesomeIcon icon={faTrash} /></button>
          </li>
        ))}</ul>
        {!chat.conversations.length && <p>No chats yet.</p>}
      </aside>

      <div className="chat-main">
        <header>
          <button type="button" className="chat-button chat-list-toggle" aria-expanded={listOpen} aria-controls="chat-list" onClick={() => { setListOpen(!listOpen); void chat.refresh() }}><FontAwesomeIcon icon={faBars} /> Chats</button>
          <h1>{title(current)}</h1>
          <button type="button" className="chat-button" disabled={!settings} onClick={() => setDialog({ kind: 'settings' })}><FontAwesomeIcon icon={faGear} /> Settings</button>
        </header>

        {settings && !settings.ready && <p className="chat-notice">No AI provider is set up yet, so Chat can’t answer. <button type="button" className="chat-button" onClick={() => setDialog({ kind: 'settings' })}>Open settings</button></p>}
        {privacy && <p className="chat-notice"><span>What the model looks up, including log lines and settings, is sent to your AI provider and to whoever runs the model.</span> <button type="button" className="chat-button" onClick={() => { setPrivacy(false); try { localStorage.setItem(PRIVACY_KEY, '1') } catch { /* it just shows again */ } }}>Dismiss</button></p>}
        {chat.busy && !here && <p className="chat-notice" role="status"><span>Replying in “{title(chat.busy)}”.</span> <button type="button" className="chat-button" onClick={() => chat.busy && openChat(chat.busy.conversation)}>Switch to it</button></p>}
        {notice && <p className="chat-notice" role="status">{notice}</p>}
        {chat.error && <p className="chat-notice is-error" role="alert">{chat.error}</p>}

        <ChatTranscript key={chat.conversation} entries={chat.entries} busy={here ? chat.busy : null} retry={chat.retry} onAnswer={chat.answer} />

        <form className="chat-composer" onSubmit={(event) => { event.preventDefault(); void send() }}>
          <textarea ref={inputRef} rows={2} aria-label="Message" placeholder={chat.busy ? 'Wait for the reply to finish…' : 'Ask Predbat…'} title="Enter sends. Shift and Enter starts a new line." value={draft} onChange={(event) => setDraft(event.target.value)} onKeyDown={(event) => {
            // Enter also picks a word in an input method, which must not send
            if (event.key !== 'Enter' || event.shiftKey || event.nativeEvent.isComposing) return
            event.preventDefault()
            void send()
          }} />
          {chat.busy ? <button type="button" className="chat-button" title="Stops after the current step" onClick={() => void chat.stop()}>Stop</button>
            : <button type="submit" className="chat-button is-primary" disabled={!draft.trim() || locked}>Send</button>}
        </form>

        <footer>
          {Boolean(settings?.providers.length) && <label>Provider<select value={settings?.providers.find(({ active }) => active)?.name ?? ''} onChange={(event) => void chooseProvider(event.target.value)}>{settings?.providers.map(({ name }) => <option key={name}>{name}</option>)}</select></label>}
          <button type="button" className="chat-button chat-model" disabled={!models} onClick={() => { setDialog({ kind: 'model' }); if (!models?.catalogue_available) void loadProvider() }}>{!models ? 'Loading models…' : modelEntry?.name || model || 'Choose a model'}</button>
          {chat.conversation && settings?.system_context && <label className="chat-check"><input type="checkbox" checked={chat.systemContext} onChange={(event) => { void chat.chooseSystemContext(event.target.checked); setNotice('This applies from your next message.') }} /> System context</label>}
          <span className="chat-usage">
            {usage.turn && <span>Last reply: {count(usage.turn.prompt_tokens ?? 0)} in, {count(usage.turn.completion_tokens ?? 0)} out, {formatChatCost(usage.turn.cost)}{usage.turn.cached_tokens ? ` (${count(usage.turn.cached_tokens)} cached)` : ''}</span>}
            {usage.contextTokens > 0 && <span>Context: {count(usage.contextTokens)}{modelEntry?.context_length ? ` of ${count(modelEntry.context_length)}` : ''}</span>}
            <span>Chat total: {formatChatCost(usage.cost)}{usage.cached ? ` (${count(usage.cached)} cached)` : ''}</span>
          </span>
          {models && !models.catalogue_available && <small>{models.catalogue_error || 'The list of models is unavailable.'}</small>}
        </footer>
      </div>

      {dialog?.kind === 'settings' && settings && <ChatSettings settings={settings} onClose={() => setDialog(null)} onSaved={() => { setDialog(null); setNotice('Saved to apps.yaml. Predbat is restarting, and this page will reconnect on its own.'); void loadProvider() }} />}
      {dialog?.kind === 'model' && models && <ChatModelPicker models={models.models} current={model} defaultModel={models.default_model ?? ''} onChoose={(id) => void chooseModel(id)} onClose={() => setDialog(null)} />}
      {dialog?.kind === 'rename' && <RenameDialog chat={dialog.chat} onRename={(name) => void chat.rename(dialog.chat.id, name)} onClose={() => setDialog(null)} />}
      {dialog?.kind === 'delete' && <ConfirmDialog title="Delete chat" confirmLabel="Delete" onConfirm={() => void chat.remove(dialog.chat.id)} onClose={() => setDialog(null)}><p>Delete “{title(dialog.chat)}”?</p></ConfirmDialog>}
    </section>
  )
}
