import { useCallback, useEffect, useMemo, useState } from 'react'

import { AppsAddDialog, AppsEditDialog } from '../components/AppsValueDialog'
import AppsValue, { type AppsActions } from '../components/AppsValue'
import ConfirmDialog from '../components/ConfirmDialog'
import { appsSections, stageDelete, stageEdit, unstage, type AppsChanges, type AppsData, type AppsNode } from '../utils/appsSettings'

import './ConfigPage.css'
import './AppsPage.css'

type AppsSchema = { $defs?: { predbatApp?: { properties?: Record<string, { description?: string }> } } }
type Dialog = { kind: 'edit' | 'add', node: AppsNode } | { kind: 'save' | 'discard' }

const plural = (count: number, word: string) => `${count} ${word}${count === 1 ? '' : 's'}`

/** Review the settings loaded from apps.yaml, and change them without editing the file. */
export default function AppsPage() {
  const [data, setData] = useState<AppsData | null>(null)
  const [descriptions, setDescriptions] = useState<Record<string, string>>({})
  const [changes, setChanges] = useState<AppsChanges>({})
  const [dialog, setDialog] = useState<Dialog | null>(null)
  const [search, setSearch] = useState('')
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState('')
  const [message, setMessage] = useState('')
  const changeCount = Object.keys(changes).length

  const load = useCallback(async () => {
    try {
      const response = await fetch('../api/apps', { cache: 'no-store' })
      if (!response.ok) throw new Error(`HTTP ${response.status}`)
      setData(await response.json() as AppsData)
      setError('')
    } catch (reason) {
      setError(`Unable to load the settings: ${reason instanceof Error ? reason.message : 'unknown error'}`)
    }
  }, [])

  useEffect(() => {
    // oxlint-disable-next-line react/set-state-in-effect -- initial API load
    load()
    // The page works without descriptions, so a failure here is not shown
    fetch('../api/apps_schema', { cache: 'no-store' })
      .then((response) => response.ok ? response.json() as Promise<AppsSchema> : {})
      .then((schema: AppsSchema) => setDescriptions(Object.fromEntries(Object.entries(schema.$defs?.predbatApp?.properties ?? {}).map(([name, property]) => [name, property.description ?? '']))))
      .catch(() => {})
  }, [load])

  // The result shows at the top, out of sight of anyone who saved from further down
  useEffect(() => {
    if (error || message) window.scrollTo({ top: 0 })
  }, [error, message])

  useEffect(() => {
    if (!changeCount) return
    const warn = (event: BeforeUnloadEvent) => event.preventDefault()
    window.addEventListener('beforeunload', warn)
    return () => window.removeEventListener('beforeunload', warn)
  }, [changeCount])

  async function save() {
    setSaving(true)
    setError('')
    setMessage('')
    try {
      const body = new FormData()
      body.set('changes', JSON.stringify(changes))
      const response = await fetch('../apps', { method: 'POST', body })
      if (!response.ok) throw new Error(`HTTP ${response.status}`)
      const result = await response.json() as { success: boolean, message: string }
      if (!result.success) throw new Error(result.message)
      setChanges({})
      setMessage(result.message)
      await load()
    } catch (reason) {
      setError(`Your changes were not saved: ${reason instanceof Error ? reason.message : 'unknown error'}`)
    } finally {
      setSaving(false)
    }
  }

  const actions: AppsActions = {
    edit: (node) => setDialog({ kind: 'edit', node }),
    add: (node) => setDialog({ kind: 'add', node }),
    toggle: (node, value) => setChanges((current) => stageEdit(current, node, String(value))),
    remove: (node) => setChanges((current) => stageDelete(current, node)),
    undo: (key) => setChanges((current) => unstage(current, key))
  }
  const sections = useMemo(() => data ? appsSections(data, descriptions, search) : [], [data, descriptions, search])
  const shown = sections.reduce((count, section) => count + section.settings.length, 0)
  const errorNames = Object.keys(data?.errors ?? {})

  return (
    <section className="config-page apps-page">
      <header className="config-page-header">
        <div><h1>Apps</h1><p>Review and change the settings loaded from apps.yaml.</p></div>
      </header>

      <div className="config-toolbar apps-toolbar">
        <input type="search" name="search" autoComplete="off" value={search} placeholder="Filter settings…" aria-label="Filter settings" onChange={(event) => setSearch(event.target.value)} />
        <span>{plural(shown, 'setting')}</span>
        <div className="apps-save" role="group" aria-label="Pending changes">
          <span role="status">{saving ? 'Saving…' : changeCount ? plural(changeCount, 'unsaved change') : 'No unsaved changes'}</span>
          <button type="button" disabled={!changeCount || saving} onClick={() => setDialog({ kind: 'discard' })}>Discard</button>
          <button type="button" className="is-primary" disabled={!changeCount || saving} onClick={() => setDialog({ kind: 'save' })}>Save</button>
        </div>
      </div>

      {error && <div className="config-error" role="alert">{error} {!data && <button type="button" className="apps-button" onClick={load}>Retry</button>}</div>}
      {message && <div className="config-empty" role="status">{message}</div>}
      {errorNames.length > 0 && (
        <div className="config-validation-errors" role="alert">
          <strong>Predbat found {plural(errorNames.length, 'error')} in apps.yaml</strong>
          <ul>{errorNames.map((name) => <li key={name}><b>{name}</b>: {data?.errors[name]}</li>)}</ul>
          <a href="./apps_editor">Open the apps.yaml editor</a>
        </div>
      )}
      {data && data.plain_text_secrets.length > 0 && (
        <div className="config-empty apps-secrets">
          <strong>Credentials written straight into apps.yaml</strong>
          <p>{data.plain_text_secrets.join(', ')}. Move each one to secrets.yaml and refer to it with <code>!secret</code>, so it isn’t shared by accident with your apps.yaml.</p>
        </div>
      )}
      <p className="apps-guide">Changes are kept on this page until you press Save, which writes them to apps.yaml and restarts Predbat. You can also <a href="./apps_editor">edit the whole file</a> or <a href="../debug_apps">download a copy</a>.</p>

      {!data ? !error && <div className="config-empty">Loading settings…</div> : <>
        {sections.length > 1 && <nav className="apps-jump" aria-label="Settings groups">{sections.map(({ id, title }) => <a key={id} href={`#apps-${id}`}>{title}</a>)}</nav>}
        <div className="config-groups">
          {sections.map((section) => (
            <section className="config-group" key={section.id} id={`apps-${section.id}`} aria-labelledby={`apps-${section.id}-heading`}>
              <header><h2 id={`apps-${section.id}-heading`}>{section.title}</h2><span>{section.id === 'tariff-comparison' ? plural(section.settings[0].children?.length ?? 0, 'tariff') : plural(section.settings.length, 'setting')}</span></header>
              {section.id === 'unmatched' && <p className="apps-section-note">Predbat doesn’t use these settings. Check their spelling, or remove them from apps.yaml.</p>}
              {section.settings.map((node) => {
                const name = node.key ?? node.path
                const problem = data.errors[name]
                // A setting Predbat rejected may have the wrong shape, so it is fixed in the editor
                const editable = section.id !== 'unmatched' && !problem
                return (
                  <div className={`apps-setting ${problem ? 'has-error' : ''} ${changes[node.path] ? 'is-changed' : ''} ${section.id === 'tariff-comparison' ? 'is-tariffs' : ''}`} key={name}>
                    <div className="apps-setting-name">
                      <strong>{name}</strong>
                      <small>{descriptions[name] || (section.id === 'unmatched' ? '' : 'Custom apps.yaml option.')}</small>
                      {problem && <span className="config-item-error">{problem}</span>}
                    </div>
                    <AppsValue node={node} label={name} changes={changes} actions={editable ? actions : undefined} />
                  </div>
                )
              })}
            </section>
          ))}
          {!sections.length && <div className="config-empty">{search ? 'No settings match that filter.' : 'No settings are loaded.'}</div>}
        </div>
      </>}

      {dialog?.kind === 'edit' && <AppsEditDialog node={dialog.node} changes={changes} onStage={setChanges} onClose={() => setDialog(null)} />}
      {dialog?.kind === 'add' && <AppsAddDialog node={dialog.node} changes={changes} onStage={setChanges} onClose={() => setDialog(null)} />}
      {dialog?.kind === 'save' && <ConfirmDialog title="Save changes" confirmLabel="Save" onConfirm={save} onClose={() => setDialog(null)}><p>Save {plural(changeCount, 'change')} to apps.yaml? Predbat will restart.</p></ConfirmDialog>}
      {dialog?.kind === 'discard' && <ConfirmDialog title="Discard changes" confirmLabel="Discard" onConfirm={() => setChanges({})} onClose={() => setDialog(null)}><p>Discard {plural(changeCount, 'unsaved change')}?</p></ConfirmDialog>}
    </section>
  )
}
