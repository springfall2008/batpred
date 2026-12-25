import { useCallback, useEffect, useRef, useState } from 'react'

import { applyChatEvent, chatEntries, type ChatActive, type ChatConversation, type ChatEntry, type ChatEventData, type ChatHistory } from '../utils/chat'
import { ChatRequestError, chatRequest, requestMessage } from '../utils/chatRequest'

const STORED_CONVERSATION = 'predbatChatConversation'
const RECONNECT_MS = 1000
const RETRY_LOAD_MS = 4000
const TRANSCRIPT_EVENTS = ['user', 'delta', 'assistant', 'tool_start', 'tool_end', 'retry', 'confirm', 'confirm_result', 'done']

export type ChatBusy = { conversation: string, title: string, turn: string, startedAt: number }
export type ChatRetry = { reason: string, attempt: number, of: number, until: number }
export type ChatUsage = { turn?: ChatEventData, cost: number, cached: number, contextTokens: number }

const NO_USAGE: ChatUsage = { cost: 0, cached: 0, contextTokens: 0 }

// Storage can be blocked; the chat then just isn't remembered
function readConversation() {
  try { return localStorage.getItem(STORED_CONVERSATION) } catch { return null }
}
function rememberConversation(id: string | null) {
  try {
    if (id) localStorage.setItem(STORED_CONVERSATION, id)
    else localStorage.removeItem(STORED_CONVERSATION)
  } catch { /* see above */ }
}

