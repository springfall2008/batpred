import { useId, useState, type ReactNode } from 'react'
import type { ThemePreference } from './theme'
import { useMediaQuery } from '../hooks/useMediaQuery'
import { planOptionsChanged } from '../hooks/usePlanOptionsChange'
import { PHONE_QUERY, PLAN_COLUMNS, PLAN_COLUMNS_KEY, planColumnChoices, savedPlanColumns, storedPlanOption, type PlanOption, type PlanOptionKey } from '../utils/plan'
import './DisplayOptions.css'

export type Appearance = {
  theme: ThemePreference
  setTheme: (theme: ThemePreference) => void
  layout: 'side' | 'horizontal'
  setLayout: (layout: 'side' | 'horizontal') => void
  textSize: 'standard' | 'large'
  setTextSize: (size: 'standard' | 'large') => void
}

/** One option of several, as a row of buttons. */
export function Choice<T extends string>({ label, help, value, options, onChange }: { label: string; help?: ReactNode; value: T; options: readonly (readonly [T, string])[]; onChange: (value: T) => void }) {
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

/** Save a plan option in this browser. Only for a real choice: a saved default would stay when the default changes. */
function saveChoice(key: string, value: string) {
  try {
    localStorage.setItem(key, value)
  } catch {
    // Browsers may disable storage; nothing else can keep the choice
  }
  planOptionsChanged()
}

/** Tick the Detailed Plan columns to show. */
function VisibleColumns() {
  const helpId = useId()
  const [saved, setSaved] = useState(savedPlanColumns)
  const choices = planColumnChoices(useMediaQuery(PHONE_QUERY), saved)

  function show(key: string, shown: boolean) {
    const next = { ...saved, [key]: shown }
    setSaved(next)
    saveChoice(PLAN_COLUMNS_KEY, JSON.stringify(next))
  }

  return (
    <fieldset className="theme-columns" aria-describedby={helpId}>
      <legend>Visible columns</legend>
      <div>
        {PLAN_COLUMNS.map(({ key, label }) => <label key={key}><input type="checkbox" checked={choices[key]} onChange={(event) => show(key, event.target.checked)} />{label}</label>)}
      </div>
      <small id={helpId}>Time, Action, Import, Load, Target, SOC and Total always show. Phones leave out PV, Car, iBoost and CO₂ until you tick them, to keep the text large, although their cards show PV. Car, iBoost and CO₂ only appear when Predbat is set up for them. Battery kW and Grid kW are the average power in each slot, and only show for planned or simulated slots, not recorded ones.</small>
    </fieldset>
  )
}

/** The value and change handler of a plan option, for its Choice. */
function usePlanOption<K extends PlanOptionKey>(key: K) {
  const [value, setValue] = useState(() => storedPlanOption(key))
  const onChange = (next: PlanOption<K>) => {
    setValue(next)
    saveChoice(key, next)
  }
  return { value, onChange }
}

/** Tick the parts of the Plan page to show above the Detailed Plan. */
function VisibleSections() {
  const helpId = useId()
  const summary = usePlanOption('predbat-plan-summary')
  const timeline = usePlanOption('predbat-plan-timeline')
  return (
    <fieldset className="theme-columns" aria-describedby={helpId}>
      <legend>Visible sections</legend>
      <div>
        {([['Plan Summary', summary], ['Plan Timeline', timeline]] as const).map(([label, { value, onChange }]) => <label key={label}><input type="checkbox" checked={value === 'on'} onChange={(event) => onChange(event.target.checked ? 'on' : 'off')} />{label}</label>)}
      </div>
      <small id={helpId}>Untick them to start the Plan page with the Detailed Plan. The Dashboard keeps its Plan Summary.</small>
    </fieldset>
  )
}

/** The Detailed Plan's display options, on the Theme & UI page and in the plan's settings dialog. `offerDebug` and `offerSections` are off where those options have no effect. */
export function PlanOptions({ offerDebug = true, offerSections = true }: { offerDebug?: boolean; offerSections?: boolean }) {
  const debug = usePlanOption('predbat-plan-debug')
  const view = usePlanOption('predbat-plan-view')
  const colours = usePlanOption('predbat-plan-colours')
  const rowHeight = usePlanOption('predbat-plan-row-height')
  const tableWidth = usePlanOption('predbat-plan-table-width')
  const phoneLayout = usePlanOption('predbat-plan-phone-layout')
  return (
    <div className="plan-options">
      <p>Options for the Detailed Plan. They apply straight away and are saved on this device only.</p>
      {offerDebug && <Choice label="Show debug" help={<>Adds the figures behind Predbat's decisions to the live plan: import and export rates after losses, the 10% PV and load forecasts, and, except on phones using Fit to width, the Clip and XLoad columns. They always show while the <strong>HTML Plan Debug</strong> setting is on.</>} {...debug} options={[['off', 'Off'], ['on', 'On']]} />}
      <Choice label="View" help={<><strong>Table</strong> fits the most slots on the screen. <strong>Cards</strong> puts each slot in its own box with larger text, on two or more lines on phones.</>} {...view} options={[['table', 'Table'], ['cards', 'Cards']]} />
      <Choice label="Plan colours" help="Show each slot's colours in the Detailed Plan by filling the whole cell, as dots beside the values, or by underlining the values." {...colours} options={[['cells', 'Cells'], ['dots', 'Dots'], ['underline', 'Underline']]} />
      {offerSections && <VisibleSections />}
      <VisibleColumns />
      <Choice label="Row height" help="Compact makes the Detailed Plan's rows shorter, so more of the day fits on the screen." {...rowHeight} options={[['comfortable', 'Comfortable'], ['compact', 'Compact']]} />
      <Choice label="Table width on desktop" help={<>For screens wider than 1024 px. <strong>Fit content</strong> makes the Detailed Plan only as wide as its columns need, and <strong>Fit page</strong> stretches it across the page.</>} {...tableWidth} options={[['content', 'Fit content'], ['page', 'Fit page']]} />
      {view.value === 'table' && <Choice label="Layout on phones and tablets" help={<>How the Table view fits screens up to 1024 px wide. <strong>Fit to width</strong> shrinks the whole table to fit, and you can pinch to enlarge it. <strong>Scroll</strong> keeps full size and scrolls sideways.</>} {...phoneLayout} options={[['fit', 'Fit to width'], ['scroll', 'Scroll']]} />}
    </div>
  )
}
