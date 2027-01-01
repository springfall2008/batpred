import Popup, { anchorToParent } from './Popup'
import { Fragment, useEffect, useId, useLayoutEffect, useState, useRef, type CSSProperties, type ReactNode } from 'react'
import { flushSync } from 'react-dom'

import { FontAwesomeIcon } from '@fortawesome/react-fontawesome'

import {
  faArrowDown,
  faArrowUp,
  faArrowsUpDown,
  faBatteryThreeQuarters,
  faBolt,
  faCamera,
  faCar,
  faCircleInfo,
  faClock,
  faCloudBolt,
  faCrosshairs,
  faDownload,
  faGaugeSimpleHigh,
  faGear,
  faFlag,
  faHouse,
  faListCheck,
  faPlay,
  faSolarPanel,
  faCheck,
  faChevronDown,
  faRotateLeft
} from '@fortawesome/free-solid-svg-icons'

import type { IconDefinition } from '@fortawesome/fontawesome-svg-core'

import { PlanOptions } from './DisplayOptions'
import Modal from './Modal'
import PlanImageDialog from './PlanImageDialog'
import NordPoolIcon from './NordPoolIcon'
import SnailIcon from './SnailIcon'
import { getRateSource } from './rateSource'

import type { DebugSnapshot, Plan, PlanOverrides } from '../types/plan'
import { formatMajorCurrency, formatMajorNumber, formatTwoDecimals, resolveCurrencySymbols } from '../utils/currency'
import { parseNumberInput } from '../utils/numberInput'
import { formatPlanTime, planDateKey, resolvePlanTimeZone } from '../utils/planTime'
import {
  getActionLabel,
  getActionType,
  getCurtailLabel,
  getEffectivePlanState,
  hasCarHoldBeforeExport,
  DEFAULT_SOC_BOUNDARIES,
  getSocColour,
  pastSlotClickOpensExplanation,
  debugSnapshotAt,
  storedPlanOption,
  PHONE_QUERY,
  pinchToZoom,
  pickBatchSlot,
  scenarioText,
  planColumnChoices,
  slotStarts,
  OVERRIDE_LIMIT_MS,
  type ActionType,
  type SlotBatch,
  type SocBoundaries
} from '../utils/plan'
import { useMediaQuery } from '../hooks/useMediaQuery'
import { usePlanOptionsChange } from '../hooks/usePlanOptionsChange'
import { getActionIcon } from './planActionIcon'

import './PlanTable.css'

const SMALL_SCREEN_QUERY = '(max-width: 1024px)'

/** The values that go one above the other on a phone's cards, left to right. Any others follow in slim lines of two. */
const CARD_PAIRS = [['import', 'export'], ['pv', 'load'], ['soc', 'target'], ['cost', 'total']]

/** Names of the values on a small screen's cards, by column. */
const CARD_LABELS: Record<string, string> = {
  import: 'Import', export: 'Export', pv: 'PV', load: 'Load', clip: 'Clip', xload: 'XLoad', car: 'Car', iboost: 'iBoost', 'battery-power': 'Batt kW', 'grid-power': 'Grid kW',
  target: 'Target', soc: 'SOC', cost: 'Cost', billed: 'Billed', 'billing-diff': 'Diff', total: 'Total', co2: 'CO₂ g', 'co2-total': 'CO₂ kg', snapshot: 'Debug'
}

type PlanTableProps = {
  plan: Plan
  overrides: PlanOverrides
  debugEnabled: boolean
  readOnly?: boolean
  onOverrideSubmitted: () => void
  /** Battery colour boundaries from UI Settings; the theme defaults when absent. */
  socBoundaries?: SocBoundaries
  /** Whether the settings dialog offers Show debug: only for a plan whose debugEnabled follows it. */
  offerDebug?: boolean
  /** The tariff this plan is for, to tell saved images apart where a page shows several. */
  tariff?: string
  /** Offer Visible sections in the plan's settings: only the Plan page has them. */
  offerSections?: boolean
  /** Retained debug history, linked from the slots it was taken in (the History view) */
  debugSnapshots?: DebugSnapshot[]
}

type PlanRow = Plan['rows'][number]

const RATE_EVENT_DETAILS: Record<string, { label: string; description: string; colour: string }> = {
  octopus_power_down: {
    label: 'Power Down',
    description: 'Octopus Power Down / Saving Session: Predbat has applied the joined session reward to this slot.',
    colour: 'power-down'
  },
  octopus_power_up: {
    label: 'Power Up',
    description: 'Octopus Power Up / free electricity session: Predbat has applied the event rate to this slot.',
    colour: 'power-up'
  },
  octopus_happy_hour: {
    label: 'Happy Hour',
    description: 'Octopus Weekend Happy Hour: Predbat has applied the free electricity rate to this slot.',
    colour: 'power-up'
  },
  octopus_free_electricity: {
    label: 'Free electricity',
    description: 'Free electricity session.',
    colour: 'power-up'
  },
  axle_import: {
    label: 'Axle import',
    description: 'Axle import event: Predbat has applied the event reward to this slot.',
    colour: 'axle-import'
  },
  axle_export: {
    label: 'Axle export',
    description: 'Axle export event: Predbat has applied the event reward to this slot.',
    colour: 'axle-export'
  },
  axle_event: {
    label: 'Axle event',
    description: 'Axle VPP event: Predbat has applied the event reward to this slot.',
    colour: 'axle-event'
  },
  energy_event: {
    label: 'Energy event',
    description: 'A joined energy event has adjusted this slot’s rate.',
    colour: 'generic'
  }
}

function cellColour(colour?: string): CSSProperties | undefined {
  // Predbat sends white when there is nothing to mark
  if (!colour || colour === '#FFFFFF') return undefined
  // Very high carbon's dark red is too dark for the text at full strength
  return { '--plan-cell-colour': colour, ...(colour === '#8B0000' && { '--plan-cell-strength': '40%' }) } as CSSProperties
}


type OverrideAction =
  | 'Manual Demand'
  | 'Manual Charge'
  | 'Manual Export'
  | 'Manual Freeze Charge'
  | 'Manual Freeze Export'

const OVERRIDE_OPTIONS: {
  action: OverrideAction
  label: string
  type: ActionType
  tone?: 'charge' | 'export'
}[] = [
    {
      action: 'Manual Demand',
      label: 'Demand',
      type: 'demand'
    },
    {
      action: 'Manual Charge',
      label: 'Charge',
      type: 'charge',
      tone: 'charge'
    },
    {
      action: 'Manual Export',
      label: 'Export',
      type: 'export',
      tone: 'export'
    },
    {
      action: 'Manual Freeze Charge',
      label: 'Freeze Charge',
      type: 'freeze-charge',
      tone: 'charge'
    },
    {
      action: 'Manual Freeze Export',
      label: 'Freeze Export',
      type: 'freeze-export',
      tone: 'export'
    }
  ]

function getManualOverride(slotMinute: number, overrides: PlanOverrides): OverrideAction | null {
  if (overrides.manual_charge_times.includes(slotMinute)) {
    return 'Manual Charge'
  }

  if (overrides.manual_export_times.includes(slotMinute)) {
    return 'Manual Export'
  }

  if (overrides.manual_demand_times.includes(slotMinute)) {
    return 'Manual Demand'
  }

  if (overrides.manual_freeze_charge_times.includes(slotMinute)) {
    return 'Manual Freeze Charge'
  }

  if (overrides.manual_freeze_export_times.includes(slotMinute)) {
    return 'Manual Freeze Export'
  }

  return null
}

function formatOverrideTime(value: string, timezone?: string) {
  // Predbat parses overrides as local wall time. Preserve the row's clock when Intl cannot resolve its zone.
  if (!resolvePlanTimeZone(timezone)) {
    value = value.replace(/[+-]\d{2}:?\d{2}$/, 'Z')
    timezone = 'UTC'
  }
  return `${formatPlanTime(value, timezone, { weekday: 'short' })} ${formatTime(value, timezone)}`
}

export function buildOverrideForm(time: string | string[], timezone: string | undefined, action: string) {
  const formData = new FormData()
  formData.append('time', [time].flat().map((item) => formatOverrideTime(item, timezone)).join(','))
  formData.append('action', action)
  return formData
}

type RateType = 'import' | 'export'

function getManualRateOverride(slotMinute: number, type: RateType, overrides: PlanOverrides) {
  const rates = type === 'import' ? overrides.manual_import_rates : overrides.manual_export_rates

  return rates.find((override) => override.minutes === slotMinute) ?? null
}

type CellEditorOptions = {
  row: PlanRow
  timezone?: string
  isPast: boolean
  open: boolean
  onToggle: () => void
  onClose: () => void
  onOverrideSubmitted: () => void
  /** A save failed after its box was closed, so the box cannot show the error. */
  onSaveFailed: (message: string) => void
  /** What a failed save could not update, for the error message. */
  subject: string
}

/** Closing a box drops keyboard focus to the page, so give it back to the button that opened it. */
function returnFocus(control?: Element | null) {
  // Someone typing elsewhere in Home Assistant, outside this frame, must keep the keyboard
  if (!document.hasFocus()) return
  const active = document.activeElement
  // Saving disables the box's buttons, which has already dropped focus to the page
  if (active === document.body || control?.contains(active)) control?.querySelector('button')?.focus({ preventScroll: true })
}

/** Open, close and save behaviour shared by the rate, load and target boxes. */
function useCellEditor({ row, timezone, isPast, open, onToggle, onClose, onOverrideSubmitted, onSaveFailed, subject }: CellEditorOptions) {
  const [value, setValue] = useState('')
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const controlRef = useRef<HTMLDivElement | null>(null)
  const inputRef = useRef<HTMLInputElement | null>(null)
  const openRef = useRef(open)
  const errorId = useId()

  // A failed save disabled the input, which dropped keyboard focus to the page
  useEffect(() => {
    if (error && document.hasFocus() && document.activeElement === document.body) inputRef.current?.focus()
  }, [error])

  useEffect(() => {
    openRef.current = open

    if (!open) {
      return
    }

    function handlePointerDown(event: PointerEvent) {
      if (controlRef.current && !controlRef.current.contains(event.target as Node)) {
        onClose()
      }
    }

    function handleKeyDown(event: KeyboardEvent) {
      if (event.key === 'Escape') {
        returnFocus(controlRef.current)
        onClose()
      }
    }

    document.addEventListener('pointerdown', handlePointerDown)
    document.addEventListener('keydown', handleKeyDown)

    return () => {
      document.removeEventListener('pointerdown', handlePointerDown)
      document.removeEventListener('keydown', handleKeyDown)
    }
  }, [open, onClose])

  function toggleEditor(initialValue: number) {
    if (isPast) {
      return
    }

    if (open) {
      onToggle()
      return
    }

    // The input must be focused within this tap gesture for mobile browsers
    // to show their keyboard. Flush the sheet into the DOM first.
    flushSync(() => {
      setValue(String(initialValue))
      setError(null)
      onToggle()
    })
    inputRef.current?.focus()
  }

  /** Predbat calls the value "rate" for every kind of override. An error names what was being changed. */
  async function sendOverride(action: string, rate: number, changing = subject) {
    setSaving(true)
    setError(null)

    const formData = buildOverrideForm(row.time, timezone, action)
    formData.append('rate', String(rate))

    try {
      const response = await fetch('../rate_override', {
        method: 'POST',
        body: formData
      })
      const result = (await response.json()) as { success?: boolean; message?: string }

      if (!response.ok || result.success === false) {
        throw new Error(result.message || `HTTP ${response.status}`)
      }

      // onClose() closes whichever box is open, and another may have been opened during the save
      if (openRef.current) {
        returnFocus(controlRef.current)
        onClose()
      }

      /*
       * App immediately refreshes status.
       * Predbat then recalculates and the global
       * calculating overlay takes over.
       */
      onOverrideSubmitted()
    } catch (error) {
      const message = error instanceof Error ? error.message : 'Unknown error'
      setError(`Unable to update ${changing}: ${message}`)
      if (!openRef.current) onSaveFailed(`Unable to update ${changing}: ${message}`)
    } finally {
      setSaving(false)
    }
  }

  // Ties the message to the input it is about
  const inputErrorProps = error ? { 'aria-invalid': true, 'aria-describedby': errorId } : {}

  return { value, setValue, saving, error, setError, errorId, inputErrorProps, controlRef, inputRef, toggleEditor, sendOverride }
}

