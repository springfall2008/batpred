export type CurrencySymbols = string | readonly string[] | null | undefined

export type ResolvedCurrencySymbols = {
  major: string
  minor: string
}

/** Normalise Predbat's configured major/minor symbols from YAML or legacy string data. */
export function resolveCurrencySymbols(symbols: CurrencySymbols): ResolvedCurrencySymbols {
  const values = Array.isArray(symbols)
    ? symbols
    : typeof symbols === 'string'
      ? Array.from(symbols)
      : []

  return {
    major: values[0] || '£',
    minor: values[1] || 'p'
  }
}

/** Format a value already expressed in the configured major currency unit, in the browser's locale when an ISO code is known. */
export function formatMajorCurrency(value: number, symbol: string, code?: string | null): string {
  if (code) {
    try {
      // signDisplay 'negative' keeps a value that rounds to zero from showing as -0.00; Predbat's minor unit is always 1/100, so always two decimals (JPY, KWD...)
      return new Intl.NumberFormat(undefined, { style: 'currency', currency: code, currencyDisplay: 'narrowSymbol', signDisplay: 'negative', minimumFractionDigits: 2, maximumFractionDigits: 2 }).format(value)
    } catch {
      // An unknown code falls back to the configured symbol
    }
  }
  const sign = value < 0 ? '-' : ''
  return `${sign}${symbol}${Math.abs(value).toFixed(2)}`
}

/** Format an electricity rate using Predbat's configured minor currency unit. */
export function formatRate(value: number, minorSymbol: string): string {
  return `${value.toFixed(2)}${minorSymbol}/kWh`
}
