import MarkdownIt from 'markdown-it'

export type ChatSource = { url?: string, title?: string }
export type ApprovalStatus = 'pending' | 'approved' | 'rejected' | 'unanswered'

/** One thing in the transcript, in the order it happened. */
export type ChatEntry =
  /** `pending` until Predbat repeats the message back, so it is not shown twice. */
  | { kind: 'user', text: string, pending?: boolean }
  | { kind: 'assistant', text: string, sources?: ChatSource[], streaming?: boolean }
  | { kind: 'tool', id: string, name: string, args: unknown, status: 'running' | 'ok' | 'error', preview?: string, elapsed?: number, approval?: ApprovalStatus }
  | { kind: 'approval', id: string, toolId: string, name: string, args: unknown, status: ApprovalStatus }
  | { kind: 'error', text: string, detail?: string }

type Approval = { call_id: string, tool_call_id?: string, name: string, arguments?: unknown, status: ApprovalStatus }

export type ChatActive = { conversation_id: string, title?: string | null, turn_id: string, elapsed_seconds?: number }

export type ChatHistory = {
  id: string
  model: string | null
  system_context_configured: boolean
  use_system_context: boolean
  usage_total?: { cost?: number, cached_tokens?: number } | null
  last_prompt_tokens?: number
  messages: Array<{ role: string, content?: string | null, name?: string, tool_call_id?: string, tool_calls?: Array<{ id: string, function?: { name?: string, arguments?: string } }> }>
  last_error?: { message?: string, detail?: string } | null
  approvals?: Approval[]
  cursor?: number
  active?: ChatActive | null
}

export type ChatConversation = { id: string, title?: string | null, updated?: string, cost?: number, pending_confirm?: boolean }

/** What a turn's events carry; each event uses only some of these. */
export type ChatEventData = {
  text?: string, sources?: ChatSource[]
  call_id?: string, tool_call_id?: string, name?: string, arguments?: unknown, ok?: boolean, elapsed?: number, preview?: string, approved?: boolean
  message?: string, detail?: string
  attempt?: number, of?: number, reason?: string, delay?: number
  title?: string, conversation_id?: string, turn_id?: string
  prompt_tokens?: number, completion_tokens?: number, cost?: number, cached_tokens?: number, conversation_cost?: number, conversation_cached_tokens?: number
}

const PREVIEW_LENGTH = 400

const replaceAt = (entries: ChatEntry[], index: number, entry: ChatEntry) => entries.map((current, position) => position === index ? entry : current)

/** End a reply still being written, dropping it when nothing was said. */
function settle(entries: ChatEntry[]): ChatEntry[] {
  return entries.flatMap((entry) => entry.kind !== 'assistant' || !entry.streaming ? [entry] : entry.text ? [{ ...entry, streaming: false }] : [])
}

/** The answer to the approval a tool call waited for. A provider can reuse a call's id, so an earlier call's answer is not taken. */
function approvalFor(entries: ChatEntry[], toolId: string): ApprovalStatus | undefined {
  const last = entries.findLast((entry) => entry.kind === 'tool' ? entry.id === toolId : entry.kind === 'approval' && entry.toolId === toolId)
  return last?.kind === 'approval' && last.status !== 'pending' ? last.status : undefined
}

/** Where a tool call still waiting for its result is. A provider can reuse a call's id, so a finished one is not taken. */
const runningTool = (entries: ChatEntry[], id: string) => entries.findLastIndex((entry) => entry.kind === 'tool' && entry.id === id && entry.status === 'running')