/** A plan value with a tip giving it in each scenario. Without a difference to show it is just the value. */
function ScenarioValue({ tip, children }: { tip: string; children: ReactNode }) {
  if (!tip) return children
  return (
    <span className="plan-scenario-value">
      {children}
      <Popup passive className="plan-scenario-tooltip">{tip}</Popup>
    </span>
  )
}

const formatEnergy = (value: number) => `${value.toFixed(2)} kWh`

type RateCellProps = {
  row: PlanRow
  timezone?: string
  type: RateType
  /** Show the car's own import rate where it differs from the house's */
  showCarRate?: boolean
  overrides: PlanOverrides
  isPast: boolean
  /** While batch selecting, the row's click picks the slot, so this button leaves the Tab order */
  batching: boolean
  debugEnabled: boolean
  currencyMinor: string
  /** Off on phones, where a line under the table gives the units instead */
  showUnit: boolean
  onOverrideSubmitted: () => void
  onSaveFailed: (message: string) => void
  open: boolean
  onToggle: () => void
  onClose: () => void
}

function RateCell({
  row,
  timezone,
  type,
  showCarRate = false,
  overrides,
  isPast,
  batching,
  debugEnabled,
  currencyMinor,
  showUnit,
  onOverrideSubmitted,
  onSaveFailed,
  open,
  onToggle,
  onClose
}: RateCellProps) {
  const override = getManualRateOverride(row.slot_minute, type, overrides)

  const rate = type === 'import' ? row.import_rate : row.export_rate
  const rateColour = type === 'import' ? row.rate_color_import : row.rate_color_export

  const adjustedRate = type === 'import' ? row.import_rate_adjusted : row.export_rate_adjusted

  const adjustType = type === 'import' ? row.import_rate_adjust_type : row.export_rate_adjust_type

  const rateSource = getRateSource(adjustType, type === 'import' && row.import_rate_dispatch)

  const shownUnit = showUnit ? currencyMinor : ''

  const isPredicted = adjustType === 'future'

  const carRate = showCarRate && type === 'import' && row.rate_split && typeof row.car_rate === 'number' ? row.car_rate : null

  const showAdjusted = debugEnabled && Number.isFinite(adjustedRate)
  // Holds every figure as it is shown, so voice control can use what is on the button
  const rateLabel = `${[
    `${type} rate ${formatTwoDecimals(rate)}${currencyMinor}`,
    showAdjusted && `${formatTwoDecimals(adjustedRate)}${currencyMinor} with loss`,
    carRate !== null && `car rate ${formatTwoDecimals(carRate)}${currencyMinor}`
  ].filter(Boolean).join(', ')} per kWh`

  const { value, setValue, saving, error, setError, errorId, inputErrorProps, controlRef, inputRef, toggleEditor, sendOverride } = useCellEditor({
    row, timezone, isPast, open, onToggle, onClose, onOverrideSubmitted, onSaveFailed, subject: 'rate'
  })
  const predictedPointerType = useRef('')
  const predictedHelpId = useId()

  async function setRate(event: React.FormEvent) {
    event.preventDefault()

    const numericRate = parseNumberInput(value)

    /*
     * Negative electricity prices are legitimate,
     * so deliberately don't enforce min="0".
     */
    if (numericRate === null) {
      setError('Enter a valid rate.')

      return
    }

    await sendOverride(type === 'import' ? 'Set Import' : 'Set Export', numericRate)
  }

  async function clearRate() {
    if (!override) {
      return
    }

    await sendOverride(
      type === 'import' ? 'Clear Import' : 'Clear Export',

      /*
       * Predbat looks up the stored value itself,
       * but sending the actual value mirrors the
       * legacy implementation.
       */
      override.rate
    )
  }

  return (
    <td
      className={['plan-number', 'plan-rate-cell', type === 'export' ? 'is-export' : '', rateColour ? 'has-plan-cell-colour' : ''].filter(Boolean).join(' ')}
      style={cellColour(rateColour)}
    >
      <div ref={controlRef} className="plan-rate-control">
        <button
          type="button"
          className={['plan-rate-button', override ? 'is-manual' : ''].filter(Boolean).join(' ')}
          tabIndex={batching ? -1 : undefined}
          onClick={() => toggleEditor(override?.rate ?? rate)}
          aria-disabled={isPast}
          aria-label={
            override
              ? `${rateLabel}, manually overridden`
              : rateSource
                ? `${rateLabel}, ${rateSource.label.toLowerCase()}`
                : rateLabel
          }
          // The rate source icon or marker inside can't take focus, so the button carries its meaning for keyboard and screen-reader users.
          aria-describedby={rateSource ? predictedHelpId : undefined}
        >
          <span className="plan-rate-values">
            <span className="plan-value-with-indicator">
              <span className={rateSource ? `plan-colour-value plan-rate-value is-${rateSource.kind}` : 'plan-colour-value plan-rate-value'}>{formatTwoDecimals(rate)}{shownUnit}</span>

              {isPredicted && rateSource && (
                <span
                  className="plan-rate-predicted plan-tooltip-trigger"
                  role="img"
                  aria-label={rateSource.label}
                  onPointerDown={(event) => {
                    predictedPointerType.current = event.pointerType
                  }}
                  onClick={(event) => {
                    // A tap shows the explanation (Popup opens it) instead of opening the rate editor.
                    // The type comes from pointerdown, as a click is not a PointerEvent in every browser.
                    if (predictedPointerType.current !== 'mouse') event.stopPropagation()
                  }}
                >
                  <NordPoolIcon />
                  <Popup id={predictedHelpId}>{rateSource.description}</Popup>
                </span>
              )}

              {rateSource?.marker && (
                <span
                  className={`plan-rate-source is-${rateSource.kind} plan-tooltip-trigger`}
                  aria-hidden="true"
                  onPointerDown={(event) => {
                    predictedPointerType.current = event.pointerType
                  }}
                  onClick={(event) => {
                    // As for the predicted icon: a tap shows the explanation instead of opening the rate editor.
                    if (predictedPointerType.current !== 'mouse') event.stopPropagation()
                  }}
                >
                  {rateSource.marker}
                  <Popup id={predictedHelpId}>{`${rateSource.label}: ${rateSource.description}`}</Popup>
                </span>
              )}
            </span>

            {' '}
            {showAdjusted && (
              <small title="Rate adjusted for conversion losses and battery cycling">
                {formatTwoDecimals(adjustedRate)}{shownUnit}<span className="plan-with-loss"> with loss</span>
              </small>
            )}

            {carRate !== null && (
              <small className="plan-rate-car" title="Car rate (differs from the house rate above)">
                <FontAwesomeIcon icon={faCar} aria-hidden="true" />
                <span className="plan-colour-value" style={cellColour(row.car_rate_color ?? undefined)}>{formatTwoDecimals(carRate)}{shownUnit}</span>
              </small>
            )}
          </span>

          {override && (
            <span
              className="plan-rate-manual-dot"
              title="Manual rate override"
              aria-hidden="true"
            />
          )}
        </button>

        {open && !isPast && (
          <form ref={anchorToParent} className="plan-cell-popover" onSubmit={setRate}>
            <div className="plan-cell-popover-title">
              {formatTime(row.time, timezone)} {type} rate override
            </div>

            <label>
              <span>{type === 'import' ? 'Import rate' : 'Export rate'}</span>

              <div className="plan-rate-input">
                <input
                  type="number"
                  step="0.01"
                  inputMode="decimal"
                  value={value}
                  onChange={(event) => setValue(event.target.value)}
                  ref={inputRef}
                  {...inputErrorProps}
                  disabled={saving}
                />

                <span>{currencyMinor}/kWh</span>
              </div>
            </label>

            <button type="submit" disabled={saving}>
              {saving ? 'Saving…' : 'Set override'}
            </button>

            {override && (
              <button
                type="button"
                className="plan-rate-clear"
                disabled={saving}
                onClick={() => {
                  void clearRate()
                }}
              >
                Use tariff rate
              </button>
            )}

            {error && (
              <div id={errorId} className="plan-rate-error" role="alert">
                {error}
              </div>
            )}
          </form>
        )}
      </div>
    </td>
  )
}

type LoadCellProps = {
  row: PlanRow
  scenarioTip: string
  timezone?: string
  overrides: PlanOverrides
  isPast: boolean
  /** While batch selecting, the row's click picks the slot, so this button leaves the Tab order */
  batching: boolean
  debugEnabled: boolean
  open: boolean
  onToggle: () => void
  onClose: () => void
  onOverrideSubmitted: () => void
  onSaveFailed: (message: string) => void
}

function LoadCell({
  row,
  scenarioTip,
  timezone,
  overrides,
  isPast,
  batching,
  debugEnabled,
  open,
  onToggle,
  onClose,
  onOverrideSubmitted,
  onSaveFailed
}: LoadCellProps) {
  const override = (overrides.manual_load_adjust ?? []).find((item) => item.minutes === row.slot_minute) ?? null
  const { value, setValue, saving, error, setError, errorId, inputErrorProps, controlRef, inputRef, toggleEditor, sendOverride } = useCellEditor({
    row, timezone, isPast, open, onToggle, onClose, onOverrideSubmitted, onSaveFailed, subject: 'load forecast'
  })

  async function setLoad(event: React.FormEvent) {
    event.preventDefault()
    const adjustment = parseNumberInput(value)

    if (adjustment === null) {
      setError('Enter a valid load forecast.')
      return
    }

    await sendOverride('Set Load', adjustment)
  }

  const loadColour = cellColour(row.load_color)

  return (
    <td
      className={['plan-number', 'plan-load', loadColour ? 'has-plan-cell-colour' : ''].filter(Boolean).join(' ')}
      style={loadColour}
    >
      <div ref={controlRef} className="plan-load-control">
        <button
          type="button"
          className={['plan-load-button', override ? 'is-manual' : ''].filter(Boolean).join(' ')}
          tabIndex={batching ? -1 : undefined}
          onClick={() => toggleEditor(override?.adjustment ?? row.load_forecast)}
          aria-disabled={isPast}
          aria-label={override ? `Load forecast ${row.load_forecast.toFixed(2)} kWh, manually overridden` : `Load forecast ${row.load_forecast.toFixed(2)} kWh`}
        >
          <ScenarioValue tip={scenarioTip}><span className="plan-colour-value">{row.load_forecast.toFixed(2)}</span></ScenarioValue>

          {override && <span className="plan-rate-manual-dot" title="Manual load override" aria-hidden="true" />}
        </button>

        {debugEnabled && (row.load_forecast10 ?? 0) > 0 && (
          <small className="plan-debug-value">({row.load_forecast10?.toFixed(2)})</small>
        )}

        {open && !isPast && (
          <form ref={anchorToParent} className="plan-cell-popover" onSubmit={setLoad}>
            <div className="plan-cell-popover-title">{formatTime(row.time, timezone)} load override</div>

            <label>
              <span>Load forecast</span>

              <div className="plan-rate-input">
                <input
                  type="number"
                  step="0.01"
                  inputMode="decimal"
                  value={value}
                  onChange={(event) => setValue(event.target.value)}
                  ref={inputRef}
                  {...inputErrorProps}
                  disabled={saving}
                />

                <span>kWh</span>
              </div>
            </label>

            <button type="submit" disabled={saving}>{saving ? 'Saving…' : 'Set override'}</button>

            {override && (
              <button type="button" className="plan-rate-clear" disabled={saving} onClick={() => void sendOverride('Clear Load', override.adjustment)}>
                Use Predbat forecast
              </button>
            )}

            {error && <div id={errorId} className="plan-rate-error" role="alert">{error}</div>}
          </form>
        )}
      </div>
    </td>
  )
}

