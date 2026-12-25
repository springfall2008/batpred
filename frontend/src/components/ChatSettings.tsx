import { useEffect, useId, useState, type FormEvent } from 'react'

import { changeProviderType, editableProviders, providerProblem, uniqueProviderName, type ChatModel, type ChatProvider, type ChatProviders, type ChatProviderType } from '../utils/chat'
import { chatRequest, requestMessage } from '../utils/chatRequest'
import ConfirmDialog from './ConfirmDialog'
import Modal from './Modal'

const SWITCHES = [
  { name: 'chat_confirm_writes', label: 'Confirm writes', help: 'Ask you before the model changes a setting or your plan.' },
  { name: 'chat_web_search', label: 'Web search', help: 'OpenRouter only. Each search costs extra, on top of the model.' },
  { name: 'ai_ha_state_enable', label: 'Home Assistant state access', help: 'Read any Home Assistant entity and its history. This also applies to the MCP server.' }
]

/** Keeps password managers from offering to fill fields that aren't a login. */
const NOT_A_LOGIN = { autoComplete: 'off', spellCheck: false, 'data-1p-ignore': true, 'data-lpignore': 'true', 'data-bwignore': true, 'data-form-type': 'other' }

function keyHelp(provider: ChatProvider, type?: ChatProviderType) {
  if (provider.has_key || provider.api_key) return 'A key is saved. Leave this blank to keep it, or type a new one to replace it.'
  if (type?.note) return 'Needed for the hosted endpoint. Leave it blank if you change the URL to your own server.'
  return type && !type.needs_key ? 'Local servers don’t usually need a key.' : 'Needed before this provider can answer.'
}

type ProviderFormProps = { provider: ChatProvider, adding: boolean, others: ChatProvider[], types: ChatProviderType[], onDone: (provider: ChatProvider) => void, onClose: () => void }

function ProviderForm({ provider, adding, others, types, onDone, onClose }: ProviderFormProps) {
  const id = useId()
  const [draft, setDraft] = useState(provider)
  const [key, setKey] = useState('')
  const [models, setModels] = useState<ChatModel[]>([])
  const [modelNote, setModelNote] = useState('')
  const [fetching, setFetching] = useState(false)
  const [error, setError] = useState('')
  const type = types.find((entry) => entry.type === draft.type)
  // The note explains an address the form filled in, not one the user chose
  const urlNote = type?.note && draft.url === type.url && (adding || draft.type !== provider.type) ? type.note : ''

  async function fetchModels() {
    setFetching(true)
    setModelNote('Asking for the list…')
    try {
      // null asks with the saved key, which this page never holds
      const found = await chatRequest<{ models: ChatModel[], error?: string | null }>('providers/models', { type: draft.type, url: draft.url.trim(), api_key: key || draft.api_key, name: draft.original_name })
      setModels(found.models)
      setModelNote(found.error ? `${found.error} You can still type a model’s id.` : `Found ${found.models.length} models that can use tools. Start typing to search them.`)
    } catch (reason) {
      setModelNote(`Unable to fetch the models: ${requestMessage(reason)}`)
    } finally {
      setFetching(false)
    }
  }

  function submit(event: FormEvent) {
    event.preventDefault()
    const done = { ...draft, name: draft.name.trim(), url: draft.url.trim() || type?.url || '', model: draft.model.trim(), api_key: key || draft.api_key }
    const problem = providerProblem(done, others)
    setError(problem)
    if (problem) return
    onDone(done)
    onClose()
  }

  return (
    <Modal title={adding ? 'Add provider' : `Edit ${provider.name}`} onClose={onClose} footer={<><button type="button" onClick={onClose}>Cancel</button><button type="submit" className="is-primary" form={id}>Done</button></>}>
      <form id={id} className="chat-form" onSubmit={submit} noValidate>
        <label>Type<select value={draft.type} onChange={(event) => { setDraft(changeProviderType(draft, event.target.value, types)); setModels([]); setModelNote('') }}>{types.map((entry) => <option key={entry.type}>{entry.type}</option>)}</select></label>
        <label>Name<input type="text" {...NOT_A_LOGIN} value={draft.name} onChange={(event) => setDraft({ ...draft, name: event.target.value })} /></label>
        <label>URL<input type="text" inputMode="url" {...NOT_A_LOGIN} value={draft.url} onChange={(event) => setDraft({ ...draft, url: event.target.value })} />{urlNote && <small>{urlNote}</small>}</label>
        <label>API key<input type="password" {...NOT_A_LOGIN} autoComplete="new-password" value={key} onChange={(event) => setKey(event.target.value)} /><small>{keyHelp(draft, type)}</small></label>
        <label>Default model<input type="text" {...NOT_A_LOGIN} list={`${id}-models`} value={draft.model} onChange={(event) => setDraft({ ...draft, model: event.target.value })} /></label>
        <datalist id={`${id}-models`}>{models.map((model) => <option key={model.id} value={model.id}>{model.name || model.id}</option>)}</datalist>
        <div className="chat-form-row"><button type="button" className="chat-button" disabled={fetching} onClick={() => void fetchModels()}>Fetch models</button><small role="status">{modelNote}</small></div>
        {error && <p className="chat-form-error" role="alert">{error}</p>}
      </form>
    </Modal>
  )
}