/** Follow one conversation live, and send to it. `onReconnect` runs when a lost connection is back, usually after a restart. */
export function useChat(onReconnect: () => void) {
  const [conversation, setConversation] = useState<string | null>(null)
  const [conversations, setConversations] = useState<ChatConversation[]>([])
  const [entries, setEntries] = useState<ChatEntry[]>([])
  const [busy, setBusy] = useState<ChatBusy | null>(null)
  const [retry, setRetry] = useState<ChatRetry | null>(null)
  const [usage, setUsage] = useState<ChatUsage>(NO_USAGE)
  const [model, setModel] = useState<string | null>(null)
  const [systemContext, setSystemContext] = useState(true)
  const [running, setRunning] = useState<boolean | null>(null)
  const [error, setError] = useState('')

  const conversationRef = useRef<string | null>(null)
  const sourceRef = useRef<EventSource | null>(null)
  const cursorRef = useRef(0)
  const timerRef = useRef(0)
  /** Counts replies starting and ending, so a list asked for before one can't undo it. */
  const turnsRef = useRef(0)
  const onReconnectRef = useRef(onReconnect)
  useEffect(() => { onReconnectRef.current = onReconnect }, [onReconnect])

  /** Take Predbat's word on which reply is being written, if any. */
  const showActive = useCallback((active: ChatActive | null | undefined, startedAt?: number) => {
    setBusy((current) => !active?.conversation_id ? null : {
      conversation: active.conversation_id,
      title: active.title ?? '',
      turn: active.turn_id,
      startedAt: startedAt ?? (current?.turn === active.turn_id ? current.startedAt : Date.now())
    })
    if (!active?.conversation_id) setRetry(null)
  }, [])

  const refresh = useCallback(async () => {
    const turns = turnsRef.current
    try {
      const list = await chatRequest<{ conversations: ChatConversation[], active: ChatActive | null }>('conversations')
      setConversations(list.conversations)
      setRunning(true)
      if (turns === turnsRef.current) showActive(list.active)
    } catch (reason) {
      if (reason instanceof ChatRequestError && reason.notRunning) setRunning(false)
    }
  }, [showActive])

  const disconnect = useCallback(() => {
    window.clearTimeout(timerRef.current)
    sourceRef.current?.close()
    sourceRef.current = null
  }, [])

  /** Leave a conversation Predbat no longer has. A late reply can't close one opened since. */
  const forget = useCallback((id: string) => {
    if (conversationRef.current !== id) return false
    disconnect()
    conversationRef.current = null
    rememberConversation(null)
    setConversation(null)
    setEntries([])
    setUsage(NO_USAGE)
    setModel(null)
    return true
  }, [disconnect])

  const loadRef = useRef<(id: string) => Promise<void>>(async () => {})

  const connect = useCallback(function reopen(id: string, reconnecting = false) {
    disconnect()
    const source = new EventSource(`../chat/stream?conversation=${encodeURIComponent(id)}&cursor=${cursorRef.current}`)
    sourceRef.current = source
    let opened = false
    const on = (type: string, handle: (data: ChatEventData) => void) => source.addEventListener(type, (event: MessageEvent<string>) => {
      if (event.lastEventId) cursorRef.current = Number(event.lastEventId) || cursorRef.current
      handle(event.data ? JSON.parse(event.data) as ChatEventData : {})
    })
    source.addEventListener('open', () => {
      opened = true
      // An event sent while disconnected may be gone, so ask again what is running
      void refresh()
      if (reconnecting) onReconnectRef.current()
    })
    for (const type of TRANSCRIPT_EVENTS) on(type, (data) => {
      setEntries((current) => applyChatEvent(current, type, data))
      setRetry(type === 'retry' ? { reason: data.reason || 'Provider error', attempt: data.attempt ?? 0, of: data.of ?? 0, until: Date.now() + (data.delay ?? 0) * 1000 } : null)
      // The time spent waiting for an answer was not the model's
      if (type === 'confirm_result') setBusy((current) => current && { ...current, startedAt: Date.now() })
    })
    on('usage', (data) => setUsage({ turn: data, cost: data.conversation_cost ?? 0, cached: data.conversation_cached_tokens ?? 0, contextTokens: data.prompt_tokens ?? 0 }))
    on('title', ({ title = '' }) => {
      setConversations((current) => current.map((entry) => entry.id === id ? { ...entry, title } : entry))
      setBusy((current) => current?.conversation === id ? { ...current, title } : current)
    })
    on('busy', (data) => { turnsRef.current += 1; showActive(data as ChatActive) })
    on('idle', () => { turnsRef.current += 1; showActive(null); void refresh(); setEntries((current) => applyChatEvent(current, 'done', {})) })
    on('reload', () => void loadRef.current(id))
    source.addEventListener('error', (event) => {
      // One name for two things: a turn that failed, which carries data, and a lost connection, which doesn't
      const { data, lastEventId } = event as MessageEvent<string>
      if (typeof data === 'string') {
        if (lastEventId) cursorRef.current = Number(lastEventId) || cursorRef.current
        setEntries((current) => applyChatEvent(current, 'error', JSON.parse(data) as ChatEventData))
        return
      }
      if (sourceRef.current !== source) return
      // The browser would retry the address it opened, and so replay everything since; start again from the last event seen.
      disconnect()
      timerRef.current = window.setTimeout(() => { if (opened) reopen(id, true); else void loadRef.current(id) }, RECONNECT_MS)
    })
  }, [disconnect, refresh, showActive])

  const load = useCallback(async (id: string) => {
    disconnect()
    try {
      const history = await chatRequest<ChatHistory>(`history?conversation=${encodeURIComponent(id)}`)
      if (conversationRef.current !== id) return
      cursorRef.current = history.cursor ?? 0
      setEntries(chatEntries(history))
      setUsage({ cost: history.usage_total?.cost ?? 0, cached: history.usage_total?.cached_tokens ?? 0, contextTokens: history.last_prompt_tokens ?? 0 })
      setModel(history.model)
      setSystemContext(history.use_system_context)
      showActive(history.active, history.active?.conversation_id === id ? Date.now() - (history.active.elapsed_seconds ?? 0) * 1000 : undefined)
      setError('')
      connect(id)
    } catch (reason) {
      if (conversationRef.current !== id) return
      if (reason instanceof ChatRequestError && reason.unknownConversation) { forget(id); return }
      setError(`Unable to load this chat: ${requestMessage(reason)}. Trying again…`)
      timerRef.current = window.setTimeout(() => void loadRef.current(id), RETRY_LOAD_MS)
    }
  }, [connect, disconnect, forget, showActive])
  useEffect(() => { loadRef.current = load }, [load])

  const open = useCallback(async (id: string) => {
    conversationRef.current = id
    rememberConversation(id)
    setConversation(id)
    setEntries([])
    setUsage(NO_USAGE)
    setError('')
    await load(id)
  }, [load])

  useEffect(() => {
    const stored = readConversation()
    // oxlint-disable-next-line react/set-state-in-effect -- reopen the last chat
    void refresh()
    if (stored) void open(stored)
    return () => { conversationRef.current = null; disconnect() }
  }, [disconnect, open, refresh])

  // Chat is one of the last parts of Predbat to start, so keep looking
  useEffect(() => {
    if (running !== false) return
    const timer = window.setInterval(() => { void refresh(); onReconnectRef.current() }, RETRY_LOAD_MS)
    return () => window.clearInterval(timer)
  }, [refresh, running])

  /** Start a conversation and open it, returning its id. */
  const create = useCallback(async () => {
    try {
      const { id } = await chatRequest<{ id: string }>('conversations', {})
      await open(id)
      void refresh()
      return id
    } catch (reason) {
      setError(`Unable to start a chat: ${requestMessage(reason)}`)
      return null
    }
  }, [open, refresh])

  /** Send a message, returning whether Predbat took it. */
  const send = useCallback(async (text: string): Promise<boolean> => {
    setError('')
    // A conversation Predbat has lost is replaced once, so the message isn't lost with it
    for (const fresh of [false, true]) {
      const id = conversationRef.current ?? await create()
      if (!id) return false
      setEntries((current) => [...current, { kind: 'user', text, pending: true }])
      try {
        await chatRequest('send', { conversation: id, message: text })
        turnsRef.current += 1
        void refresh()
        return true
      } catch (reason) {
        setEntries((current) => current.filter((entry) => entry.kind !== 'user' || !entry.pending))
        if (reason instanceof ChatRequestError && reason.unknownConversation && !fresh && forget(id)) continue
        if (reason instanceof ChatRequestError && reason.payload.error === 'busy') showActive(reason.payload as unknown as ChatActive)
        else setError(`Your message was not sent: ${requestMessage(reason)}`)
        return false
      }
    }
    return false
  }, [create, forget, refresh, showActive])

  /** Do something small to a conversation, saying so if it fails. */
  const act = useCallback(async (path: string, body: object, failure: string) => {
    try {
      await chatRequest(path, body)
      setError('')
      return true
    } catch (reason) {
      setError(`${failure}: ${requestMessage(reason)}`)
      return false
    }
  }, [])

  // Kept the same between renders, so finished messages aren't drawn again
  const answer = useCallback((id: string, approve: boolean) => act('confirm', { call_id: id, conversation, approve }, 'Unable to send your answer'), [act, conversation])

  return {
    conversation, conversations, entries, busy, retry, usage, model, systemContext, running, error,
    open, create, send, refresh, answer,
    stop: () => act('cancel', { turn_id: busy?.turn }, 'Unable to stop the reply'),
    rename: async (id: string, title: string) => { await act('rename', { id, title }, 'Unable to rename the chat'); await refresh() },
    remove: async (id: string) => { if (await act('delete', { id }, 'Unable to delete the chat')) { forget(id); await refresh() } },
    /** Predbat keeps the model with a conversation, so choosing one starts a conversation if need be. */
    chooseModel: async (id: string) => {
      const current = conversationRef.current ?? await create()
      if (!current) return false
      setModel(id || null)
      const changed = await act('model', { conversation: current, id: id || null }, 'Unable to change the model')
      // Back to the old model, unless another was chosen while waiting
      if (!changed) setModel((now) => now === (id || null) ? model : now)
      return changed
    },
    chooseSystemContext: async (enabled: boolean) => { setSystemContext(enabled); if (!await act('system-context', { id: conversation, enabled }, 'Unable to change the system context')) setSystemContext(!enabled) }
  }
}
