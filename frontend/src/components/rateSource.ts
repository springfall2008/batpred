/**
 * How a plan rate was obtained, from the rate's adjust type in the plan JSON
 * (import_rate_adjust_type / export_rate_adjust_type).
 *
 * A rate with no adjust type is the tariff's published price and gets no marker.
 * Estimated rates are not published yet; adjusted rates were changed by the user's configuration.
 * Saving-session rates ("saving") are shown as energy events, and manual rates ("manual") by the manual override dot,
 * which follows the live override list rather than the plan snapshot, so neither gets a marker here.
 */
export type RateSourceKind = 'estimated' | 'adjusted'

export type RateSource = {
  kind: RateSourceKind
  /** Text marker shown after the rate; null when the cell shows the Nord Pool icon instead. */
  marker: string | null
  label: string
  description: string
}

const RATE_SOURCES: Record<string, RateSource> = {
  copy: {
    kind: 'estimated',
    marker: '?',
    label: 'Estimated rate',
    description: 'Not published yet: estimated from earlier rates, normally the same time the day before.'
  },
  offset: {
    kind: 'estimated',
    marker: '?',
    label: 'Estimated rate with offset',
    description: 'Not published yet: estimated from earlier rates, plus the future rate offset.'
  },
  future: {
    kind: 'estimated',
    marker: null,
    label: 'Predicted rate',
    description: 'Predicted rate: Predbat is using Nord Pool data until the tariff publishes this period’s rate.'
  },
  user: {
    kind: 'adjusted',
    marker: '=',
    label: 'Rate override',
    description: 'Replaced by a rate override from the configuration.'
  },
  increment: {
    kind: 'adjusted',
    marker: '±',
    label: 'Rate increment',
    description: 'The tariff rate plus an increment from a rate override in the configuration.'
  }
}

const DISPATCH_SOURCE: RateSource = {
  kind: 'adjusted',
  marker: 'D',
  label: 'Dispatch rate',
  description: 'Cheaper because of a smart-charge dispatch, such as Intelligent Octopus. A planned dispatch can still move or be withdrawn.'
}

const UNKNOWN_SOURCE: RateSource = {
  kind: 'estimated',
  marker: '?',
  label: 'Estimated rate',
  description: 'Not the tariff’s published rate.'
}

/** Return how a rate was obtained, or null for a published tariff rate (or a saving-session or manual rate). */
export function getRateSource(adjustType?: string | null, dispatch = false): RateSource | null {
  if (!adjustType && dispatch) {
    return DISPATCH_SOURCE
  }

  if (!adjustType || adjustType === 'saving' || adjustType === 'manual') {
    return null
  }

  return RATE_SOURCES[adjustType] ?? UNKNOWN_SOURCE
}
