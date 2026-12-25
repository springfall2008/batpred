import { useCallback, useEffect, useState } from 'react'

import { FontAwesomeIcon } from '@fortawesome/react-fontawesome'
import { faPlus, faStar, faXmark } from '@fortawesome/free-solid-svg-icons'

import ConfirmDialog from './ConfirmDialog'
import Modal from './Modal'
import {
  buildConfigSave,
  initialFieldState,
  isListType,
  validateFieldValue,
  type ComponentConfigArg,
  type ConfigFieldState
} from '../utils/componentConfig'

import './ComponentEditor.css'

type ComponentConfigResponse = {
  success: boolean
  message?: string
  component_name: string
  display_name: string
  args: ComponentConfigArg[]
}

type ComponentEditorProps = {
  componentId: string
  componentName: string
  onClose: () => void
  onSaved: (message: string) => void
}

/** Edit one component's apps.yaml settings in a dialog, through /component_config and /component_config_save. */
export default function ComponentEditor({ componentId, componentName, onClose, onSaved }: ComponentEditorProps) {
  const [args, setArgs] = useState<ComponentConfigArg[] | null>(null)
  const [fields, setFields] = useState<Record<string, ConfigFieldState>>({})
  const [dirty, setDirty] = useState(false)
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [confirming, setConfirming] = useState<'close' | 'save' | null>(null)

  useEffect(() => {
    let cancelled = false
    async function load() {
      try {
        const response = await fetch(`../component_config?component_name=${encodeURIComponent(componentId)}`, { cache: 'no-store' })
        const data = await response.json() as ComponentConfigResponse
        if (!response.ok || !data.success) throw new Error(data.message ?? `HTTP ${response.status}`)
        if (cancelled) return
        setArgs(data.args)
        setFields(Object.fromEntries(data.args.map((arg) => [arg.config_key, initialFieldState(arg)])))
      } catch (reason) {
        if (!cancelled) setError(`Unable to load the configuration: ${reason instanceof Error ? reason.message : String(reason)}`)
      }
    }
    // oxlint-disable-next-line react/set-state-in-effect -- initial API load
    load()
    return () => { cancelled = true }
  }, [componentId])

  function update(key: string, change: Partial<ConfigFieldState>) {
    setFields((current) => ({ ...current, [key]: { ...current[key], ...change } }))
    setDirty(true)
    setNotice('')
  }

  const close = useCallback(() => {
    if (dirty && !saving) setConfirming('close')
    else onClose()
  }, [dirty, saving, onClose])

  const fieldErrors = Object.fromEntries((args ?? []).map((arg) => {
    const state = fields[arg.config_key]
    if (!state?.present) return [arg.config_key, '']
    if (isListType(arg.type)) return [arg.config_key, state.items.map((item) => validateFieldValue(arg.type, item)).find(Boolean) ?? '']
    return [arg.config_key, validateFieldValue(arg.type, state.text)]
  }))
  const invalid = Object.values(fieldErrors).some(Boolean)

  const { changes, deletions, missingRequired } = buildConfigSave(args ?? [], fields)

  function askToSave() {
    if (!Object.keys(changes).length && !deletions.length) {
      setNotice('No changes to save.')
      return
    }
    setConfirming('save')
  }

  async function save() {
    setSaving(true)
    setError('')
    try {
      const response = await fetch('../component_config_save', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ component_name: componentId, changes, deletions })
      })
      const result = await response.json() as { success?: boolean, message?: string }
      if (!response.ok || !result.success) throw new Error(result.message ?? `HTTP ${response.status}`)
      onSaved(result.message ?? 'Configuration saved. Predbat will restart automatically.')
    } catch (reason) {
      setError(`Unable to save: ${reason instanceof Error ? reason.message : String(reason)}`)
      setSaving(false)
    }
  }

  function renderInput(arg: ComponentConfigArg, state: ConfigFieldState) {
    const key = arg.config_key
    const removeButton = (onClick: () => void, label = `Remove ${key}`) => (
      <button type="button" className="config-remove" onClick={onClick} aria-label={label} title={label}><FontAwesomeIcon icon={faXmark} /></button>
    )

    if (isListType(arg.type)) {
      return (
        <div className="config-list">
          {state.items.map((item, index) => (
            <div className="config-row" key={index}>
              <input
                type="text"
                inputMode={arg.type === 'integer_list' ? 'numeric' : undefined}
                value={item}
                placeholder="Enter value…"
                aria-label={`${key} entry ${index + 1}`}
                onChange={(event) => update(key, { items: state.items.map((value, position) => position === index ? event.target.value : value) })}
              />
              {removeButton(() => update(key, { items: state.items.filter((_, position) => position !== index) }), `Remove ${key} entry ${index + 1}`)}
            </div>
          ))}
          <button type="button" className="config-add" onClick={() => update(key, { items: [...state.items, ''] })}><FontAwesomeIcon icon={faPlus} /> Add entry</button>
        </div>
      )
    }

    if (arg.options) {
      // A value typed into apps.yaml that is not one of the choices stays selectable, so opening the editor never hides it
      const options = state.text && !arg.options.includes(state.text) ? [state.text, ...arg.options] : arg.options
      return (
        <div className="config-row">
          <select value={state.text} aria-label={key} onChange={(event) => update(key, { present: event.target.value !== '', text: event.target.value })}>
            <option value="">Not set</option>
            {options.map((option) => <option key={option} value={option}>{option}</option>)}
          </select>
        </div>
      )
    }

    if (!state.present) {
      return <button type="button" className="config-add" onClick={() => update(key, { present: true })}><FontAwesomeIcon icon={faPlus} /> Add</button>
    }

    if (arg.type === 'boolean') {
      return (
        <div className="config-row">
          <label className="config-toggle">
            <span className="toggle-switch">
              <input type="checkbox" role="switch" checked={state.checked} aria-label={key} onChange={(event) => update(key, { checked: event.target.checked })} />
              <span className="toggle-slider" aria-hidden="true" />
            </span>
            <span>{state.checked ? 'On' : 'Off'}</span>
          </label>
          {removeButton(() => update(key, { present: false }))}
        </div>
      )
    }

    if (arg.type === 'dict') {
      return (
        <div className="config-row is-stacked">
          <textarea rows={6} value={state.text} placeholder="Enter a JSON or YAML dictionary…" aria-label={key} onChange={(event) => update(key, { text: event.target.value })} />
          {removeButton(() => update(key, { present: false }))}
        </div>
      )
    }

    return (
      <div className="config-row">
        <input
          type={arg.secret ? 'password' : 'text'}
          inputMode={arg.type === 'integer' ? 'numeric' : arg.type === 'float' ? 'decimal' : undefined}
          autoComplete={arg.secret ? 'new-password' : 'off'}
          value={state.text}
          placeholder="Enter value…"
          aria-label={key}
          aria-invalid={Boolean(fieldErrors[key])}
          className={fieldErrors[key] ? 'is-invalid' : ''}
          onChange={(event) => update(key, { text: event.target.value })}
        />
        {removeButton(() => update(key, { present: false }))}
      </div>
    )
  }

  const footer = (
    <>
      <button type="button" onClick={close} disabled={saving}>Cancel</button>
      <button type="button" className="is-primary" onClick={askToSave} disabled={!args || invalid || saving}>{saving ? 'Saving…' : 'Save'}</button>
    </>
  )

  return (<>
    {/* Before the editor, so on closing both the question goes first and focus returns to the control that opened the editor */}
    {confirming === 'close' && <ConfirmDialog title="Unsaved changes" confirmLabel="Close without saving" onConfirm={onClose} onClose={() => setConfirming(null)}><p>You have unsaved changes. Are you sure you want to close?</p></ConfirmDialog>}
    {confirming === 'save' && (
      <ConfirmDialog title="Save configuration" confirmLabel="Save" onConfirm={save} onClose={() => setConfirming(null)}>
        {missingRequired.length > 0 && <p>Warning: deleting required field(s) ({missingRequired.join(', ')}) will disable this component.</p>}
        <p>Predbat will restart automatically to apply changes. Continue?</p>
      </ConfirmDialog>
    )}
    <Modal title={`Edit ${componentName}`} onClose={close} footer={footer}>
      {error && <div className="config-message is-error" role="alert">{error}</div>}
      {notice && <div className="config-message" role="status">{notice}</div>}
      {!args && !error && <p className="config-empty">Loading…</p>}
      {args && !args.length && <p className="config-empty">No configurable settings for this component.</p>}
      {args && args.length > 0 && (
        <div className="config-fields">
          {args.map((arg) => {
            const state = fields[arg.config_key]
            if (!state) return null
            // The server withholds a secret's default; never print one even if it is sent
            const hasDefault = !arg.secret && arg.default !== null && arg.default !== undefined && arg.default !== ''
            return (
              <div className="config-field" key={arg.config_key}>
                <div className="config-label">
                  <span>{arg.config_key}</span>
                  {arg.required && <FontAwesomeIcon icon={faStar} className="config-required" title="Required" />}
                  {!arg.required && arg.required_or && <FontAwesomeIcon icon={faStar} className="config-required-or" title="At least one of these is required" />}
                  {hasDefault && <em>default: {String(arg.default)}</em>}
                </div>
                {renderInput(arg, state)}
                {fieldErrors[arg.config_key] && <span className="config-error">{fieldErrors[arg.config_key]}</span>}
              </div>
            )
          })}
          {args.some((arg) => arg.required || arg.required_or) && (
            <p className="config-legend">
              {args.some((arg) => arg.required) && <span><FontAwesomeIcon icon={faStar} className="config-required" /> required</span>}
              {args.some((arg) => !arg.required && arg.required_or) && <span><FontAwesomeIcon icon={faStar} className="config-required-or" /> at least one of these is required</span>}
            </p>
          )}
        </div>
      )}
    </Modal>
  </>)
}
