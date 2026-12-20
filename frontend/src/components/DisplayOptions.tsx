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

function Choice<T extends string>({ label, value, options, onChange }: { label: string; value: T; options: readonly (readonly [T, string])[]; onChange: (value: T) => void }) {
  return (
    <div className="theme-choice">
      <span>{label}</span>
      <div role="group" aria-label={label}>
        {options.map(([option, text]) => <button type="button" key={option} aria-pressed={value === option} onClick={() => onChange(option)}>{text}</button>)}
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
  return (
    <section id="plan-options" className="theme-section">
      <h2>Plan</h2>
      <p>Choose how the Detailed Plan shows each slot's colours. This applies straight away, on this device only.</p>
      <Choice label="Plan colours" value={colourStyle} options={[['dots', 'Dots'], ['cells', 'Cells']]} onChange={setColourStyle} />
    </section>
  )
}