type TargetCellProps = {
  row: PlanRow
  timezone?: string
  overrides: PlanOverrides
  debugEnabled: boolean
  isPast: boolean
  /** While batch selecting, the row's click picks the slot, so this button leaves the Tab order */
  batching: boolean
  open: boolean
  onToggle: () => void
  onClose: () => void
  onOverrideSubmitted: () => void
  onSaveFailed: (message: string) => void
  /** Off on phones, where a line under the table gives the units instead */
  showUnit: boolean
}

function TargetCell({
  row,
  showUnit,
  timezone,
  overrides,
  debugEnabled,
  isPast,
  batching,
  open,
  onToggle,
  onClose,
  onOverrideSubmitted,
  onSaveFailed
}: TargetCellProps) {
  const { value, setValue, saving, error, setError, errorId, inputErrorProps, controlRef, inputRef, toggleEditor, sendOverride } = useCellEditor({
    row, timezone, isPast, open, onToggle, onClose, onOverrideSubmitted, onSaveFailed, subject: 'target SOC'
  })

  const override = overrides.manual_soc.find((item) => item.minutes === row.slot_minute) ?? null

  const maximum = overrides.manual_soc_max.find((item) => item.minutes === row.slot_minute) ?? null
  const [maxValue, setMaxValue] = useState('')
  // The box an error and the focus after it belong to, as both save through the same hook
  const [maxFailed, setMaxFailed] = useState(false)

  const plannedTarget = row.state_target?.trim() ? Number(row.state_target) : null

  /*
   * If there is a manual target, show that as the
   * target in the cell. Otherwise show Predbat's
   * calculated target.
   */
  const displayedTarget = override?.target ?? plannedTarget
  const debugLimit = row.show_limit?.match(/\(([^)]+)\)$/)?.[1]

  async function setTarget(event: React.FormEvent) {
    event.preventDefault()
    setMaxFailed(false)

    const target = parseNumberInput(value)

    if (target === null || target < 0 || target > 100) {
      setError('Enter a target between 0 and 100%.')

      return
    }

    await sendOverride('Set SOC', target)
  }

  async function clearTarget() {
    if (!override) {
      return
    }

    setMaxFailed(false)
    await sendOverride('Clear SOC', override.target)
  }

  async function setMaximum(event: React.FormEvent) {
    event.preventDefault()
    setMaxFailed(true)

    const target = parseNumberInput(maxValue)

    if (target === null || target < 0 || target > 100) {
      setError('Enter a maximum between 0 and 100%.')

      return
    }

    await sendOverride('Set SOC Max', target, 'maximum SOC')
  }

  async function clearMaximum() {
    if (!maximum) {
      return
    }

    setMaxFailed(true)
    await sendOverride('Clear SOC Max', maximum.target, 'maximum SOC')
  }

  const action = getActionType(row.state)

  return (
    <td
      className={[
        'plan-number',
        'plan-target',
        displayedTarget !== null ? getTargetClass(action) : '',
        override ? 'has-manual-target' : ''
      ]
        .filter(Boolean)
        .join(' ')}
    >
      <div ref={controlRef} className="plan-target-control">
        <button
          type="button"
          className={['plan-target-button', override || maximum ? 'is-manual' : ''].filter(Boolean).join(' ')}
          tabIndex={batching ? -1 : undefined}
          // Without a target, the slot's predicted SOC is a useful starting point.
          onClick={() => {
            setMaxFailed(false)
            setMaxValue(String(maximum?.target ?? row.soc_percent))
            toggleEditor(displayedTarget ?? row.soc_percent)
          }}
          aria-disabled={isPast}
          aria-label={`Target SOC ${displayedTarget !== null ? `${displayedTarget}%` : 'not set'}${override ? ', manually overridden' : ''}${maximum ? `, max ${maximum.target}%` : ''}`}
        >
          <span>{displayedTarget !== null ? `${displayedTarget}${showUnit ? '%' : ''}` : '—'}</span>

          {debugEnabled && debugLimit && (
            <small className="plan-debug-value" title="Internal optimiser limit">
              ({debugLimit})
            </small>
          )}

          {override && (
            <span className="plan-target-manual-dot" title="Manual SOC target" aria-hidden="true" />
          )}

          {maximum && (
            <small className="plan-target-maximum" title="Manual maximum SOC">max {maximum.target}{showUnit && '%'}</small>
          )}
        </button>

        {open && !isPast && (
          <div ref={anchorToParent} className="plan-cell-popover">
            <div className="plan-cell-popover-title">
              {formatTime(row.time, timezone)} SOC override
            </div>

            <form onSubmit={setTarget}>
              <label>
                <span>Target SOC</span>

                <div className="plan-rate-input">
                  <input
                    type="number"
                    min="0"
                    max="100"
                    step="1"
                    inputMode="numeric"
                    value={value}
                    onChange={(event) => setValue(event.target.value)}
                    ref={maxFailed ? undefined : inputRef}
                    {...(maxFailed ? {} : inputErrorProps)}
                    disabled={saving}
                  />

                  <span>%</span>
                </div>
              </label>

              <button type="submit" disabled={saving}>
                {saving ? 'Saving…' : 'Set target'}
              </button>

              {override && (
                <button
                  type="button"
                  className="plan-target-clear"
                  disabled={saving}
                  onClick={() => {
                    void clearTarget()
                  }}
                >
                  Use Predbat target
                </button>
              )}

              {error && !maxFailed && (
                <div id={errorId} className="plan-rate-error" role="alert">
                  {error}
                </div>
              )}
            </form>

            <form onSubmit={setMaximum}>
              <label>
                <span>Maximum SOC</span>

                <div className="plan-rate-input">
                  <input
                    type="number"
                    min="0"
                    max="100"
                    step="1"
                    inputMode="numeric"
                    value={maxValue}
                    onChange={(event) => setMaxValue(event.target.value)}
                    ref={maxFailed ? inputRef : undefined}
                    {...(maxFailed ? inputErrorProps : {})}
                    disabled={saving}
                  />

                  <span>%</span>
                </div>
              </label>

              <button type="submit" disabled={saving}>
                {saving ? 'Saving…' : 'Set maximum'}
              </button>

              {maximum && (
                <button
                  type="button"
                  className="plan-target-clear"
                  disabled={saving}
                  onClick={() => {
                    void clearMaximum()
                  }}
                >
                  Remove maximum
                </button>
              )}

              {error && maxFailed && (
                <div id={errorId} className="plan-rate-error" role="alert">
                  {error}
                </div>
              )}
            </form>
          </div>
        )}
      </div>
    </td>
  )
}


/*
 * A charge and export plan can share one half-hour slot. Predbat supplies
 * the two display states separately for the legacy table; its `state` field
 * contains only the final action, so use both labels when they are present.
 */
function getActionTypeFromDisplayState(state?: string | null): ActionType | null {
  if (!state) {
    return null
  }

  if (state.includes('FrzChrg')) return 'freeze-charge'
  if (state.includes('HoldChrg')) return 'hold-charge'
  if (state.includes('Chrg')) return 'charge'
  if (state.includes('FrzExp')) return 'freeze-export'
  if (state.includes('HoldExp')) return 'hold-export'
  if (state.includes('Exp')) return 'export'

  return null
}

/** Predbat marks a slot running at less than full power with a snail in its display state. */
function isSlowSlot(row: PlanRow) {
  return `${row.state_text ?? ''}${row.state2_text ?? ''}`.includes('&#x1F40C;')
}

function getPlannedActions(row: PlanRow): ActionType[] {
  const hasCarHold = hasCarHoldBeforeExport(row)
  const reasonActions: ActionType[] = hasCarHold ? ['hold-car'] : []
  const splitActions = [row.state_text, row.state2_text]
    .map(getActionTypeFromDisplayState)
    .filter((action): action is ActionType => action !== null)

  // Keep the final export visible even for an older response that lacks the
  // legacy display strings but does include the structured split-slot reason.
  const finalAction = hasCarHold ? [getActionType(row.state)] : []
  const actions = [...new Set([...reasonActions, ...splitActions, ...finalAction])]

  if (actions.length > 0) {
    return actions
  }

  return [getActionType(getEffectivePlanState(row))]
}



/*
 * CSS class for the action badge.
 *
 * Charge and export actions deliberately use the same semantic
 * colours as the rest of the modern UI.
 */
// The plan's PV colour when solar is held back (const.py PV_COLOR_CURTAILED), as in the HTML plan
const PV_COLOR_CURTAILED = '#C8A2C8'

function getActionClass(action: ActionType) {
  switch (action) {
    case 'charge':
      return 'plan-action-charge'

    case 'hold-charge':
    case 'freeze-charge':
      return 'plan-action-charge-secondary'

    case 'export':
      return 'plan-action-export'

    case 'hold-export':
    case 'freeze-export':
      return 'plan-action-export-secondary'

    default:
      return 'plan-action-neutral'
  }
}

function getTargetClass(action: ActionType) {
  switch (action) {
    case 'charge':
    case 'hold-charge':
    case 'freeze-charge':
      return 'plan-target-charge'

    case 'export':
    case 'hold-export':
    case 'freeze-export':
      return 'plan-target-export'

    default:
      return ''
  }
}

/*
 * Format a plan timestamp as local time.
 */
function formatTime(value: string, timezone?: string) {
  return formatPlanTime(value, timezone, { hour: '2-digit', minute: '2-digit' })
}

function formatWeekday(value: string, timezone?: string) {
  return formatPlanTime(value, timezone, { weekday: 'short' })
}

/*
 * Friendly heading displayed between days.
 */
function formatDateHeading(value: string, timezone?: string) {
  const todayKey = planDateKey(new Date(), timezone)
  const rowKey = planDateKey(value, timezone)

  const prefix = rowKey === todayKey ? 'Today · ' : ''

  return (
    prefix +
    formatPlanTime(value, timezone, {
      weekday: 'long',
      day: 'numeric',
      month: 'short'
    })
  )
}

/*
 * Human-readable version of a reason code.
 *
 * Used as a fallback if Predbat did not supply a template.
 */
function getReasonLabel(code: string) {
  return code.replaceAll('_', ' ').replace(/\b\w/g, (character) => character.toUpperCase())
}

/*
 * Turn Predbat's structured reason into the explanation supplied
 * by the backend.
 */
