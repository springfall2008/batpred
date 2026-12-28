import { useId, useState, type ReactNode } from 'react'
import type { ThemePreference } from './theme'
import { resolveStoredValue } from '../hooks/useStoredState'
import { chosenPhoneLayout, PHONE_QUERY, type PhoneLayout, PLAN_COLUMNS, PLAN_COLUMNS_KEY, planColumnChoices } from '../utils/plan'

export type Appearance = {
  theme: ThemePreference
  setTheme: (theme: ThemePreference) => void
  layout: 'side' | 'horizontal'
  setLayout: (layout: 'side' | 'horizontal') => void
  textSize: 'standard' | 'large'
  setTextSize: (size: 'standard' | 'large') => void
}

const PLAN_COLOUR_STYLES = ['cells', 'dots'] as const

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

/** Save a choice in this browser. Only for a real choice: a saved default would stay when the default changes. */
function saveChoice(key: string, value: string) {
  try {
    localStorage.setItem(key, value)
  } catch {
    // Browsers may disable storage; nothing else can keep the choice
  }
}

/** Tick the Detailed Plan columns to show. */
function VisibleColumns() {
  const helpId = useId()
  const [choices, setChoices] = useState(planColumnChoices)

  function show(key: string, shown: boolean) {
    const next = { ...choices, [key]: shown }
    setChoices(next)
    saveChoice(PLAN_COLUMNS_KEY, JSON.stringify(next))
  }

  return (
    <fieldset className="theme-columns" aria-describedby={helpId}>
      <legend>Visible columns</legend>
      <div>
        {PLAN_COLUMNS.map(({ key, label }) => <label key={key}><input type="checkbox" checked={choices[key]} onChange={(event) => show(key, event.target.checked)} />{label}</label>)}
      </div>
      <small id={helpId}>Time, Action, Import, Load, Target, SOC and Total always show, except that Compact leaves out Load and Target. Car, iBoost and CO₂ only appear when Predbat is set up for them. Battery kW and Grid kW are the average power in each slot, and only show for planned or simulated slots, not recorded ones.</small>
    </fieldset>
  )
}

/** Plan page display options. */
export function PlanOptions() {
  // The plan tables read the same key when they mount
  // Not the old 'predbat-plan-colour-style' key: opening this page saved its default, dots, there even when nobody chose it
  const [colourStyle, setColourStyle] = useState(() => {
    try {
      return resolveStoredValue(localStorage.getItem('predbat-plan-colours'), 'cells', PLAN_COLOUR_STYLES)
    } catch {
      return 'cells'
    }
  })
  const [chosenLayout, setChosenLayout] = useState(chosenPhoneLayout)
  const phoneLayout = chosenLayout ?? (window.matchMedia(PHONE_QUERY).matches ? 'compact' : 'fit')
  const chooseColours = (style: typeof colourStyle) => {
    setColourStyle(style)
    saveChoice('predbat-plan-colours', style)
  }
  const chooseLayout = (layout: PhoneLayout) => {
    setChosenLayout(layout)
    saveChoice('predbat-plan-small-screen-layout', layout)
  }
  return (
    <section id="plan-options" className="theme-section">
      <h2>Plan</h2>
      <p>Options for the Plan page. They apply straight away and are saved on this device only.</p>
      <Choice label="Plan colours" help="Show each slot's colours in the Detailed Plan by filling the whole cell, or as dots beside the values." value={colourStyle} options={[['cells', 'Cells'], ['dots', 'Dots']]} onChange={chooseColours} />
      <VisibleColumns />
      <Choice label="Layout on phones and tablets" help={<>How the Detailed Plan fits screens up to 1024 px wide. <strong>Compact</strong> shows only Time, Action, Import, SOC and Total, plus Export and Cost if they are ticked above and Billed in History, <strong>Fit to width</strong> shrinks the whole table to fit, and you can pinch to enlarge it, and <strong>Scroll</strong> keeps full size and scrolls sideways. Until you choose, phones use Compact and wider screens use Fit to width.</>} value={phoneLayout} options={[['compact', 'Compact'], ['fit', 'Fit to width'], ['scroll', 'Scroll']]} onChange={chooseLayout} />
    </section>
  )
}
