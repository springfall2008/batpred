import { useEffect, useId, useState, type FormEvent } from 'react'

import { keyProblem, nodeText, stageAdd, stageEdit, valueProblem, COMPARE_LIST, type AppsChanges, type AppsNode } from '../utils/appsSettings'
import { filterEntities, type EntitySummary } from '../utils/entities'
import Modal from './Modal'

const MAX_ENTITIES = 100
const NO_STATES = {}

type DialogProps = {
  node: AppsNode
  changes: AppsChanges
  onStage: (changes: AppsChanges) => void
  onClose: () => void
}

/** Pick a Home Assistant entity. The text box above it still takes any value. */
function EntityList({ value, onPick }: { value: string, onPick: (entity: string) => void }) {
  const [entities, setEntities] = useState<EntitySummary[] | null>(null)
  const [error, setError] = useState('')
  const [search, setSearch] = useState('')

  useEffect(() => {
    let active = true
    fetch('../api/entities?all=1', { cache: 'no-store' })
      .then((response) => response.ok ? response.json() as Promise<EntitySummary[]> : Promise.reject(new Error(`HTTP ${response.status}`)))
      .then((list) => { if (active) setEntities(list) })
      .catch((reason: Error) => { if (active) setError(reason.message) })
    return () => { active = false }
  }, [])

  if (error) return <p className="apps-warning" role="status">Unable to load the list of entities: {error}</p>
  if (!entities) return <p role="status">Loading entities…</p>
  const found = filterEntities(entities, NO_STATES, search)
  // A value can name one attribute of an entity, as entity$attribute
  const known = entities.some(({ id }) => id === value.split('$')[0])
  return (
    <div className="apps-entities">
      {value.trim() && !known && <p className="apps-warning" role="status">Home Assistant has no entity with this name. Check it before you save.</p>}
      <label>Find an entity<input type="search" autoComplete="off" value={search} onChange={(event) => setSearch(event.target.value)} /></label>
      <ul>
        {found.slice(0, MAX_ENTITIES).map((entity) => <li key={entity.id}><button type="button" aria-pressed={entity.id === value} onClick={() => onPick(entity.id)}><strong>{entity.name}</strong><small>{entity.id}</small></button></li>)}
      </ul>
      <p>{found.length > MAX_ENTITIES ? `Showing ${MAX_ENTITIES} of ${found.length}. Type more to narrow the list.` : found.length ? '' : 'No entity matches.'}</p>
    </div>
  )
}

/** Change one value. A credential is fetched only when its dialog opens. */
export function AppsEditDialog({ node, changes, onStage, onClose }: DialogProps) {
  const id = useId()
  const pending = changes[node.path]?.newValue
  const [text, setText] = useState(pending ?? (node.secret ? '' : nodeText(node)))
  const [original, setOriginal] = useState<string | null>(node.secret ? null : nodeText(node))
  const [error, setError] = useState('')
  const isTimezone = node.path === 'timezone' && typeof Intl.supportedValuesOf === 'function'

  useEffect(() => {
    if (!node.secret) return
    let active = true
    fetch(`../apps_value?path=${encodeURIComponent(node.path)}`, { cache: 'no-store' })
      .then((response) => response.json() as Promise<{ success: boolean, value?: string, message?: string }>)
      .then((result) => {
        if (!active) return
        if (!result.success) throw new Error(result.message ?? 'Unable to read the value')
        setOriginal(result.value ?? '')
        if (pending === undefined) setText(result.value ?? '')
      })
      .catch((reason: Error) => { if (active) setError(reason.message) })
    return () => { active = false }
  }, [node.path, node.secret, pending])

  function submit(event: FormEvent) {
    event.preventDefault()
    const problem = valueProblem(node, text)
    setError(problem)
    if (problem || original === null) return
    onStage(stageEdit(changes, node, text, original))
    onClose()
  }

  return (
    <Modal title={`Edit ${node.path}`} onClose={onClose} footer={<><button type="button" onClick={onClose}>Cancel</button><button type="submit" className="is-primary" form={id} disabled={original === null}>Keep change</button></>}>
      <form id={id} className="apps-dialog" onSubmit={submit} noValidate>
        <label>Value<input type="text" name="value" autoFocus autoComplete="off" spellCheck={false} inputMode={node.type === 'number' ? 'decimal' : undefined} list={isTimezone ? `${id}-zones` : undefined} value={text} aria-invalid={Boolean(error)} aria-describedby={error ? `${id}-error` : undefined} onChange={(event) => setText(event.target.value)} /></label>
        {isTimezone && <datalist id={`${id}-zones`}>{Intl.supportedValuesOf('timeZone').map((zone) => <option key={zone} value={zone} />)}</datalist>}
        {error && <p id={`${id}-error`} className="config-item-error" role="alert">{error}</p>}
        {node.resolved !== undefined && <p>This is a template. It now resolves to {node.resolved}.</p>}
        {node.entity_id && <EntityList value={text} onPick={setText} />}
      </form>
    </Modal>
  )
}

let addCounter = 0

/** Add an item to a list, or a named setting to a group. The value is YAML, so it can be a whole new item. */
export function AppsAddDialog({ node, changes, onStage, onClose }: DialogProps) {
  const id = useId()
  const isList = node.type === 'list'
  const isTariff = node.path === COMPARE_LIST
  const [key, setKey] = useState('')
  const [text, setText] = useState(isTariff ? 'name: My Tariff\nid: my_tariff' : '')
  const [error, setError] = useState('')

  function submit(event: FormEvent) {
    event.preventDefault()
    const problem = (isList ? '' : keyProblem(node, changes, key.trim())) || (text.trim() ? '' : 'Enter a value.')
    setError(problem)
    if (problem) return
    addCounter += 1
    onStage(stageAdd(changes, node, text, addCounter, key.trim()))
    onClose()
  }

  return (
    <Modal title={`Add to ${node.path}`} onClose={onClose} footer={<><button type="button" onClick={onClose}>Cancel</button><button type="submit" className="is-primary" form={id}>Add</button></>}>
      <form id={id} className="apps-dialog" onSubmit={submit} noValidate>
        <p>{isTariff ? 'Enter the tariff to compare, one “setting: value” per line. It needs a name and an id that no other tariff uses.' : isList ? 'Enter one value, or one “setting: value” per line.' : 'Enter the name of the new setting and its value.'}</p>
        {!isList && <label>Setting name<input type="text" name="key" autoFocus autoComplete="off" spellCheck={false} value={key} onChange={(event) => setKey(event.target.value)} /></label>}
        <label>Value{isList
          ? <textarea name="value" autoFocus rows={6} spellCheck={false} value={text} onChange={(event) => setText(event.target.value)} />
          : <input type="text" name="value" autoComplete="off" spellCheck={false} value={text} onChange={(event) => setText(event.target.value)} />}</label>
        {error && <p className="config-item-error" role="alert">{error}</p>}
      </form>
    </Modal>
  )
}
