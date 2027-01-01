/** A refused chat request, with the reply that says why. */
export class ChatRequestError extends Error {
  status: number
  payload: Record<string, unknown>
  constructor(status: number, payload: Record<string, unknown>) {
    super(String(payload.message ?? payload.error ?? `HTTP ${status}`))
    this.status = status
    this.payload = payload
  }

  /** Predbat no longer has the conversation: it expired, or another browser deleted it. */
  get unknownConversation() { return this.status === 404 && this.payload.error === 'Unknown conversation' }
  /** The chat component isn't running, or not yet. */
  get notRunning() { return this.status === 404 && this.payload.error === 'Chat is not configured' }
}

/** Ask the chat component for something; with a body, tell it something. */
export async function chatRequest<T>(path: string, body?: object): Promise<T> {
  const response = await fetch(`../chat/${path}`, body ? { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) } : { cache: 'no-store' })
  const payload = await response.json().catch(() => ({})) as Record<string, unknown>
  if (!response.ok) throw new ChatRequestError(response.status, payload)
  return payload as T
}

export const requestMessage = (reason: unknown) => reason instanceof Error ? reason.message : 'Predbat could not be reached'
