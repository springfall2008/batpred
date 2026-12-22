/** Ask Predbat to restart through its /api/restart endpoint; resolves to the message to show. */
export async function requestRestart(fetchImpl: typeof fetch = fetch): Promise<string> {
  const response = await fetchImpl('../api/restart', { method: 'POST', cache: 'no-store', headers: { 'Content-Type': 'application/json' } })
  const result = await response.json()
  if (!response.ok || !result.success) {
    throw new Error(result.message || `HTTP ${response.status}`)
  }
  return 'Restart initiated. Predbat will restart shortly.'
}
