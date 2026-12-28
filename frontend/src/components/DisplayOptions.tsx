import { useId, useState, type ReactNode } from 'react'
import type { ThemePreference } from './theme'
import { useStoredState } from '../hooks/useStoredState'
import { PLAN_COLUMNS, PLAN_COLUMNS_KEY, planColumnChoices } from '../utils/plan'

export type Appearance = {
  theme: ThemePreference
  setTheme: (theme: ThemePreference) => void
  layout: 'side' | 'horizontal'
  setLayout: (layout: 'side' | 'horizontal') => void
  textSize: 'standard' | 'large'
  setTextSize: (size: 'standard' | 'large') => void
}

const PLAN_COLOUR_STYLES = ['dots', 'cells'] as const
const PLAN_PHONE_LAYOUTS = ['fit', 'compact', 'scroll'] as const

function Choice<T extends string>({ label, help, value, options, onChange }: { label: string; help?: ReactNode; value: T; options: readonly (readonly [T, string])[]; onChange: (value: T) => void }) {
  const helpId = useId()
  return (
    <div className={help ? 'theme-choice is-stacked' : 'theme-choice'}>
      <span>{label}</span>
      <div role="group" aria-label={label} aria-describedby={help ? helpId : undefined}>
        {options.map(([option, text]) => <button type="button" className="button" key={option} aria-pressed={value === option} onClick={() => onChange(option)}>{text}</button>)}
      </div>
      {help && <small id={helpId}>{help}</small>}
    </div>
  )
}

/** Light, dark or auto, and side or top navigation: per browser, applied straight away. */
export function AppearanceOptions({ theme, setTheme, layout, setLayout, textSize, setTextSize }: Appearance) {
  return (
    <section id="appearance" className="theme-section">
      <h2>Appearance</h2>
      <p>These apply straight away, on this device only.</p>
      <Choice label="Mode" value={theme} options={[['light', 'Light'], ['dark', 'Dark'], ['auto', 'Auto']]} onChange={setTheme} />
      <Choice label="Menu" value={layout} options={[['horizontal', 'Top'], ['side', 'Side']]} onChange={setLayout} />
      <Choice label="Text size" value={textSize} options={[['standard', 'Standard'], ['large', 'Large']]} onChange={setTextSize} />
    </section>
  )
}

/** Tick the Detailed Plan columns to show. */
function VisibleColumns() {
  const helpId = useId()
  const [choices, setChoices] = useState(() => {
    try {
      return planColumnChoices(localStorage.getItem(PLAN_COLUMNS_KEY))
    } catch {
      return planColumnChoices(null)
    }
  })

  function show(key: string, shown: boolean) {
    const next = { ...choices, [key]: shown }
    setChoices(next)
    try {
      localStorage.setItem(PLAN_COLUMNS_KEY, JSON.stringify(next))
    } catch {
      // Browsers may disable storage; the choice then lasts until the page is left
    }
  }

  return (
    <fieldset className="theme-columns" aria-describedby={helpId}>
      <legend>Visible columns</legend>
      <div>
        {PLAN_COLUMNS.map(({ key, label }) => <label key={key}><input type="checkbox" checked={choices[key]} onChange={(event) => show(key, event.target.checked)} />{label}</label>)}
      </div>
      <small id={helpId}>Time, Action, Import, Load, Target, SOC and Total always show. Car, iBoost and CO₂ only appear when Predbat is set up for them. Battery kW and Grid kW are the average power in each slot, and aren't available in History.</small>
    </fieldset>
  )
}

/** Plan page display options. */
export function PlanOptions() {
  // The plan tables read the same key when they mount
  const [colourStyle, setColourStyle] = useStoredState('predbat-plan-colour-style', 'dots', PLAN_COLOUR_STYLES)
  const [phoneLayout, setPhoneLayout] = useStoredState('predbat-plan-phone-layout', 'fit', PLAN_PHONE_LAYOUTS)
  return (
    <section id="plan-options" className="theme-section">
      <h2>Plan</h2>
      <p>Options for the Plan page. They apply straight away and are saved on this device only.</p>
      <Choice label="Plan colours" help="Show each slot's colours in the Detailed Plan as dots beside the values, or fill the whole cell." value={colourStyle} options={[['dots', 'Dots'], ['cells', 'Cells']]} onChange={setColourStyle} />
      <VisibleColumns />
      <Choice label="Layout on phones and tablets" help={<>How the Detailed Plan fits screens up to 1024 px wide. <strong>Fit to width</strong> shrinks the whole table to fit, <strong>Compact</strong> shows only Time, Action, Import, SOC and Total, plus Export and Cost if they are ticked above, and <strong>Scroll</strong> keeps full size and scrolls sideways.</>} value={phoneLayout} options={[['fit', 'Fit to width'], ['compact', 'Compact'], ['scroll', 'Scroll']]} onChange={setPhoneLayout} />
    </section>
  )
}
