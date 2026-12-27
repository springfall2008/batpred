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

const PLAN_COLOUR_STYLES = ['cells', 'dots'] as const
const PLAN_PHONE_LAYOUTS = ['fit', 'compact', 'scroll'] as const

function Choice<T extends string>({ label, value, options, onChange }: { label: string; value: T; options: readonly (readonly [T, string])[]; onChange: (value: T) => void }) {
  return (
    <div className="theme-choice">
      <span>{label}</span>
      <div role="group" aria-label={label}>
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
  // Not the old 'predbat-plan-colour-style' key: opening this page saved its default, dots, there even when nobody chose it
  const [colourStyle, setColourStyle] = useStoredState('predbat-plan-colours', 'cells', PLAN_COLOUR_STYLES)
  const [phoneLayout, setPhoneLayout] = useStoredState('predbat-plan-phone-layout', 'fit', PLAN_PHONE_LAYOUTS)
  return (
    <section id="plan-options" className="theme-section">
      <h2>Plan</h2>
      <p>Choose how the Detailed Plan shows each slot's colours, and how it fits a phone or tablet screen (up to 1024 px wide): <strong>Fit to width</strong> shrinks the whole table to fit, and you can pinch to enlarge it, <strong>Compact</strong> shows only Time, Action, Import, Export, SOC, Cost and Total, and <strong>Scroll</strong> keeps full size and scrolls sideways. These apply on this device only.</p>
      <Choice label="Plan colours" value={colourStyle} options={[['cells', 'Cells'], ['dots', 'Dots']]} onChange={setColourStyle} />
      <Choice label="On phones and tablets" value={phoneLayout} options={[['fit', 'Fit to width'], ['compact', 'Compact'], ['scroll', 'Scroll']]} onChange={setPhoneLayout} />
    </section>
  )
}
