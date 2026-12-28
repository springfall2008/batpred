import { useId, type ReactNode } from 'react'
import type { ThemePreference } from './theme'
import { useStoredState } from '../hooks/useStoredState'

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
const PLAN_POWER_COLUMNS = ['off', 'on'] as const

function Choice<T extends string>({ label, help, value, options, onChange }: { label: string; help?: ReactNode; value: T; options: readonly (readonly [T, string])[]; onChange: (value: T) => void }) {
  const helpId = useId()
  return (
    <div className="theme-choice">
      <span className="theme-choice-label">{label}{help && <small id={helpId}>{help}</small>}</span>
      <div role="group" aria-label={label} aria-describedby={help ? helpId : undefined}>
        {options.map(([option, text]) => <button type="button" className="button" key={option} aria-pressed={value === option} onClick={() => onChange(option)}>{text}</button>)}
      </div>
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

/** Plan page display options. */
export function PlanOptions() {
  // The plan tables read the same key when they mount
  const [colourStyle, setColourStyle] = useStoredState('predbat-plan-colour-style', 'dots', PLAN_COLOUR_STYLES)
  const [phoneLayout, setPhoneLayout] = useStoredState('predbat-plan-phone-layout', 'fit', PLAN_PHONE_LAYOUTS)
  const [powerColumns, setPowerColumns] = useStoredState('predbat-plan-power-columns', 'off', PLAN_POWER_COLUMNS)
  return (
    <section id="plan-options" className="theme-section">
      <h2>Plan</h2>
      <p>Options for the Plan page. They apply straight away and are saved on this device only.</p>
      <Choice label="Plan colours" help="Show each slot's colours in the Detailed Plan as dots beside the values, or fill the whole cell." value={colourStyle} options={[['dots', 'Dots'], ['cells', 'Cells']]} onChange={setColourStyle} />
      <Choice label="Power columns" help="Add the average battery and grid power in each slot to the Detailed Plan. Compact leaves them out." value={powerColumns} options={[['off', 'Off'], ['on', 'On']]} onChange={setPowerColumns} />
      <Choice label="On phones and tablets" help={<>How the Detailed Plan fits screens up to 1024 px wide. <strong>Fit to width</strong> shrinks the whole table to fit, <strong>Compact</strong> shows only Time, Action, Import, Export, SOC, Cost and Total, and <strong>Scroll</strong> keeps full size and scrolls sideways.</>} value={phoneLayout} options={[['fit', 'Fit to width'], ['compact', 'Compact'], ['scroll', 'Scroll']]} onChange={setPhoneLayout} />
    </section>
  )
}
