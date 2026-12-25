import { useEffect, useId, useState, type ReactNode } from 'react'

import { CUSTOM_TARIFF, describeCost, solarArray, solarSummary, totalKwp, type AnnualForm as Form, type AnnualSetup, type InstallCost, type SolarArray, type Tariff } from '../utils/annual'

type FormProps = { setup: AnnualSetup, form: Form, onChange: (form: Form) => void }

const COST_FIELDS: Array<[string, string, string]> = [
  ['battery_install_gbp', 'Battery install cost', '£'],
  ['battery_per_kwh_gbp', 'Battery cost per kWh', '£'],
  ['pv_minimum_gbp', 'Minimum solar install cost', '£'],
  ['pv_rate_small_gbp_per_kwp', 'Solar cost per kWp, small system (about 2 kWp)', '£'],
  ['pv_rate_medium_gbp_per_kwp', 'Solar cost per kWp, medium system (about 7 kWp)', '£'],
  ['pv_rate_large_gbp_per_kwp', 'Solar cost per kWp, large system (about 30 kWp)', '£'],
  ['predbat_annual_gbp', 'Predbat cost per year', '£']
]

type FieldProps = { label: string, value: string, onChange: (value: string) => void, unit?: string, numeric?: boolean, type?: string, placeholder?: string, help?: string }

function Field({ label, value, onChange, unit, numeric = true, type = 'text', placeholder, help }: FieldProps) {
  const id = useId()
  return (
    <div className="annual-field">
      <label htmlFor={id}>{label}</label>
      <span><input id={id} type={type} inputMode={numeric ? 'decimal' : undefined} autoComplete="off" spellCheck={false} placeholder={placeholder} value={value} aria-describedby={[unit && `${id}-unit`, help && `${id}-help`].filter(Boolean).join(' ') || undefined} onChange={(event) => onChange(event.target.value)} />{unit && <i className={unit === '£' ? 'is-before' : undefined} id={`${id}-unit`}>{unit}</i>}</span>
      {help && <small id={`${id}-help`}>{help}</small>}
    </div>
  )
}

function Select({ label, value, options, onChange }: { label: string, value: string, options: Array<[string, string]>, onChange: (value: string) => void }) {
  const id = useId()
  return (
    <div className="annual-field">
      <label htmlFor={id}>{label}</label>
      <select id={id} value={value} onChange={(event) => onChange(event.target.value)}>{options.map(([option, name]) => <option key={option} value={option}>{name}</option>)}</select>
    </div>
  )
}

function Section({ title, children }: { title: string, children: ReactNode }) {
  return <fieldset className="annual-card"><legend>{title}</legend>{children}</fieldset>
}

/** The install cost Predbat's own cost model gives, asked for once typing pauses. */
function useInstallCost(kwp: number, battery: string, quotedSolar: string, quotedTotal: string) {
  const [estimate, setEstimate] = useState('Estimating…')
  useEffect(() => {
    let active = true
    const timer = window.setTimeout(() => {
      const query = new URLSearchParams({ total_kwp: String(kwp), battery_kwh: battery, quoted_pv_gbp: quotedSolar, quoted_total_gbp: quotedTotal })
      fetch(`../annual_cost_preview?${query}`)
        .then((response) => response.ok ? response.json() as Promise<InstallCost> : Promise.reject(new Error(`HTTP ${response.status}`)))
        .then((cost) => { if (active) setEstimate(describeCost(cost)) })
        .catch(() => { if (active) setEstimate('The install cost could not be worked out.') })
    }, 300)
    return () => { active = false; window.clearTimeout(timer) }
  }, [kwp, battery, quotedSolar, quotedTotal])
  return estimate
}

