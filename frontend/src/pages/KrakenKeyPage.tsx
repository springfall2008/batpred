import { useState } from 'react'
import './KrakenKeyPage.css'

type Result = { status: string; error?: string; masked?: string; key?: string; verified?: boolean }

export default function KrakenKeyPage() {
  const [provider, setProvider] = useState('eon')
  const [token, setToken] = useState('')
  const [result, setResult] = useState<Result | null>(null)
  const [confirmed, setConfirmed] = useState(false)
  const [busy, setBusy] = useState(false)
  const [copied, setCopied] = useState('Copy key')

  async function submit(action: 'check' | 'generate') {
    setBusy(true)
    setConfirmed(false)
    setResult(null)
    setCopied('Copy key')
    try {
      const response = await fetch('../api/kraken_key', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ provider, token, action }), cache: 'no-store',
      })
      const data = await response.json() as Result
      if (!response.ok && !data.error) throw new Error(`HTTP ${response.status}`)
      setResult(data)
      if (data.status === 'generated' || data.status === 'full') setToken('')
    } catch (error) {
      setResult({ status: 'error', error: `Could not reach Predbat: ${error instanceof Error ? error.message : String(error)}` })
    } finally {
      setBusy(false)
    }
  }

  const key = result?.status === 'generated' || result?.status === 'full' ? result.key : undefined
  return (
    <section className="kraken-page">
      <header>
        <h1>Kraken API key generator</h1>
        <p>Create a key for an E.ON Next or EDF account. You will need a sign-in token from your supplier's website.</p>
      </header>
      <div className="kraken-card">
        <ol>
          <li>Sign in to your supplier's online account in a desktop browser.</li>
          <li>Open developer tools (F12 or your browser's menu) and select the Network tab.</li>
          <li>Refresh the page, filter for <code>graphql</code> and select a request.</li>
          <li>Under Request Headers, copy the Authorization value beginning <code>eyJ</code> and paste it below.</li>
        </ol>
        <p>The token expires shortly. Predbat sends it to your supplier's Kraken API and does not keep the token or key.</p>
        <label htmlFor="kraken-provider">Supplier</label>
        <select id="kraken-provider" value={provider} disabled={busy} onChange={(event) => { setProvider(event.target.value); setResult(null) }}>
          <option value="eon">E.ON Next</option><option value="edf">EDF</option>
        </select>
        <label htmlFor="kraken-token">Authorization token</label>
        <textarea id="kraken-token" value={token} disabled={busy} onChange={(event) => { setToken(event.target.value); setResult(null) }} placeholder="eyJ..." autoComplete="off" spellCheck={false} />
        <button type="button" className="button is-primary" disabled={busy} onClick={() => submit('check')}>{busy ? 'Please wait…' : 'Check account'}</button>
      </div>
      {result && <div className="kraken-card" role="status">
        {result.status === 'none' && <><p>This account has no API key yet.</p><button type="button" className="button is-primary" disabled={busy} onClick={() => submit('generate')}>Generate key</button></>}
        {(result.status === 'existing' || result.status === 'unknown') && <>
          <p>{result.status === 'existing' ? <>This account already has an API key: <code>{result.masked}</code>.</> : 'Predbat could not determine whether this account has an API key.'}</p>
          <p>Generating a key replaces any existing key. Other apps or Predbat instances using it will stop working until updated.</p>
          <label className="kraken-confirm"><input type="checkbox" checked={confirmed} onChange={(event) => setConfirmed(event.target.checked)} /> I understand any existing key will stop working</label>
          <button type="button" className="button is-primary" disabled={!confirmed || busy} onClick={() => submit('generate')}>Generate new key</button>
        </>}
        {key && <>
          <p>{result.status === 'full' ? 'Your existing API key was returned; nothing was changed.' : 'A new API key has been generated.'} This is the only time Predbat shows it, so copy it now.</p>
          {result.status === 'generated' && !result.verified && <p>Sign-in with the new key could not be verified yet. It may take a minute to become active.</p>}
          <label htmlFor="kraken-key">API key</label><input id="kraken-key" readOnly value={key} onFocus={(event) => event.currentTarget.select()} />
          <button type="button" className="button" onClick={() => { navigator.clipboard?.writeText(key).then(() => setCopied('Copied')).catch(() => setCopied('Select the key and copy it manually')) ?? setCopied('Select the key and copy it manually') }}>{copied}</button>
          <p>Add to apps.yaml:</p><pre>{`kraken_provider: ${provider}\nkraken_account_id: A-12345678  # your account number\nkraken_auth_method: api_key\nkraken_key: !secret kraken_key`}</pre>
          <p>Add to secrets.yaml:</p><pre>{`kraken_key: ${key}`}</pre>
        </>}
        {result.status === 'error' && <p className="kraken-error">{result.error || 'Something went wrong'}</p>}
      </div>}
    </section>
  )
}
