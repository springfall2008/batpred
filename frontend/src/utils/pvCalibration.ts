import type { PvCalibrationChartData } from '../types/charts'

/** Ratios above this are drawn at the top of the chart; the tooltip gives the real one. */
export const maxDrawnRatio = 3
const dayMs = 24 * 60 * 60 * 1000

export type EvidencePoint = { x: number; y: number; ratio?: number; kwh?: number }
export type EvidenceLine = {
  label: string
  colour: string
  points: EvidencePoint[]
  kind: 'dots' | 'hollow' | 'line' | 'dotted'
  /** For dots: each one's radius and how strongly it is drawn, 0 to 1. */
  radii?: number[]
  strengths?: number[]
}

const colours = { evidence: '#d97706', unshrunk: '#7f8ea3', applied: '#3b82f6', down: '#7f8ea3' }

/** A minute of the day as HH:MM. */
export function minuteLabel(minute: number): string {
  const rounded = Math.round(minute)
  return `${String(Math.floor(rounded / 60)).padStart(2, '0')}:${String(rounded % 60).padStart(2, '0')}`
}

/** A YYYY-MM-DD day as a day number, so days are evenly spaced whatever the clocks do. */
export function dayNumber(day: string): number {
  return Date.parse(`${day}T00:00:00Z`) / dayMs
}

/** The timestamp a day number starts at, to be formatted in UTC. */
export function dayTimestamp(day: number): number {
  return Math.round(day) * dayMs
}

function dot(x: number, ratio: number, kwh: number): EvidencePoint {
  return { x, y: Math.min(ratio, maxDrawnRatio), ratio, kwh }
}

/** Radii from 3 to 8 pixels, by forecast energy. */
function radii(energies: number[]): number[] {
  const most = energies.reduce((largest, kwh) => Math.max(largest, kwh), 0.001)
  return energies.map((kwh) => 3 + (5 * kwh) / most)
}

/** Every stored day's half hours, against the factor for each slot that has evidence of its own. */
export function slotLines(slots: NonNullable<PvCalibrationChartData['slots']>): EvidenceLine[] {
  const shown = new Set(slots.evidence_minutes)
  // NaN breaks the line where a slot has no evidence of its own
  const factors = (values: Record<string, number>) => Object.keys(values).map(Number).sort((left, right) => left - right)
    .map((minute) => ({ x: minute, y: shown.has(minute) ? values[minute] : NaN }))
  return [
    {
      label: 'Stored days', colour: colours.evidence, kind: 'dots',
      points: slots.points.map(([minute, ratio, kwh]) => dot(minute, ratio, kwh)),
      radii: radii(slots.points.map((point) => point[2])),
      strengths: slots.points.map((point) => Math.min(1, Math.max(point[3], 0.2)))
    },
    { label: 'Unshrunk', colour: colours.unshrunk, kind: 'dotted', points: factors(slots.raw_adj) },
    { label: 'Applied', colour: colours.applied, kind: 'line', points: factors(slots.adj) }
  ]
}

/** Each whole day against the day factor. Down days are not used, so they are drawn hollow. */
export function dayLines(days: NonNullable<PvCalibrationChartData['days']>): EvidenceLine[] {
  const drawn = days.points.flatMap(([day, ratio, kwh, down]) => ratio === null ? [] : [{ point: dot(dayNumber(day), ratio, kwh), down }])
  const used = drawn.filter(({ down }) => !down).map(({ point }) => point)
  const numbers = days.points.map(([day]) => dayNumber(day))
  const across = (factor: number) => numbers.length ? [{ x: Math.min(...numbers), y: factor }, { x: Math.max(...numbers), y: factor }] : []
  return [
    { label: 'Days', colour: colours.evidence, kind: 'dots', points: used, radii: radii(used.map((point) => point.kwh ?? 0)) },
    { label: 'Down days (skipped)', colour: colours.down, kind: 'hollow', points: drawn.filter(({ down }) => down).map(({ point }) => point) },
    { label: 'Unshrunk', colour: colours.unshrunk, kind: 'dotted', points: across(days.raw_total) },
    { label: 'Applied', colour: colours.applied, kind: 'line', points: across(days.total) }
  ]
}