/** Describe the home, its system and its tariffs for a year's simulation. */
export default function AnnualForm({ setup, form, onChange }: FormProps) {
  const { fields, checks, arrays } = form
  const set = (name: string) => (value: string) => onChange({ ...form, fields: { ...fields, [name]: value } })
  const field = (name: string, label: string, options: Partial<FieldProps> = {}) => <Field label={label} value={fields[name] ?? ''} onChange={set(name)} {...options} />
  const check = (name: keyof Form['checks'], label: string) => <label className="annual-check"><input type="checkbox" checked={checks[name]} onChange={(event) => onChange({ ...form, checks: { ...checks, [name]: event.target.checked } })} /> {label}</label>
  const setArray = (id: number, change: Partial<SolarArray>) => onChange({ ...form, arrays: arrays.map((array) => array.id === id ? { ...array, ...change } : array) })

  /** Pick a tariff. Its address is kept, so changing to Custom starts from it. */
  function tariff(side: 'import' | 'export', label: string, tariffs: Tariff[]) {
    const id = `tariff_${side}_id`
    const url = `tariff_${side}_url`
    return <>
      <Select label={label} value={fields[id]} options={tariffs.map((entry) => [entry.id, entry.name])} onChange={(value) => onChange({
        ...form, fields: { ...fields, [id]: value, ...(value === CUSTOM_TARIFF ? {} : { [url]: tariffs.find((entry) => entry.id === value)?.url ?? '' }) }
      })} />
      {fields[id] === CUSTOM_TARIFF && field(url, `${label} rates URL`, { numeric: false })}
    </>
  }

  const estimate = useInstallCost(totalKwp(arrays), fields.battery_size_kwh, fields.cost_quoted_pv_gbp, fields.cost_quoted_total_gbp)
  const solar = solarSummary(arrays, setup.solar_kwp_soft_limit)

  return (
    <div className="annual-form">
      {!setup.configured && <p className="annual-notice">Predbat isn’t configured yet, so these are <strong>example values</strong>. Edit them to match your home.</p>}
      {setup.warnings.map((warning) => <p className="annual-notice is-warning" key={warning}>{warning}</p>)}

      <div className="annual-cards">
        <Section title="Location and grid">
          {field('postcode', 'Postcode', { numeric: false })}
          {field('latitude', 'Latitude (instead of a postcode)')}
          {field('longitude', 'Longitude')}
          {field('export_limit_kw', 'Export limit', { unit: 'kW' })}
        </Section>

        <Section title="Battery">
          {field('battery_size_kwh', 'Usable capacity', { unit: 'kWh', help: 'Leave blank for no battery.' })}
          {field('battery_inverter_kw', 'Inverter size', { unit: 'kW' })}
          {check('battery_hybrid', 'Hybrid inverter')}
        </Section>

        <Section title="Solar">
          {arrays.map((array, index) => (
            <div className="annual-array" role="group" aria-label={`Solar array ${index + 1}`} key={array.id}>
              <header><strong>Array {index + 1}</strong><button type="button" className="annual-button" aria-label={`Remove array ${index + 1}`} onClick={() => onChange({ ...form, arrays: arrays.filter(({ id }) => id !== array.id) })}>Remove</button></header>
              <Select label="Describe this array by" value={array.mode} options={[['kwp', 'Peak power (kWp)'], ['panels', 'Number of panels']]} onChange={(mode) => setArray(array.id, { mode: mode as SolarArray['mode'] })} />
              {array.mode === 'kwp'
                ? <Field label="Peak power" unit="kWp" value={array.kwp} onChange={(kwp) => setArray(array.id, { kwp })} />
                : <><Field label="Number of panels" value={array.panels} onChange={(panels) => setArray(array.id, { panels })} /><Field label="Power of each panel" unit="W" value={array.panel_watts} onChange={(watts) => setArray(array.id, { panel_watts: watts })} /></>}
              <Field label="Pitch" unit="degrees" value={array.declination} onChange={(declination) => setArray(array.id, { declination })} />
              <Field label="Azimuth (180 is south)" unit="degrees" value={array.azimuth} onChange={(azimuth) => setArray(array.id, { azimuth })} />
            </div>
          ))}
          <p className="annual-note">{arrays.length ? solar.total : 'No solar arrays, so the battery is modelled on its own.'}</p>
          {solar.hints.map((hint) => <p className="annual-notice is-warning" role="status" key={hint}>{hint}</p>)}
          <button type="button" className="annual-button" onClick={() => onChange({ ...form, arrays: [...arrays, solarArray()] })}>Add {arrays.length ? 'another' : 'an'} array</button>
        </Section>

        <Section title="Electricity use">
          <label className="annual-check"><input type="radio" name="load_source" checked={fields.load_source !== 'octopus'} onChange={() => set('load_source')('manual')} /> Enter my usage</label>
          <label className="annual-check"><input type="radio" name="load_source" checked={fields.load_source === 'octopus'} onChange={() => set('load_source')('octopus')} /> Import from Octopus</label>
          {fields.load_source === 'octopus' ? <>
            {field('load_octopus_api_key', 'Octopus API key', { numeric: false, type: 'password', placeholder: setup.octopus.api_key ? 'Using the saved key' : '' })}
            {field('load_octopus_account_id', 'Account ID', { numeric: false })}
            <p className="annual-note">Your meter readings already include any car charging.</p>
            <p className="annual-notice is-warning"><strong>Only use this if you don’t already have solar or a battery.</strong> Octopus reports what you bought from the grid, not what your home used. If you already generate or store electricity, that has been taken off these readings, so the same saving would be counted twice. With an existing system, enter your total yearly usage instead.</p>
            {setup.configured && <p className="annual-notice is-warning"><strong>Your Predbat setup already has solar or a battery</strong>, so these readings will be lower than what your home really uses. Enter your yearly usage instead.</p>}
          </> : <>
            {field('load_annual_kwh', 'Yearly usage', { unit: 'kWh' })}
            <Select label="Usage pattern" value={fields.load_shape} options={[['flat', 'About the same through the day'], ['night', 'More at night'], ['day', 'More during the day']]} onChange={set('load_shape')} />
            {field('load_car_charging_kwh', 'Car charging per year (0 for none)', { unit: 'kWh' })}
            {field('load_car_rate_kw', 'Charger power', { unit: 'kW' })}
          </>}
        </Section>

        <Section title="Tariff">
          {tariff('import', 'Import tariff', setup.import_tariffs)}
          {tariff('export', 'Export tariff', setup.export_tariffs)}
          {field('tariff_dno_region', 'Octopus region letter', { numeric: false })}
          {field('tariff_standing_charge', 'Standing charge', { unit: 'p/day' })}
          {/* No Custom here: this asks what a home with no system would otherwise be on */}
          <Select label="Import tariff without solar or a battery" value={fields.baseline_tariff_id} options={setup.import_tariffs.filter(({ id }) => id !== CUSTOM_TARIFF).map(({ id, name }) => [id, name])} onChange={set('baseline_tariff_id')} />
          <p className="annual-note">Used only to price a home with no system. That home wouldn’t be on a battery tariff, so the price cap is a sensible choice.</p>
        </Section>

        <Section title="System cost">
          <p className="annual-estimate" role="status">{estimate}</p>
          <p className="annual-note">This is based on typical UK install prices. If you have a real quote, enter it here, or leave a box at 0 to keep the estimate.</p>
          {field('cost_quoted_total_gbp', 'Quoted price for solar and battery', { unit: '£' })}
          {field('cost_quoted_pv_gbp', 'Quoted price for solar only', { unit: '£' })}
          <p className="annual-note">The battery price is taken as the difference between the two. The solar-only price is used for the solar-only payback.</p>
        </Section>
      </div>

      <details className="annual-card">
        <summary>Advanced</summary>
        <div className="annual-advanced">
          <div>
            {field('year', 'Year to model', { help: 'Leave blank for the most recent complete year.' })}
            {field('samples_per_month', 'Days sampled per month')}
            {field('pv10_derate_fallback', 'P10 fallback derate')}
            {arrays.map((array, index) => <Field key={array.id} label={`Array ${index + 1} efficiency`} value={array.efficiency} onChange={(efficiency) => setArray(array.id, { efficiency })} />)}
            {check('fast_mode', 'Fast mode')}
            <p className="annual-note">Plans March, June, September and December and estimates the other months from the year’s solar output, which is about 2.5 times quicker. Yearly totals and payback stay close, but single months are approximate. A tariff whose prices move too much from day to day is still planned in full.</p>
            {check('debug', 'Save plans for debugging')}
            <p className="annual-note">Keeps the plan for each sampled day so you can look at it with the results. This makes the saved run much larger.</p>
          </div>
          <div>{COST_FIELDS.map(([name, label, unit]) => <Field key={name} label={label} unit={unit} value={fields[`cost_${name}`] ?? ''} onChange={set(`cost_${name}`)} />)}</div>
        </div>
      </details>
    </div>
  )
}