function getReasonText(plan: Plan, row: PlanRow) {
  const reason = row.reasons?.[0]

  if (!reason) {
    return ''
  }

  const template = plan.reason_templates?.[reason.code]
  const { minor: currencyMinor } = resolveCurrencySymbols(plan.currency_symbols)

  if (!template) {
    return getReasonLabel(reason.code)
  }

  /*
   * Most values are supplied directly in reason.params.
   *
   * The additional values here provide sensible fallbacks for
   * templates which reference values already available on the row.
   */
  const params: Record<string, unknown> = {
    ...(reason.params ?? {}),

    target_percent: reason.params?.target_percent ?? row.state_target,

    target_percentage: reason.params?.target_percentage ?? row.state_target,

    import_rate: row.import_rate.toFixed(2),

    export_rate: row.export_rate.toFixed(2),

    currency_unit: currencyMinor
  }

  return template.replace(/\{(\w+)\}/g, (_match, key: string) => {
    const value = params[key]

    return value !== undefined && value !== '' ? String(value) : `{${key}}`
  })
}

/*
 * Find the currently active row.
 *
 * Predbat's rows represent the start of each slot, so the latest
 * row whose start time is before "now" is the active one.
 */
function findCurrentRowIndex(rows: Plan['rows']) {
  const now = new Date()

  return rows.findLastIndex((row) => new Date(row.time) <= now)
}

type ColumnHeadingProps = {
  label: string
  mobileLabel?: string
  icon?: IconDefinition
  mobileTone?: 'blue'
  help: string
}

// A footnote mark on a billed cell: the title for mouse users, the same words for screen readers
function BillingMark({ mark, text }: { mark: string; text: string }) {
  return (
    <span className="plan-billing-mark" title={text}>
      <span aria-hidden="true">{mark}</span>
      <span className="visually-hidden">{` (${text})`}</span>
    </span>
  )
}

// What the supplier billed for a slot, with the classic page's markers for slots the bill can't match Predbat's own cost
function BilledCell({ row, money, minor }: { row: PlanRow; money: (value: number) => ReactNode; minor: string }) {
  const billed = typeof row.billed === 'number' ? row.billed : null
  const buckets = billed === null ? '' : Object.entries(row.billed_buckets ?? {}).map(([label, bucket]) => `${label}: ${bucket.kwh} kWh ${Math.round(bucket.cost * 100)}${minor}`).join('\n')
  const minorAmount = (value: number) => `${Math.round(value * 100)}${minor}`
  return (
    <td className={['plan-number', 'plan-billed', row.billing_event ? 'has-billing-event' : ''].filter(Boolean).join(' ')} title={buckets || undefined}>
      {billed === null ? '—' : money(billed)}
      {billed !== null && row.billing_pending_export && (
        <span className="plan-billing-note" title="Import only: the export for this slot hasn't been billed yet, so there is no Diff"> (import, export not billed yet)</span>
      )}
      {row.billing_credit && (
        <BillingMark mark="*" text={row.billing_credit === 'pending' ? 'Weekend Happy Hour: billed at the full rate, refunded later as an account credit (not posted yet)' : 'Weekend Happy Hour: billed at the full rate and refunded as an account credit, shown in the Credits total'} />
      )}
      {typeof row.billing_axle === 'number' && (
        <BillingMark mark="†" text={`Axle VPP event: Predbat priced in the event price, which isn’t on the bill; ${minorAmount(row.billing_axle)} estimated from Predbat’s recorded kWh, taken off the Diff and shown in the Axle (est.) total`} />
      )}
      {typeof row.billing_saving === 'number' && (
        <BillingMark mark="§" text={`Octopus saving session: rewarded in Octopoints, not money, so the price Predbat gave the session is left out of its cost and the Diff; about ${row.billing_saving} points${typeof row.billing_saving_value === 'number' ? ` (worth about ${minorAmount(row.billing_saving_value)})` : ''} estimated from Predbat’s recorded kWh, counted in the Saving session (est.) total`} />
      )}
      {row.billing_event && (
        <span className="plan-billing-note" title={`${row.billing_event} in this slot: the bill may not show it the way Predbat priced it`}> ({row.billing_event})</span>
      )}
    </td>
  )
}

// Billed less Predbat's cost: more is red, less green, judged on the whole minor unit shown
function BillingDiffCell({ diff, money }: { diff: number | null | undefined; money: (value: number) => ReactNode }) {
  if (typeof diff !== 'number') return <td className="plan-number plan-billed-diff">—</td>
  const minorUnits = Math.round(diff * 100)
  const tone = minorUnits > 0 ? 'is-more' : minorUnits < 0 ? 'is-less' : ''
  return <td className={['plan-number', 'plan-billed-diff', tone].filter(Boolean).join(' ')}>{minorUnits > 0 ? '+' : ''}{money(diff)}</td>
}

function ColumnHeading({ label, mobileLabel, icon, mobileTone, help }: ColumnHeadingProps) {
  const mobileName = mobileLabel ?? label
  const helpId = useId()

  return (
    <span className="plan-column-heading">
      {icon && (
        <span
          className={['plan-column-icon', mobileTone ? `is-${mobileTone}` : ''].filter(Boolean).join(' ')}
          aria-hidden="true"
          title={mobileName}
        >
          <FontAwesomeIcon icon={icon} aria-hidden="true" />
        </span>
      )}

      {/* The full label names the column for screen readers at every width; the icon and short label are visual only. */}
      <span className="plan-column-label">{label}</span>

      {!icon && (
        <span
          className={['plan-column-label-mobile', mobileTone ? `is-${mobileTone}` : ''].filter(Boolean).join(' ')}
          aria-hidden="true"
          title={mobileName}
        >
          {mobileName}
        </span>
      )}

      <button type="button" className="plan-tooltip-trigger" aria-label="Help" aria-describedby={helpId}>
        <FontAwesomeIcon icon={faCircleInfo} />
        <Popup id={helpId}>{help}</Popup>
      </button>
    </span>
  )
}

/** The day of the top slot in view, in the phone layout's Time heading. Its own component, so a new day doesn't redraw the table. */
function DayInView({ first }: { first: string }) {
  const ref = useRef<HTMLSpanElement>(null)
  const [day, setDay] = useState(first)

  // On every render, as a refreshed plan can move the days
  useEffect(() => {
    const update = () => {
      const heading = ref.current?.closest('th')
      // Hidden outside the phone layout
      if (!heading || !ref.current?.getClientRects().length) return
      const line = heading.getBoundingClientRect().bottom
      const days = [...heading.closest('table')!.querySelectorAll<HTMLElement>('.plan-day-row')]
      setDay(days.findLast((row) => row.getBoundingClientRect().top < line)?.dataset.day ?? first)
    }
    update()
    // Capture, as a table too wide for the screen scrolls in its own box
    window.addEventListener('scroll', update, { capture: true, passive: true })
    window.addEventListener('resize', update)
    return () => {
      window.removeEventListener('scroll', update, { capture: true })
      window.removeEventListener('resize', update)
    }
  })

  return <span ref={ref} className="plan-day-in-view" aria-hidden="true" data-first={first}>{day}</span>
}