/** Add one event of a running turn to the transcript. */
export function applyChatEvent(entries: ChatEntry[], type: string, data: ChatEventData): ChatEntry[] {
  const writing = entries.findLastIndex((entry) => entry.kind === 'assistant' && entry.streaming)
  const id = data.call_id ?? ''
  switch (type) {
    case 'user': {
      const sent = entries.findIndex((entry) => entry.kind === 'user' && entry.pending)
      return sent < 0 ? [...entries, { kind: 'user', text: data.text ?? '' }] : replaceAt(entries, sent, { kind: 'user', text: data.text ?? '' })
    }
    case 'delta': {
      const current = entries[writing]
      return current?.kind === 'assistant'
        ? replaceAt(entries, writing, { ...current, text: current.text + (data.text ?? '') })
        : [...entries, { kind: 'assistant', text: data.text ?? '', streaming: true }]
    }
    case 'assistant': {
      const entry: ChatEntry = { kind: 'assistant', text: data.text ?? '', sources: data.sources }
      if (writing >= 0) return replaceAt(entries, writing, entry)
      return entry.text || entry.sources?.length ? [...entries, entry] : entries
    }
    // The failed attempt is asked again from the start, so what it had written goes
    case 'retry': return entries.filter((entry) => entry.kind !== 'assistant' || !entry.streaming)
    case 'tool_start': {
      const entry: ChatEntry = { kind: 'tool', id, name: data.name ?? '', args: data.arguments, status: 'running', approval: approvalFor(entries, id) }
      // A page loaded before the call started already shows it
      const shown = runningTool(entries, id)
      return shown < 0 ? [...entries, entry] : replaceAt(entries, shown, entry)
    }
    case 'tool_end': {
      const index = runningTool(entries, id)
      const running = entries[index]
      const result = { status: data.ok ? 'ok' as const : 'error' as const, preview: data.preview ?? '', elapsed: data.elapsed }
      return running?.kind === 'tool' ? replaceAt(entries, index, { ...running, ...result }) : [...entries, { kind: 'tool', id, name: data.name ?? '', args: {}, ...result }]
    }
    case 'confirm': {
      if (entries.some((entry) => entry.kind === 'approval' && entry.id === id)) return entries
      const toolId = data.tool_call_id ?? id
      // A page loaded before the approval was asked for lists its call, which has not run
      const waiting = runningTool(entries, toolId)
      return [...entries.filter((_, index) => index !== waiting), { kind: 'approval', id, toolId, name: data.name ?? '', args: data.arguments, status: 'pending' }]
    }
    case 'confirm_result': return entries.map((entry) => entry.kind === 'approval' && entry.id === id ? { ...entry, status: data.approved ? 'approved' : 'rejected' } : entry)
    case 'error': return [...settle(entries), { kind: 'error', text: data.message || 'Something went wrong', detail: data.detail }]
    // Stopping a turn refuses the calls left in it without an event
    case 'done': {
      const turn = entries.findLastIndex((entry) => entry.kind === 'user')
      return settle(entries.filter((entry, index) => index < turn || entry.kind !== 'tool' || entry.status !== 'running'))
    }
    default: return entries
  }
}

function parse(json: string | undefined | null): Record<string, unknown> | null {
  try {
    return JSON.parse(json || '{}') as Record<string, unknown>
  } catch {
    return null
  }
}

/** Build the transcript of a stored conversation. */
export function chatEntries({ messages, approvals = [], last_error: lastError }: ChatHistory): ChatEntry[] {
  let entries: ChatEntry[] = []
  for (const message of messages) {
    if (message.role === 'user') entries.push({ kind: 'user', text: message.content ?? '' })
    if (message.role === 'assistant') {
      if (message.content) entries.push({ kind: 'assistant', text: message.content })
      for (const call of message.tool_calls ?? []) entries.push({ kind: 'tool', id: call.id, name: call.function?.name ?? '', args: parse(call.function?.arguments) ?? {}, status: 'running' })
    }
    if (message.role === 'tool' && entries.some((entry) => entry.kind === 'tool' && entry.id === message.tool_call_id && entry.status === 'running')) {
      const result = parse(message.content)
      entries = applyChatEvent(entries, 'tool_end', { call_id: message.tool_call_id, ok: !result || Boolean(result.success), preview: (message.content ?? '').slice(0, PREVIEW_LENGTH) })
    }
  }
  for (const { call_id: id, tool_call_id: toolId = id, name, arguments: args, status } of approvals) {
    if (status === 'pending' || status === 'unanswered') {
      // The tool has not run, so the approval takes the place of its call
      const waiting = runningTool(entries, toolId)
      entries.splice(waiting < 0 ? entries.length : waiting, waiting < 0 ? 0 : 1, { kind: 'approval', id, toolId, name, args, status })
    } else {
      const index = entries.findIndex((entry) => entry.kind === 'tool' && entry.id === toolId && entry.name === name && !entry.approval)
      const tool = entries[index]
      if (tool?.kind === 'tool') entries[index] = { ...tool, approval: status }
    }
  }
  if (lastError) entries.push({ kind: 'error', text: lastError.message || 'The last reply failed', detail: lastError.detail })
  return entries
}

/** Whether Predbat, rather than the user, is the one being waited for. */
export function isThinking(entries: ChatEntry[]) {
  return entries.at(-1)?.kind !== 'assistant' && !entries.some((entry) => entry.kind === 'approval' && entry.status === 'pending')
}

/*
 * A model's text can quote pages and entities other people control, so it may not bring HTML,
 * pictures (loading one tells its server you read it) or links to anything but web pages.
 */
const markdown = new MarkdownIt({ html: false, linkify: true, breaks: true }).disable('image')
markdown.validateLink = (url) => /^https?:\/\//i.test(url.trim())
markdown.renderer.rules.link_open = (tokens, index, options, _env, self) => {
  tokens[index].attrSet('target', '_blank')
  tokens[index].attrSet('rel', 'noopener noreferrer')
  return self.renderToken(tokens, index, options)
}
export const renderChatMarkdown = (text: string) => markdown.render(text)