/** Each permission is a Predbat switch, changed the moment it is ticked. */
function Permissions() {
  const [switches, setSwitches] = useState<Record<string, boolean> | null>(null)
  const [error, setError] = useState('')

  useEffect(() => {
    let active = true
    chatRequest<{ switches: Record<string, boolean> }>('status')
      .then((status) => { if (active) setSwitches(status.switches) })
      .catch((reason) => { if (active) setError(`Unable to load the permissions: ${requestMessage(reason)}`) })
    return () => { active = false }
  }, [])

  async function change(name: string, enabled: boolean) {
    setSwitches((current) => ({ ...current, [name]: enabled }))
    setError('')
    try {
      await chatRequest('status', { name, enabled })
    } catch (reason) {
      setSwitches((current) => ({ ...current, [name]: !enabled }))
      setError(`Unable to change the permission: ${requestMessage(reason)}`)
    }
  }

  return (
    <section>
      <h3>What the model may do</h3>
      <p>These are Predbat switches and change at once.</p>
      {SWITCHES.map(({ name, label, help }) => <label className="chat-check" key={name}><input type="checkbox" checked={switches?.[name] ?? false} disabled={!switches} onChange={(event) => void change(name, event.target.checked)} /><span>{label}<small>{help}</small></span></label>)}
      {error && <p className="chat-form-error" role="alert">{error}</p>}
    </section>
  )
}

type ChatSettingsProps = { settings: ChatProviders, onSaved: () => void, onClose: () => void }

/** Choose the AI providers, describe the home to the model, and say what it may do. */
export default function ChatSettings({ settings, onSaved, onClose }: ChatSettingsProps) {
  const contextId = useId()
  const [providers, setProviders] = useState(() => editableProviders(settings))
  const [context, setContext] = useState(settings.system_context ?? '')
  const [editing, setEditing] = useState<{ index: number, provider: ChatProvider } | null>(null)
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState('')
  const [leaving, setLeaving] = useState(false)
  const active = settings.providers.find((provider) => provider.active)?.name
  const changed = context !== (settings.system_context ?? '') || JSON.stringify(providers) !== JSON.stringify(editableProviders(settings))
  const close = () => { if (changed) setLeaving(true); else onClose() }

  function add() {
    const [first] = settings.types
    if (!first) return
    // A blank key means none; null would keep the key of a removed provider with the same name
    setEditing({ index: providers.length, provider: { name: uniqueProviderName(first.type, providers), type: first.type, url: first.url, model: first.model, has_key: false, needs_key: first.needs_key, api_key: '', original_name: '' } })
  }

  async function save() {
    setSaving(true)
    setError('')
    try {
      await chatRequest('providers', {
        // The one answering stays so, whatever it is now called
        active: (providers.find(({ original_name }) => original_name === active) ?? providers[0])?.name ?? null,
        system_context: context,
        providers: providers.map(({ name, type, url, model, api_key, original_name }) => ({ name, type, url, model, api_key, original_name }))
      })
      onSaved()
    } catch (reason) {
      setError(`Unable to save: ${requestMessage(reason)}`)
      setSaving(false)
    }
  }

  return (
    <Modal wide title="Chat settings" onClose={close} footer={<><button type="button" onClick={close}>Close</button><button type="button" className="is-primary" disabled={!changed || saving} onClick={() => void save()}>{saving ? 'Saving…' : 'Save to apps.yaml'}</button></>}>
      <div className="chat-settings">
        {error && <p className="chat-form-error" role="alert">{error}</p>}
        <section>
          <h3>Providers</h3>
          <p>Where your questions are sent. Saving writes them to apps.yaml and restarts Predbat. To switch between providers you have already set up, use the list below the chat instead.</p>
          <ul className="chat-providers">{providers.map((provider, index) => (
            <li key={index}>
              <div>
                <strong>{provider.name} ({provider.type}){provider.original_name === active && <b className="chat-badge is-active">in use</b>}</strong>
                <small>{provider.url}</small>
                <small>{provider.model || 'No default model'}{provider.api_key ? ' · new key entered' : provider.has_key ? ' · key saved' : ''}</small>
                {provider.needs_key && !provider.has_key && !provider.api_key && <small className="chat-form-error">Needs an API key before it can answer.</small>}
              </div>
              <button type="button" className="chat-button" aria-label={`Edit ${provider.name}`} onClick={() => setEditing({ index, provider })}>Edit</button>
              <button type="button" className="chat-button" aria-label={`Remove ${provider.name}`} onClick={() => setProviders(providers.filter((_, position) => position !== index))}>Remove</button>
            </li>
          ))}</ul>
          {!providers.length && <p>No providers yet. Add one to start chatting.</p>}
          <button type="button" className="chat-button" onClick={add}>Add provider</button>
        </section>
        <section>
          <h3><label htmlFor={contextId}>System context</label></h3>
          <p>Describe your home once: solar, battery, inverter, car charger and any sensors worth knowing. It is sent with each message in chats that have System context ticked, so don’t put keys or passwords here.</p>
          <textarea id={contextId} rows={5} value={context} placeholder="For example: 8 kWp of solar split east and west, a 9.5 kWh battery, and a car charger on the drive." onChange={(event) => setContext(event.target.value)} />
        </section>
        <Permissions />
      </div>
      {editing && <ProviderForm provider={editing.provider} adding={editing.index === providers.length} others={providers.filter((_, index) => index !== editing.index)} types={settings.types} onDone={(provider) => setProviders(providers.toSpliced(editing.index, 1, provider))} onClose={() => setEditing(null)} />}
      {leaving && <ConfirmDialog title="Discard changes" confirmLabel="Discard" onConfirm={onClose} onClose={() => setLeaving(false)}><p>Close without saving your changes?</p></ConfirmDialog>}
    </Modal>
  )
}