export default function PlanTable({
  plan,
  overrides,
  debugEnabled,
  readOnly = false,
  onOverrideSubmitted,
  socBoundaries = DEFAULT_SOC_BOUNDARIES,
  debugSnapshots = [],
  offerDebug = false,
  offerSections = false,
  tariff
}: PlanTableProps) {
  const rows = plan.rows ?? []
  // The row each day's cost counts from: its midnight, or none on the first day
  const dayStarts: (PlanRow | null)[] = []
  rows.forEach((row, index) => {
    const newDay = index > 0 && planDateKey(rows[index - 1].time, plan.timezone) !== planDateKey(row.time, plan.timezone)
    dayStarts.push(newDay ? row : dayStarts[index - 1] ?? null)
  })
  const totalCost = (index: number) => rows[index].total_cost - (plan.plan_daily_cost ? dayStarts[index]?.total_cost ?? 0 : 0)
  const totalCostField = plan.scenario_fields?.indexOf('total_cost') ?? -1
  // A scenario missing from the midnight row matched the expected plan there
  const scenarioTotalCost = (index: number) => (value: number, scenario: string) => {
    const start = plan.plan_daily_cost ? dayStarts[index] : null
    return value - (start ? start.scenarios?.[scenario]?.[totalCostField] ?? start.total_cost : 0)
  }
  const { major: currencyMajor, minor: currencyMinor } = resolveCurrencySymbols(plan.currency_symbols)

  const formatCost = (value: number) => formatMajorCurrency(value, currencyMajor, plan.currency_code)
  // Slot costs are in the whole minor unit, as on the classic page
  const minorAmount = (value: number) => `${Math.round(value * 100)}${currencyMinor}`
  const formatCostChange = (value: number) => `${Math.round(value * 100) > 0 ? '+' : ''}${minorAmount(value)}`

  const showCar = plan.num_cars > 0

  const showIBoost = plan.iboost_enable === true

  const showExtraLoad = debugEnabled && rows.some((row) => row.extra_load !== undefined)

  const showCarbon = plan.carbon_enable === true

  // A recorded History view has no power figures; the simulated one without Predbat does
  const showPower = rows.some((row) => row.battery_power !== undefined)

  // Billing columns appear on a History view only once the supplier's half-hourly bill is attached
  const showBilling = rows.some((row) => row.billed !== undefined)

  const rowSnapshots = rows.map((row) => debugSnapshotAt(debugSnapshots, row.time))
  const showSnapshots = rowSnapshots.some(Boolean)

  const [openOverrideTime, setOpenOverrideTime] = useState<string | null>(null)

  const tooltipIdPrefix = useId()
  const actionSheetLayout = useMediaQuery(PHONE_QUERY)
  const lastActionPointerType = useRef('')

  const [savingOverrideTime, setSavingOverrideTime] = useState<string | null>(null)

  const [overrideError, setOverrideError] = useState<{ slot?: string; text: string } | null>(null)
  // Away from its own slot, an error has to say which one it is about. A batch save's covers several, so has no slot.
  const overrideErrorText = overrideError && `${overrideError.slot ? `${formatTime(overrideError.slot, plan.timezone)}: ` : ''}${overrideError.text}`

  const currentRowIndex = readOnly ? -1 : findCurrentRowIndex(rows)

  const [openCellEditor, setOpenCellEditor] = useState<string | null>(null)

  const [slotBatch, setSlotBatch] = useState<SlotBatch | null>(null)
  // A batch belongs to the plan, not the history views that share this component
  const batch = readOnly ? null : slotBatch
  const hasBatch = slotBatch !== null
  const batching = batch !== null
  // The server refuses a whole batch if any slot is too far ahead
  const starts = slotStarts(rows)
  const firstAvailable = Math.max(0, currentRowIndex)
  const isAvailable = (index: number) => index >= firstAvailable && starts[index] - starts[firstAvailable] < OVERRIDE_LIMIT_MS
  // Slots that have passed since they were picked drop out
  const batchRows = batch ? rows.filter((_, index) => isAvailable(index) && batch.times.includes(starts[index])) : []
  const batchOverrideRows = batchRows.filter((row) => getManualOverride(row.slot_minute, overrides))

  const tableRef = useRef<HTMLTableElement>(null)
  const batchStartedAt = useRef(0)

  function focusSlot(start: number, options?: FocusOptions) {
    const row = tableRef.current?.querySelectorAll('.plan-row')[starts.indexOf(start)]
    row?.querySelector<HTMLElement>('.plan-action')?.focus(options)
  }

  /** Closing or disabling the bar drops keyboard focus to the page, so hand it to the last slot picked first. A mouse user keeps their place. */
  function leaveBatchBar() {
    if (batch && document.querySelector('.plan-batch-bar :focus-visible')) focusSlot(batch.anchor)
  }

  function endBatch() {
    leaveBatchBar()
    setSlotBatch(null)
    setOverrideError(null)
  }

  // No dependency list: it reads the current batch
  useEffect(() => {
    if (!batching || savingOverrideTime !== null) return
    function handleKeyDown(event: KeyboardEvent) {
      // Escape closes an open tip, explanation or dialog first; the next press ends the batch
      if (event.key === 'Escape' && !document.querySelector('.popup:not([hidden]), .plan-action-menu, .modal-dialog')) endBatch()
    }
    // Capture, to look before its own handler closes it
    document.addEventListener('keydown', handleKeyDown, true)
    return () => document.removeEventListener('keydown', handleKeyDown, true)
  })

  function toggleCellEditor(key: string) {
    setOpenOverrideTime(null)
    setOverrideError(null)
    setOpenCellEditor((current) => (current === key ? null : key))
  }

  const [settingsOpen, setSettingsOpen] = useState(false)
  const [imageOpen, setImageOpen] = useState(false)
  // Read on every render, so a choice shows in every plan on the page straight away
  usePlanOptionsChange()
  const planColours = storedPlanOption('predbat-plan-colours')
  const phoneLayout = storedPlanOption('predbat-plan-phone-layout')
  const rowHeight = storedPlanOption('predbat-plan-row-height')
  const tableWidth = storedPlanOption('predbat-plan-table-width')
  const smallScreen = useMediaQuery(SMALL_SCREEN_QUERY)
  const cards = storedPlanOption('predbat-plan-view') === 'cards'
  const fitToWidth = smallScreen && phoneLayout === 'fit' && !cards
  // Small cards name the currency beside each label instead, as a unit such as öre would not fit in the value's box
  const shortMoney = actionSheetLayout || (cards && smallScreen)
  const shortPercent = actionSheetLayout && !cards
  const touchScreen = useMediaQuery('(pointer: coarse)')
  // Phones leave currency symbols and % out of the cells, as narrower columns mean bigger text, and give every unit under the table
  // Screen readers get the unit in the cell on phones too
  const withUnit = (full: string, short: string, shorten = shortMoney) => shorten ? <><span aria-hidden="true">{short}</span><span className="visually-hidden">{full}</span></> : full
  const cellTotal = (value: number) => withUnit(formatCost(value), formatMajorNumber(value, currencyMajor, plan.currency_code))
  const cellCost = (value: number) => withUnit(minorAmount(value), String(Math.round(value * 100)))
  const cellPercent = (value: number) => withUnit(`${value}%`, String(value), shortPercent)
  const scrollRef = useRef<HTMLDivElement>(null)
  const settingsRef = useRef<HTMLButtonElement>(null)
  // How far a pinch has enlarged the fitted table, kept for the next visit
  const [savedPinch] = useState(() => {
    try {
      return Math.max(1, Number(localStorage.getItem('predbat-plan-pinch')) || 1)
    } catch {
      return 1
    }
  })
  const pinchRef = useRef(savedPinch)

  // Columns in table order, so hidden ones can be found by position; the totals row's first cell spans Time to Export
  const columnKeys = ['time', 'action', 'import', 'export', 'pv', 'load', ...(debugEnabled ? ['clip'] : []), ...(showExtraLoad ? ['xload'] : []), ...(showCar ? ['car'] : []), ...(showIBoost ? ['iboost'] : []), ...(showPower ? ['battery-power', 'grid-power'] : []), 'target', 'soc', 'cost', ...(showBilling ? ['billed', 'billing-diff'] : []), 'total', ...(showCarbon ? ['co2', 'co2-total'] : []), ...(showSnapshots ? ['snapshot'] : [])]
  // Visible columns, also a plan option
  const columnChoices = planColumnChoices(actionSheetLayout)
  // These have no tick, and in Fit to width on a phone they would shrink the text of all the others (#7044)
  const isHidden = (key: string) => columnChoices[key] === false || (actionSheetLayout && fitToWidth && ['clip', 'xload', 'billing-diff', 'snapshot'].includes(key))
  const visibleCount = columnKeys.filter((key) => !isHidden(key)).length
  // The unit of each column shown, for the line under the table on phones
  const units = ([
    [{ import: 'Import', export: 'Export' }, `${currencyMinor}/kWh`],
    [{ pv: 'PV', load: 'Load', clip: 'Clip', xload: 'XLoad', car: 'Car', iboost: 'iBoost' }, 'kWh'],
    [{ 'battery-power': 'Battery', 'grid-power': 'Grid' }, 'kW'],
    [{ target: 'Target', soc: 'SOC' }, '%'],
    [{ cost: 'Cost', billed: 'Billed', 'billing-diff': 'Diff' }, currencyMinor],
    [{ total: 'Total' }, currencyMajor],
    [{ co2: 'CO₂ intensity' }, 'g/kWh'],
    [{ 'co2-total': 'CO₂ total' }, 'kg'],
  ] as [Record<string, string>, string][]).map(([names, unit]) => ({ names: Object.keys(names).filter((key) => columnKeys.includes(key) && !isHidden(key)).map((key) => names[key]).join(', '), unit })).filter(({ names }) => names)
  // Compare can show several plans at once, and their columns can differ
  const tableSelector = `[data-plan-table="${tooltipIdPrefix}"]`
  const hiddenSelectors = columnKeys.flatMap((key, index) => !isHidden(key) ? [] : [
    `${tableSelector} > :is(thead, tbody) > tr > :nth-child(${index + 1})`,
    // The totals row's first cell narrows instead when Export is hidden
    ...(key === 'export' ? [] : [`${tableSelector} > tfoot > tr > :nth-child(${index - 2})`]),
  ])
  const hiddenCss = hiddenSelectors.length ? `${hiddenSelectors.join(',\n')} { display: none${cards ? ' !important' : ''}; }` : ''

  // Cards on a small screen have no column names above them, so each value gets its own
  const cardPlaces = [
    ...CARD_PAIRS.map((pair) => pair.filter((key) => !isHidden(key))).filter((pair) => pair.length)
      .flatMap((pair, index) => pair.map((key, below) => ({ key, place: `grid-area: ${1 + below} / ${index + 2};` }))),
    ...columnKeys.slice(2).filter((key) => !isHidden(key) && !CARD_PAIRS.flat().includes(key))
      .map((key, index) => ({ key, place: `grid-area: ${3 + Math.floor(index / 2)} / ${index % 2 * 2 + 2} / auto / span 2; flex-direction: row; gap: 0.4rem;` })),
  ]
  const cardLabel = (key: string) => {
    const label = JSON.stringify([CARD_LABELS[key], ['import', 'export', 'cost', 'billed', 'billing-diff'].includes(key) ? currencyMinor : key === 'total' ? currencyMajor : ''].join(' ').trim())
    // The value already gives screen readers its unit. Browsers that can't have separate words for them use the first.
    return `content: ${label}; content: ${label} / "${CARD_LABELS[key]}";`
  }
  const cardCss = !cards ? '' : [
    // The action fills the left side of every line
    ...(actionSheetLayout ? [`${tableSelector}.is-cards.plan-table .plan-row > :nth-child(2) { grid-row-end: span ${2 + Math.ceil((cardPlaces.length - cardPlaces.filter(({ key }) => CARD_PAIRS.flat().includes(key)).length) / 2)}; }`] : []),
    ...(actionSheetLayout ? cardPlaces.map(({ key, place }) => {
      const column = columnKeys.indexOf(key) + 1
      // The totals row's first cell spans Time to Export
      return `${tableSelector}.is-cards.plan-table .plan-row > :nth-child(${column})${column > 4 ? `, ${tableSelector}.is-cards.plan-table .plan-totals-row > :nth-child(${column - 3})` : ''} { ${place} }`
    }) : []),
    ...(smallScreen ? columnKeys.slice(2).flatMap((key, index) => [
      `${tableSelector} .plan-row > :nth-child(${index + 3})::before { ${cardLabel(key)} }`,
      ...(index < 2 ? [] : [`${tableSelector} .plan-totals-row > :nth-child(${index})::before { ${cardLabel(key)} }`]),
    ]) : [
      // The last column shown closes the card; CSS can't find it, as hidden columns stay in the row
      `${tableSelector}.is-cards.plan-table .plan-row > :nth-child(${columnKeys.findLastIndex((key) => !isHidden(key)) + 1}) { border-right-width: 1px; border-radius: 0 10px 10px 0; }`,
    ]),
  ].join('\n')

  // Fit to width: zoom the table down until its full width fits the screen, as the classic view does
  useLayoutEffect(() => {
    const scroll = scrollRef.current
    const table = tableRef.current
    if (!scroll || !table) return
    if (!fitToWidth) {
      table.style.zoom = ''
      table.style.removeProperty('--plan-fit-zoom')
      return
    }
    const { fit, stop } = pinchToZoom(scroll, table, pinchRef, () => {
      try {
        localStorage.setItem('predbat-plan-pinch', String(pinchRef.current))
      } catch {
        // Browsers may disable storage; the size still lasts until the page is left
      }
    })
    fit()
    let active = true
    // A theme font that loads after the first fit changes the table's width
    document.fonts?.ready.then(() => active && fit())
    const observer = new ResizeObserver(fit)
    observer.observe(scroll)
    return () => {
      active = false
      observer.disconnect()
      stop()
    }
    // Refit on every plan or override refresh: new values and override badges can widen the table without changing the row count. So can the batch select ticks and the options picked in the settings dialog.
  }, [fitToWidth, visibleCount, plan.rows, overrides, batching, planColours, rowHeight, debugEnabled])

  // On a phone the editor covers the top of the screen and the keyboard the bottom, so put the edited row just below the
  // editor. A layout effect, so it is in place before the input takes focus and iOS brings up the keyboard.
  useLayoutEffect(() => {
    if (!openCellEditor || !actionSheetLayout) return
    const editor = tableRef.current?.querySelector('.plan-cell-popover')
    const row = editor?.closest('tr')
    if (!editor || !row) return
    const place = () => {
      row.style.scrollMarginTop = `calc(${editor.getBoundingClientRect().bottom}px / var(--plan-fit-zoom, 1))`
      row.scrollIntoView()
    }
    place()
    // An error message makes the editor taller
    const observer = new ResizeObserver(place)
    observer.observe(editor)
    return () => observer.disconnect()
  }, [openCellEditor, actionSheetLayout])

  const noRows = rows.length === 0
  // Only a table too wide for the screen needs a scroll box; otherwise the page scrolls it
  useLayoutEffect(() => {
    const scroll = scrollRef.current
    const table = tableRef.current
    // Fit to width sets the box itself, when a pinch enlarges the table
    if (!scroll || !table || fitToWidth) return
    const check = () => scroll.classList.toggle('is-wide', table.offsetWidth > scroll.offsetWidth)
    check()
    const observer = new ResizeObserver(check)
    observer.observe(scroll)
    observer.observe(table)
    return () => observer.disconnect()
  }, [fitToWidth, noRows])

  useEffect(() => {
    function closeMenu() {
      setOpenOverrideTime(null)
      // A batch stays open, so its error does too, even from a history view
      if (!hasBatch) setOverrideError(null)
    }

    function handleKeyDown(event: KeyboardEvent) {
      if (event.key === 'Escape') {
        returnFocus(document.querySelector('.plan-action-menu')?.parentElement)
        closeMenu()
      }
    }

    document.addEventListener('pointerdown', closeMenu)

    document.addEventListener('keydown', handleKeyDown)

    return () => {
      document.removeEventListener('pointerdown', closeMenu)

      document.removeEventListener('keydown', handleKeyDown)
    }
  }, [hasBatch])

  // Keep hooks above this return: a later poll can populate an initially empty plan.
  if (rows.length === 0) {
    return (
      <section className="plan-table-card">
        <div className="plan-table-empty">No detailed plan is currently available.</div>
      </section>
    )
  }

  function startBatch(start: number, period: boolean) {
    // The menu closes, so hand keyboard focus back to the slot
    focusSlot(start, { preventScroll: true })
    setOpenOverrideTime(null)
    setOverrideError(null)
    batchStartedAt.current = performance.now()
    setSlotBatch({ times: [start], anchor: start, period })
  }

  async function setPlanOverride(targets: PlanRow[], action: OverrideAction | 'Clear') {
    const saving = targets[0].time
    // Another slot's menu may be open by the time the save ends. This one has left the page by then, so has no parent to focus.
    const menu = document.querySelector('.plan-action-menu')
    leaveBatchBar()
    setSavingOverrideTime(saving)

    setOverrideError(null)

    const formData = buildOverrideForm(targets.map((row) => row.time), plan.timezone, action)

    try {
      const response = await fetch('../plan_override', {
        method: 'POST',
        body: formData
      })

      const result = (await response.json()) as {
        success?: boolean
        message?: string
      }

      if (!response.ok || result.success === false) {
        throw new Error(result.message || `HTTP ${response.status}`)
      }

      returnFocus(menu?.parentElement)
      setOpenOverrideTime((current) => (current === saving ? null : current))
      // Null when this save came from a slot's own menu, which must not end a batch started since
      if (batch) setSlotBatch(null)

      /*
       * The override handler has now marked Predbat's plan as
       * needing recalculation. Ask App to update its status
       * immediately instead of waiting for the next 5-second poll.
       */
      onOverrideSubmitted()
    } catch (error) {
      const message = error instanceof Error ? error.message : 'Unknown error'

      returnFocus(menu?.parentElement)
      setOverrideError({ slot: targets.length > 1 ? undefined : saving, text: `Unable to update ${targets.length > 1 ? 'these slots' : 'this slot'}: ${message}` })
    } finally {
      // Another save may have started since
      setSavingOverrideTime((current) => (current === saving ? null : current))
    }
  }

  return (
    <section className={cards ? 'plan-table-card has-cards' : 'plan-table-card'}>
      <header className="plan-table-header">
        <div>
          <h2 tabIndex={-1}>Detailed Plan</h2>

          <p>Forecast actions and energy use for each plan slot.{fitToWidth && touchScreen && ' Pinch the table to enlarge it.'}</p>
        </div>
        <div className="plan-table-tools">
          <button type="button" className="plan-settings-button" aria-haspopup="dialog" aria-label="Save plan as an image" title="Save plan as an image" onClick={() => setImageOpen(true)}>
            <FontAwesomeIcon icon={faCamera} aria-hidden="true" />
          </button>
          <button ref={settingsRef} type="button" className="plan-settings-button" aria-haspopup="dialog" aria-label="Plan settings" title="Plan settings" onClick={() => setSettingsOpen(true)}>
            <FontAwesomeIcon icon={faGear} aria-hidden="true" />
          </button>
        </div>
      </header>

      {settingsOpen && (
        <Modal title="Plan settings" onClose={() => {
          setSettingsOpen(false)
          // Hiding the sections above moves the plan up, and Safari before 27 doesn't scroll to make up for it
          settingsRef.current?.scrollIntoView({ block: 'nearest' })
        }}>
          <PlanOptions offerDebug={offerDebug} offerSections={offerSections} />
        </Modal>
      )}

      {imageOpen && (
        <PlanImageDialog
          getCard={() => tableRef.current?.closest<HTMLElement>('.plan-table-card')}
          times={rows.map((row) => row.time)}
          fileName={`predbat-plan-${planDateKey(rows[0].time, plan.timezone)}${tariff ? `-${tariff}` : ''}.png`}
          onClose={() => setImageOpen(false)}
        />
      )}

      {debugEnabled && (
        <div className="plan-debug-notice" role="status">
          <span>
            Debug details are enabled: bracketed forecasts show the 10% confidence case, and adjusted
            rates include conversion losses and battery cycling.
          </span>

        </div>
      )}

      {/* The save's own menu or box has been closed, so it cannot show the error */}
      {overrideError && !batch && overrideError.slot !== openOverrideTime && (
        <div className="plan-action-menu-error plan-save-error" role="alert">{overrideErrorText}</div>
      )}

      {batch && (
        // Before the table so it is a short way back by keyboard; it is fixed to the foot of the screen.
        <div className="plan-batch-bar" role="group" aria-label="Batch select">
          {overrideError && <div className="plan-action-menu-error" role="alert">{overrideErrorText}</div>}

          <div className="plan-batch-status" role="status">
            <strong>{batchRows.length} {batchRows.length === 1 ? 'slot' : 'slots'} selected</strong>
            <span>
              {savingOverrideTime !== null
                ? 'Updating plan…'
                : batch.period ? 'Now pick the last slot of the period.' : 'Pick slots to add or remove them, then choose an action.'}
            </span>
          </div>

          <div
            className="plan-batch-actions"
            onClickCapture={(event) => {
              // On a phone the bar appears where the menu item was just tapped, so ignore the second tap of a double tap
              if (event.timeStamp - batchStartedAt.current < 400) event.stopPropagation()
            }}
          >
            {OVERRIDE_OPTIONS.map((option) => (
              <button
                key={option.action}
                type="button"
                disabled={batchRows.length === 0 || batch.period || savingOverrideTime !== null}
                onClick={() => void setPlanOverride(batchRows, option.action)}
              >
                <span className={option.tone ? `plan-action-menu-icon is-${option.tone}` : 'plan-action-menu-icon'}>{getActionIcon(option.type)}</span>
                {option.label}
              </button>
            ))}

            {batchOverrideRows.length > 0 && (
              <button type="button" disabled={batch.period || savingOverrideTime !== null} onClick={() => void setPlanOverride(batchOverrideRows, 'Clear')}>
                <FontAwesomeIcon icon={faRotateLeft} />
                Automatic
              </button>
            )}

            <button
              type="button"
              className="plan-batch-cancel"
              disabled={savingOverrideTime !== null}
              onClick={endBatch}
            >
              Cancel
            </button>
          </div>
        </div>
      )}

      {(cardCss || hiddenCss) && <style>{`${cardCss}\n${hiddenCss}`}</style>}
      <div ref={scrollRef} className="plan-table-scroll">
        <table ref={tableRef} data-plan-table={tooltipIdPrefix} className={['plan-table', cards ? 'is-cards' : '', debugEnabled ? 'is-debug' : '', { cells: 'is-cell-colours', dots: 'is-dot-colours', underline: 'is-underline-colours' }[planColours], planColours === 'cells' || (cards && smallScreen) ? 'is-filled-actions' : '', rowHeight === 'compact' ? 'is-compact' : '', tableWidth === 'page' ? 'is-page-width' : '', fitToWidth ? 'is-fit' : ''].filter(Boolean).join(' ')}>
          <colgroup>
            <col className="plan-time-column" />
            {/* One col per visible column, or fixed layout (phone landscape) shares the width with the hidden ones */}
            {Array.from({ length: visibleCount - 1 }, (_, index) => <col key={index} />)}
          </colgroup>

          <thead>
            <tr>
              <th>
                <ColumnHeading
                  label="Time"
                  icon={faClock}
                  help="The start time of this Predbat planning slot."
                />
                <DayInView first={formatWeekday(rows[0].time, plan.timezone)} />
              </th>

              <th>
                <ColumnHeading
                  label="Action"
                  icon={faPlay}
                  help="What Predbat plans to do during this slot. Hover over the action icon for an explanation of why this action was chosen."
                />
              </th>

              <th>
                <ColumnHeading
                  label="Import"
                  mobileLabel="Import"
                  icon={faArrowDown}
                  help={
                    debugEnabled
                      ? 'The tariff import rate, followed by the effective rate after conversion losses and battery cycling.'
                      : `The electricity import price for this slot, in ${currencyMinor} per kWh.`
                  }
                />
              </th>

              <th>
                <ColumnHeading
                  label="Export"
                  mobileLabel="Export"
                  icon={faArrowUp}
                  help={
                    debugEnabled
                      ? 'The tariff export rate, followed by the effective rate after conversion losses and battery cycling.'
                      : `The electricity export price for this slot, in ${currencyMinor} per kWh.`
                  }
                />
              </th>

              <th>
                <ColumnHeading
                  label={debugEnabled ? 'PV (10%)' : 'PV'}
                  mobileLabel="PV"
                  icon={faSolarPanel}
                  help={
                    debugEnabled
                      ? 'The main solar forecast, followed by the lower 10% confidence forecast in brackets.'
                      : 'The forecast solar generation during this slot, in kWh.'
                  }
                />
              </th>

              <th>
                <ColumnHeading
                  label={debugEnabled ? 'Load (10%)' : 'Load'}
                  mobileLabel="Load"
                  icon={faHouse}
                  help={
                    debugEnabled
                      ? 'The main load forecast, followed by the lower 10% confidence forecast in brackets.'
                      : 'The forecast household electricity consumption during this slot, in kWh.'
                  }
                />
              </th>

              {debugEnabled && (
                <th>
                  <ColumnHeading
                    label="Clip"
                    help="Solar energy predicted to be lost because of inverter or export limits, in kWh."
                  />
                </th>
              )}

              {showExtraLoad && (
                <th>
                  <ColumnHeading
                    label="XLoad"
                    help="The load forecasts that feed into Load: ML load prediction or the automatic forecast from past days, plus any load_forecast sensors such as PredAI or PredHeat, in kWh."
                  />
                </th>
              )}

              {showCar && (
                <th>
                  <ColumnHeading
                    label="Car"
                    icon={faCar}
                    help="Predicted energy used to charge the car during this plan slot. A clock marks estimated energy from a slot that is not guaranteed."
                  />
                </th>
              )}

              {showIBoost && (
                <th>
                  <ColumnHeading
                    label="iBoost"
                    help="Cumulative energy diverted to iBoost, with the energy added during this slot shown in brackets, in kWh."
                  />
                </th>
              )}

              {showPower && (
                <>
                  <th>
                    <ColumnHeading
                      label="Battery kW"
                      help="Average battery power during this slot, in kW. Positive is discharging, negative is charging."
                    />
                  </th>

                  <th>
                    <ColumnHeading
                      label="Grid kW"
                      help="Average grid power during this slot, in kW. Positive is importing, negative is exporting."
                    />
                  </th>
                </>
              )}

              <th>
                <ColumnHeading
                  label="Target"
                  icon={faCrosshairs}
                  help="The battery target Predbat is aiming for during a charge or export action. Charge actions target an upper SOC; export actions target a lower SOC."
                />
              </th>

              <th>
                <ColumnHeading
                  label="SOC"
                  icon={faBatteryThreeQuarters}
                  help="The predicted battery state of charge at this point in the plan."
                />
              </th>

              <th>
                <ColumnHeading
                  label="Cost"
                  mobileLabel={currencyMinor}
                  help="The estimated change in energy cost during this plan slot."
                />
              </th>

              {showBilling && (
                <>
                  <th>
                    <ColumnHeading
                      label="Billed"
                      mobileLabel="Billed"
                      help="What your supplier billed for this slot (hover for the rate buckets). Blank until they publish it, usually 1-2 days later."
                    />
                  </th>

                  <th>
                    <ColumnHeading
                      label="Diff"
                      mobileLabel="Diff"
                      help="Billed less the Cost column: red when you were billed more than Predbat recorded, green when less. The standing charge is left out of both."
                    />
                  </th>
                </>
              )}

              <th>
                <ColumnHeading
                  label="Total"
                  mobileLabel={currencyMajor}
                  mobileTone="blue"
                  help={plan.plan_daily_cost ? 'Estimated energy cost since midnight, at the start of this slot.' : "Predbat's running estimated energy cost at the start of this slot."}
                />
              </th>

              {showCarbon && (
                <>
                  <th>
                    <ColumnHeading
                      label="CO₂ intensity"
                      mobileLabel="CO₂ intensity"
                      icon={faGaugeSimpleHigh}
                      help="The forecast carbon intensity of grid electricity during this slot, in grams of CO₂ per kWh."
                    />
                  </th>

                  <th>
                    <ColumnHeading
                      label="CO₂ total"
                      mobileLabel="CO₂ total"
                      icon={faGaugeSimpleHigh}
                      mobileTone="blue"
                      help="Predbat's running forecast of net carbon emissions at the start of this slot, in kilograms of CO₂."
                    />
                  </th>
                </>
              )}

              {showSnapshots && (
                <th>
                  <ColumnHeading
                    label="Debug"
                    icon={faDownload}
                    help="Download Predbat's saved state from this slot, to attach to a bug report. Only a limited number are kept."
                  />
                </th>
              )}
            </tr>
          </thead>

          <tbody>
            {rows.map((row, index) => {
              const previousRow = index > 0 ? rows[index - 1] : undefined

              const newDay = !previousRow || planDateKey(previousRow.time, plan.timezone) !== planDateKey(row.time, plan.timezone)

              const actions = getPlannedActions(row)

              const action = actions[0]

              const hasMultipleActions = actions.length > 1

              const reason = getReasonText(plan, row)
              const warnings = row.reasons
                ?.filter((entry) => entry.code === 'status_warning')
                .map((entry) => entry.params.warnings)
                .filter((warning): warning is string => typeof warning === 'string' && warning.length > 0)
                .join('; ') ?? ''

              const pvColour = cellColour(row.pv_color)

              const isCurrent = index === currentRowIndex

              const isPast = readOnly || (currentRowIndex >= 0 && index < currentRowIndex)

              const manualOverride = getManualOverride(row.slot_minute, overrides)

              const menuOpen = openOverrideTime === row.time

              const saving = savingOverrideTime === row.time

              const available = isAvailable(index)

              const pickable = batch !== null && available

              const tooFarAhead = batching && !isPast && !available

              const batchSelected = pickable && batch.times.includes(starts[index])

              const isSavingSession =
                row.import_rate_adjust_type === 'saving' ||
                row.export_rate_adjust_type === 'saving'

              const rateEvent = isSavingSession
                ? RATE_EVENT_DETAILS[row.rate_event_type ?? 'energy_event'] ?? RATE_EVENT_DETAILS.energy_event
                : null

              const curtail = getCurtailLabel(row)

              const actionTooltip = [
                rateEvent?.description ?? '',
                reason || 'No additional explanation is available for this slot.',
                warnings
              ].filter(Boolean).join(' ')

              return (
                <Fragment key={readOnly ? row.time : starts[index]}>
                  {newDay && (
                    <tr className="plan-day-row" data-day={formatWeekday(row.time, plan.timezone)}>
                      <td colSpan={visibleCount}>{formatDateHeading(row.time, plan.timezone)}</td>
                    </tr>
                  )}

                  <tr
                    className={['plan-row', isPast ? 'is-past' : '', isCurrent ? 'is-current' : '', pickable ? 'is-pickable' : '', tooFarAhead ? 'is-too-far-ahead' : '', batchSelected ? 'is-batch-selected' : '']
                      .filter(Boolean)
                      .join(' ')}
                    // While batch selecting, a click anywhere in the row picks the slot instead of opening its menu or an editor
                    title={tooFarAhead ? 'Overrides can only be set up to 48 hours ahead' : undefined}
                    onClickCapture={batch && !isPast ? (event) => {
                      event.stopPropagation()
                      // The explanation of a past slot, which covers the bar on a phone
                      setOpenOverrideTime(null)
                      if (!available || savingOverrideTime !== null) return
                      setOverrideError(null)
                      setSlotBatch(pickBatchSlot(batch, starts.filter((_, item) => isAvailable(item)), starts[index], event.shiftKey))
                    } : undefined}
                  >
                    <td className="plan-time">
                      <span className="plan-weekday">{formatWeekday(row.time, plan.timezone)} </span>
                      {formatTime(row.time, plan.timezone)}

                      {isCurrent && <span className="plan-now-label">Now</span>}
                    </td>

                    <td>
                      {cards && smallScreen && <span className="plan-card-time">{formatTime(row.time, plan.timezone)}{isCurrent && <span className="plan-now-label">Now</span>}</span>}

                      <div
                        className="plan-action-control"
                        onPointerDown={(event) => {
                          event.stopPropagation()
                        }}
                      >
                        <button
                          type="button"
                          className={[
                            'plan-action',
                            hasMultipleActions ? 'plan-action-multiple' : getActionClass(action),
                            manualOverride ? 'is-manual' : ''
                          ]
                            .filter(Boolean)
                            .join(' ')}
                          /*
                           * A past slot opens its explanation sheet only in the
                           * sheet layout (or on a touch tap, below), so it
                           * promises a dialog only there, and reports expanded
                           * whenever its explanation is open. The explanation
                           * reaches screen readers as the button's description
                           * at any width.
                           */
                          aria-pressed={pickable ? batchSelected : undefined}
                          aria-disabled={tooFarAhead || undefined}
                          aria-expanded={pickable || (isPast && !actionSheetLayout && !menuOpen) ? undefined : menuOpen}
                          aria-haspopup={isPast && !pickable && (actionSheetLayout || menuOpen) ? 'dialog' : undefined}
                          aria-describedby={isPast && !menuOpen ? `${tooltipIdPrefix}-tooltip-${index}` : undefined}
                          onPointerDown={(event) => {
                            lastActionPointerType.current = event.pointerType
                          }}
                          onClick={(event) => {
                            // Historical slots cannot be modified; a tap only shows their explanation.
                            if (isPast && !pastSlotClickOpensExplanation(actionSheetLayout, lastActionPointerType.current, event.detail)) {
                              return
                            }

                            setOverrideError(null)
                            setOpenCellEditor(null)
                            setOpenOverrideTime(menuOpen ? null : row.time)
                          }}
                        >
                          {hasMultipleActions ? (
                            <span className="plan-action-badges">
                              {actions.map((plannedAction) => (
                                <span
                                  key={plannedAction}
                                  className={['plan-action-badge', getActionClass(plannedAction)].join(' ')}
                                >
                                  {getActionIcon(plannedAction)}

                                  <span className="plan-action-label">{getActionLabel(plannedAction)}</span>
                                </span>
                              ))}
                            </span>
                          ) : (
                            <>
                              {getActionIcon(action)}

                              <span className="plan-action-label">{getActionLabel(action)}</span>
                            </>
                          )}

                          {isSlowSlot(row) && <span role="img" title="Slow: less than full power" aria-label="Slow: less than full power"><SnailIcon /></span>}

                          {rateEvent && (
                            <span className={`plan-saving-session-badge is-${rateEvent.colour}`}>
                              <FontAwesomeIcon icon={faBolt} aria-hidden="true" />

                              <span>{rateEvent.label}</span>
                            </span>
                          )}

                          {curtail && (
                            <span className="plan-saving-session-badge is-curtail">
                              <FontAwesomeIcon icon={faSolarPanel} aria-hidden="true" />

                              <span>{curtail}</span>
                            </span>
                          )}

                          {warnings && (
                            <FontAwesomeIcon
                              icon={faFlag}
                              className="plan-warning-flag"
                              title={warnings}
                              aria-label={warnings}
                            />
                          )}

                          {manualOverride && (
                            <span
                              className="plan-action-manual-dot"
                              title="Manual override"
                              aria-hidden="true"
                            />
                          )}

                          {pickable ? (
                            <span className="plan-batch-check" aria-hidden="true">
                              {batchSelected && <FontAwesomeIcon icon={faCheck} />}
                            </span>
                          ) : !isPast && (
                            <FontAwesomeIcon
                              icon={faChevronDown}
                              className="plan-action-chevron"
                              aria-hidden="true"
                            />
                          )}
                        </button>

                        {/* The open menu replaces the explanation; unmounting closes it so it cannot reopen out of place. While batch selecting it would cover the slots above. */}
                        {!menuOpen && !pickable && (
                          <Popup passive placement="above" id={`${tooltipIdPrefix}-tooltip-${index}`} className="plan-action-tooltip">
                            {actionTooltip}
                          </Popup>
                        )}

                        {menuOpen && (
                          <div
                            ref={anchorToParent}
                            className="plan-action-menu"
                            role={isPast ? 'dialog' : 'group'}
                            aria-label={`${formatDateHeading(row.time, plan.timezone)}, ${formatTime(row.time, plan.timezone)} ${isPast ? 'explanation' : 'override'}`}
                          >
                            <div className="plan-action-menu-reason">{actionTooltip}</div>

                            {!isPast && (
                              <>
                                <div className="plan-action-menu-divider" />

                                <div className="plan-action-menu-title">
                                  {formatTime(row.time, plan.timezone)} override
                                </div>

                                {OVERRIDE_OPTIONS.map((option) => {
                                  const selected = manualOverride === option.action

                                  return (
                                    <button
                                      key={option.action}
                                      type="button"
                                      className={selected ? 'is-selected' : ''}
                                      disabled={saving}
                                      onClick={() => {
                                        void setPlanOverride([row], option.action)
                                      }}
                                    >
                                      <span className={option.tone ? `plan-action-menu-icon is-${option.tone}` : 'plan-action-menu-icon'}>{getActionIcon(option.type)}</span>

                                      <span>{option.label}</span>

                                      {selected && (
                                        <FontAwesomeIcon
                                          icon={faCheck}
                                          className="plan-action-menu-check"
                                        />
                                      )}
                                    </button>
                                  )
                                })}

                                {manualOverride && (
                                  <>
                                    <div className="plan-action-menu-divider" />

                                    <button
                                      type="button"
                                      className="plan-action-menu-clear"
                                      disabled={saving}
                                      onClick={() => {
                                        void setPlanOverride([row], 'Clear')
                                      }}
                                    >
                                      <FontAwesomeIcon icon={faRotateLeft} />

                                      <span>Automatic</span>
                                    </button>
                                  </>
                                )}

                                {saving && (
                                  <div className="plan-action-menu-status">Updating plan…</div>
                                )}

                                {overrideError?.slot === row.time && (
                                  <div className="plan-action-menu-error" role="alert">
                                    {overrideError.text}
                                  </div>
                                )}

                                {/* The bar can only follow one save, so a batch waits for any that is running */}
                                {available && (
                                  <>
                                    <div className="plan-action-menu-divider" />

                                    <button type="button" disabled={savingOverrideTime !== null} onClick={() => startBatch(starts[index], false)}>
                                      <FontAwesomeIcon icon={faListCheck} className="plan-action-menu-icon" />
                                      <span>Batch select</span>
                                    </button>

                                    <button type="button" disabled={savingOverrideTime !== null} onClick={() => startBatch(starts[index], true)}>
                                      <FontAwesomeIcon icon={faArrowsUpDown} className="plan-action-menu-icon" />
                                      <span>Select period</span>
                                    </button>
                                  </>
                                )}
                              </>
                            )}
                          </div>
                        )}
                      </div>
                    </td>

                    <RateCell
                      row={row}
                      timezone={plan.timezone}
                      type="import"
                      showCarRate={readOnly}
                      overrides={overrides}
                      isPast={isPast}
                      batching={batching}
                      debugEnabled={debugEnabled}
                      currencyMinor={currencyMinor}
                      showUnit={!shortMoney}
                      onOverrideSubmitted={onOverrideSubmitted}
                      onSaveFailed={(text) => setOverrideError({ slot: row.time, text })}
                      open={openCellEditor === `rate:${row.time}:import`}
                      onToggle={() => {
                        const key = `rate:${row.time}:import`

                        toggleCellEditor(key)
                      }}
                      onClose={() => {
                        setOpenCellEditor(null)
                      }}
                    />

                    <RateCell
                      row={row}
                      timezone={plan.timezone}
                      type="export"
                      overrides={overrides}
                      isPast={isPast}
                      batching={batching}
                      debugEnabled={debugEnabled}
                      currencyMinor={currencyMinor}
                      showUnit={!shortMoney}
                      onOverrideSubmitted={onOverrideSubmitted}
                      onSaveFailed={(text) => setOverrideError({ slot: row.time, text })}
                      open={openCellEditor === `rate:${row.time}:export`}
                      onToggle={() => {
                        const key = `rate:${row.time}:export`

                        toggleCellEditor(key)
                      }}
                      onClose={() => {
                        setOpenCellEditor(null)
                      }}
                    />

                    <td
                      className={[
                        'plan-number',
                        'plan-pv-value',
                        row.pv_forecast > 0 ? 'is-generating' : '',
                        row.pv_color?.toUpperCase() === PV_COLOR_CURTAILED ? 'is-curtailed' : '',
                        pvColour ? 'has-plan-cell-colour' : ''
                      ].filter(Boolean).join(' ')}
                      style={pvColour}
                    >
                      <ScenarioValue tip={scenarioText(plan, row, 'pv_forecast', row.pv_forecast, formatEnergy)}><span className="plan-colour-value">{row.pv_forecast.toFixed(2)}</span></ScenarioValue>
                      {debugEnabled && (row.pv_forecast10 ?? 0) > 0 && (
                        <small className="plan-debug-value">
                          ({row.pv_forecast10?.toFixed(2)})
                        </small>
                      )}
                    </td>

                    <LoadCell
                      row={row}
                      scenarioTip={scenarioText(plan, row, 'load_forecast', row.load_forecast, formatEnergy)}
                      timezone={plan.timezone}
                      overrides={overrides}
                      isPast={isPast}
                      batching={batching}
                      debugEnabled={debugEnabled}
                      onOverrideSubmitted={onOverrideSubmitted}
                      onSaveFailed={(text) => setOverrideError({ slot: row.time, text })}
                      open={openCellEditor === `load:${row.time}`}
                      onToggle={() => {
                        toggleCellEditor(`load:${row.time}`)
                      }}
                      onClose={() => {
                        setOpenCellEditor(null)
                      }}
                    />

                    {debugEnabled && (
                      <td className="plan-number plan-debug-column">
                        {(row.clipped ?? 0) === 0 ? '—' : row.clipped?.toFixed(2)}
                      </td>
                    )}

                    {showExtraLoad && (
                      <td className="plan-number plan-debug-column">{row.extra_load || '—'}</td>
                    )}

                    {showCar && (
                      <td
                        className={[
                          'plan-number',
                          'plan-car',
                          (row.car_charging ?? 0) > 0 ? 'is-charging' : ''
                        ]
                          .filter(Boolean)
                          .join(' ')}
                      >
                        {(row.car_charging ?? 0) > 0 || (row.car_charging_cancelled ?? 0) > 0 ? (
                          <span className="plan-car-value">
                            <FontAwesomeIcon icon={faCar} />

                            <span>
                              {(row.car_charging ?? 0) > 0 && row.car_charging?.toFixed(2)}
                              {(row.car_charging_cancelled ?? 0) > 0 && (
                                <>
                                  {(row.car_charging ?? 0) > 0 ? ' +' : ''}
                                  <span
                                    className="plan-car-value"
                                    title="Scheduled car charging slot, not guaranteed"
                                    role="img"
                                    aria-label={`${row.car_charging_cancelled?.toFixed(2)} kWh — Scheduled car charging slot, not guaranteed`}
                                  >
                                    {row.car_charging_cancelled?.toFixed(2)}
                                    <FontAwesomeIcon icon={faClock} />
                                  </span>
                                </>
                              )}
                            </span>
                          </span>
                        ) : (
                          '—'
                        )}
                      </td>
                    )}

                    {showIBoost && (
                      <td
                        className={[
                          'plan-number',
                          (row.iboost_change ?? 0) > 0 && row.iboost_color ? 'has-plan-cell-colour' : ''
                        ].filter(Boolean).join(' ')}
                        style={cellColour((row.iboost_change ?? 0) > 0 ? row.iboost_color : undefined)}
                      >
                        {(row.iboost_change ?? 0) > 0 ? (
                          <span className="plan-colour-value">{(row.iboost ?? 0).toFixed(2)} (+{(row.iboost_change ?? 0).toFixed(2)})</span>
                        ) : (row.iboost ?? 0) > 0 ? (
                          (row.iboost ?? 0).toFixed(2)
                        ) : (
                          '—'
                        )}
                      </td>
                    )}

                    {showPower && (
                      <>
                        <td className="plan-number">{row.battery_power?.toFixed(2) ?? '—'}</td>
                        <td className="plan-number">{row.grid_power?.toFixed(2) ?? '—'}</td>
                      </>
                    )}

                    <TargetCell
                      showUnit={!shortPercent}
                      row={row}
                      timezone={plan.timezone}
                      overrides={overrides}
                      debugEnabled={debugEnabled}
                      isPast={isPast}
                      batching={batching}
                      open={openCellEditor === `target:${row.time}`}
                      onToggle={() => {
                        const key = `target:${row.time}`

                        toggleCellEditor(key)
                      }}
                      onClose={() => {
                        setOpenCellEditor(null)
                      }}
                      onOverrideSubmitted={onOverrideSubmitted}
                      onSaveFailed={(text) => setOverrideError({ slot: row.time, text })}
                    />

                    <td
                      className="plan-number plan-soc has-plan-cell-colour"
                      style={cellColour(getSocColour(row.soc_percent, socBoundaries))}
                    >
                      <span className="plan-value-with-indicator">
                        <ScenarioValue tip={scenarioText(plan, row, 'soc_percent', row.soc_percent, (value) => `${value}%`)}><span className="plan-colour-value">{cellPercent(row.soc_percent)}</span></ScenarioValue>
                        {row.alert && <FontAwesomeIcon icon={faCloudBolt} title="Weather alert" aria-label="Weather alert" />}
                      </span>
                    </td>

                    <td
                      className={['plan-number', Math.abs(row.cost_change) >= 0.005 && row.cost_color ? 'has-plan-cell-colour' : ''].filter(Boolean).join(' ')}
                      style={cellColour(Math.abs(row.cost_change) >= 0.005 ? row.cost_color : undefined)}
                    >
                      <ScenarioValue tip={scenarioText(plan, row, 'cost_change', row.cost_change, formatCostChange)}><span className="plan-colour-value">{Math.round(row.cost_change * 100) > 0 ? '+' : ''}{cellCost(row.cost_change)}</span></ScenarioValue>
                    </td>

                    {showBilling && (
                      <>
                        <BilledCell row={row} money={cellCost} minor={currencyMinor} />
                        <BillingDiffCell diff={row.billing_diff} money={cellCost} />
                      </>
                    )}

                    <td className="plan-number">
                      <ScenarioValue tip={scenarioText(plan, row, 'total_cost', totalCost(index), formatCost, scenarioTotalCost(index))}>{cellTotal(totalCost(index))}</ScenarioValue>
                    </td>

                    {showCarbon && (
                      <>
                        <td
                          className={['plan-number', row.carbon_intensity_color ? 'has-plan-cell-colour' : ''].filter(Boolean).join(' ')}
                          style={cellColour(row.carbon_intensity_color)}
                        >
                          <span className="plan-colour-value">{row.carbon_intensity?.toFixed(0) ?? '—'}</span>
                        </td>

                        <td
                          className={['plan-number', Math.abs(row.carbon_change ?? 0) >= 10 && row.carbon_color ? 'has-plan-cell-colour' : ''].filter(Boolean).join(' ')}
                          style={cellColour(Math.abs(row.carbon_change ?? 0) >= 10 ? row.carbon_color : undefined)}
                        >
                          <span className="plan-colour-value">{row.total_carbon?.toFixed(2) ?? '—'}</span>
                        </td>
                      </>
                    )}

                    {showSnapshots && (
                      <td className="plan-number plan-snapshot">
                        {rowSnapshots[index] && (
                          <a href={`../debug_history_download?id=${encodeURIComponent(rowSnapshots[index].id)}`} aria-label={`Download the debug snapshot from ${formatTime(row.time, plan.timezone)}`}>
                            <FontAwesomeIcon icon={faDownload} aria-hidden="true" /> Download
                          </a>
                        )}
                      </td>
                    )}
                  </tr>
                </Fragment>
              )
            })}
          </tbody>

          {plan.totals && (
            <tfoot>
              <tr className="plan-totals-row">
                <td colSpan={isHidden('export') ? 3 : 4}>Plan total</td>
                <td className={plan.totals.pv_forecast > 0 ? 'plan-pv-value is-generating' : ''}>
                  {plan.totals.pv_forecast.toFixed(2)}
                </td>
                <td>{plan.totals.load_forecast.toFixed(2)}</td>
                {debugEnabled && <td>{(plan.totals.clipped ?? 0).toFixed(2)}</td>}
                {showExtraLoad && <td>{(plan.totals.extra_load ?? 0).toFixed(2)}</td>}
                {showCar && <td>{(plan.totals.car_charging ?? 0).toFixed(2)}</td>}
                {showIBoost && <td>{(plan.totals.iboost ?? 0) > 0 ? (plan.totals.iboost ?? 0).toFixed(2) : '—'}</td>}
                {showPower && <><td>—</td><td>—</td></>}
                <td>—</td>
                <td>{cellPercent(plan.totals.soc_percent)}</td>
                <td>—</td>
                {showBilling && (
                  <>
                    <td>—</td>
                    <td>—</td>
                  </>
                )}
                <td>{cellTotal(plan.totals.total_cost)}</td>
                {showCarbon && (
                  <>
                    <td>—</td>
                    <td>{plan.totals.total_carbon?.toFixed(2) ?? '—'}</td>
                  </>
                )}
                {showSnapshots && <td></td>}
              </tr>
            </tfoot>
          )}
        </table>
      </div>
      {shortPercent && (
        <p className="plan-units">
          {units.map(({ names, unit }) => <span key={unit}>{names}: <strong>{unit}</strong></span>)}
        </p>
      )}
    </section>
  )
}