/** A source's address, when it is one safe to link to. */
export const sourceLink = ({ url = '' }: ChatSource) => /^https?:\/\//i.test(url) ? url : null

export type ChatModel = { id: string, name?: string, prompt_price?: string | number | null, completion_price?: string | number | null, context_length?: number | null, free?: boolean }

const trimZeros = (value: string) => value.includes('.') ? value.replace(/\.?0+$/, '') : value
/** Enough digits to tell cheap models apart, without decimals nobody needs on dear ones. */
const pricePart = (value: number) => `$${value >= 10 ? value.toFixed(0) : trimZeros(value.toFixed(value >= 1 ? 2 : 3))}`

/** A model's price for a million tokens, in then out. Catalogues quote dollars per token. */
export function modelPrice({ prompt_price: prompt, completion_price: completion }: ChatModel) {
  if (prompt === null || prompt === undefined) return ''
  const [input, output] = [Number(prompt) * 1e6, Number(completion) * 1e6]
  if (!Number.isFinite(input) || !Number.isFinite(output)) return ''
  if (input === 0 && output === 0) return 'free'
  // Routing models quote -1: the price depends on the model a request is sent on to
  if (input < 0 || output < 0) return 'varies'
  return `${pricePart(input)} in, ${pricePart(output)} out`
}

/** The models that match a search. The one in use stays listed when only free ones are shown. */
export function filterModels(models: ChatModel[], search: string, freeOnly: boolean, current: string) {
  const query = search.trim().toLowerCase()
  return models.filter((model) => (!freeOnly || model.free || model.id === current) && `${model.id} ${model.name ?? ''}`.toLowerCase().includes(query))
}

export const formatChatCost = (cost: number | undefined) => `$${(cost ?? 0).toFixed(4)}`

export function relativeTime(iso: string | undefined, now: number) {
  const then = Date.parse(iso ?? '')
  if (Number.isNaN(then)) return ''
  const minutes = Math.round((now - then) / 60_000)
  if (minutes < 1) return 'just now'
  if (minutes < 60) return `${minutes}m ago`
  const hours = Math.round(minutes / 60)
  return hours < 24 ? `${hours}h ago` : `${Math.round(hours / 24)}d ago`
}

export function formatElapsed(milliseconds: number) {
  const seconds = Math.max(0, Math.floor(milliseconds / 1000))
  return seconds < 60 ? `${seconds}s` : `${Math.floor(seconds / 60)}m ${seconds % 60}s`
}

/** A provider while it is being edited. Keys are never sent to the page: null keeps the saved one. */
export type ChatProvider = { name: string, type: string, url: string, model: string, has_key: boolean, needs_key: boolean, api_key: string | null, original_name: string }
export type ChatProviderType = { type: string, url: string, model: string, needs_key: boolean, note: string }

export type ChatProviders = {
  providers: Array<{ name: string, type: string, url: string, model?: string | null, has_key: boolean, needs_key: boolean, active: boolean }>
  types: ChatProviderType[]
  ready: boolean
  system_context?: string | null
}

export const editableProviders = ({ providers }: ChatProviders): ChatProvider[] => providers.map(({ name, type, url, model, has_key, needs_key }) => ({ name, type, url, model: model ?? '', has_key, needs_key, api_key: null, original_name: name }))

/** A name no other provider uses. */
export function uniqueProviderName(base: string, providers: ChatProvider[]) {
  const taken = new Set(providers.map(({ name }) => name))
  let name = base
  for (let suffix = 2; taken.has(name); suffix += 1) name = `${base}-${suffix}`
  return name
}

/** Change a provider's type. The address and model follow only while they are still a type's defaults, so typed ones are kept. */
export function changeProviderType(provider: ChatProvider, type: string, types: ChatProviderType[]): ChatProvider {
  const next = types.find((entry) => entry.type === type)
  if (!next) return provider
  return {
    ...provider,
    type,
    needs_key: next.needs_key,
    url: !provider.url || types.some(({ url }) => url === provider.url) ? next.url : provider.url,
    model: !provider.model || types.some(({ model }) => model === provider.model) ? next.model : provider.model
  }
}

/** Say why a provider can't be used, or return '' when it can. */
export function providerProblem(provider: ChatProvider, others: ChatProvider[]) {
  if (!provider.name.trim()) return 'Give the provider a name.'
  if (others.some(({ name }) => name === provider.name.trim())) return `There is already a provider called “${provider.name.trim()}”.`
  if (!/^https?:\/\//.test(provider.url.trim())) return 'The URL must start with http:// or https://.'
  return ''
}
