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

const currencyFormatters = new Map<string, Intl.NumberFormat | null>()

/** A formatter for an ISO code, or null when the code is unknown or its symbol isn't the configured one. */
function currencyFormatter(code: string, symbol: string): Intl.NumberFormat | null {
  const key = `${code}|${symbol}`
  if (!currencyFormatters.has(key)) {
    let formatter: Intl.NumberFormat | null = null
    try {
      // signDisplay 'negative' keeps a value that rounds to zero from showing as -0.00; Predbat's minor unit is always 1/100, so always two decimals (JPY, KWD...)
      formatter = new Intl.NumberFormat(undefined, { style: 'currency', currency: code, currencyDisplay: 'narrowSymbol', signDisplay: 'negative', minimumFractionDigits: 2, maximumFractionDigits: 2 })
      // Home Assistant defaults to EUR, so a £ install that never changed it must keep its own symbol
      if (formatter.formatToParts(0).find((part) => part.type === 'currency')?.value !== symbol) formatter = null
    } catch {
      // An unknown code falls back to the configured symbol
    }
    currencyFormatters.set(key, formatter)
  }
  return currencyFormatters.get(key) ?? null
}

/** Format a value already expressed in the configured major currency unit, in the browser's locale when an ISO code matching the symbol is known. */
export function formatMajorCurrency(value: number, symbol: string, code?: string | null): string {
  const formatter = code ? currencyFormatter(code, symbol) : null
  if (formatter) return formatter.format(value)
  const amount = Math.abs(value).toFixed(2)
  // Sign from the rounded figure, so a value that shows as 0.00 never prints "-0.00".
  const sign = value < 0 && Number(amount) !== 0 ? '-' : ''
  return `${sign}${symbol}${amount}`
}

/** The same number as formatMajorCurrency(), without its symbol. */
export function formatMajorNumber(value: number, symbol: string, code?: string | null): string {
  const formatter = code ? currencyFormatter(code, symbol) : null
  if (!formatter) return formatMajorCurrency(value, '')
  return formatter.formatToParts(value).filter((part) => part.type !== 'currency').map((part) => part.value).join('').trim()
}

/** Format a major-unit amount, in the minor unit below 1 (88.0p rather than £0.88) so small sums keep their precision. */
export function formatSmallMoney(value: number, symbols: ResolvedCurrencySymbols, code?: string | null): string {
  if (Math.abs(value) >= 1) {
    return formatMajorCurrency(value, symbols.major, code)
  }

  const amount = (Math.abs(value) * 100).toFixed(1)
  return `${value < 0 && amount !== '0.0' ? '-' : ''}${amount}${symbols.minor}`
}

/** Format to two decimals without the sign that toFixed() leaves on a value rounding to zero (-0.00). */
export function formatTwoDecimals(value: number): string {
  return value.toFixed(2).replace(/^-0\.00$/, '0.00')
}

/** Format an electricity rate using Predbat's configured minor currency unit. */
export function formatRate(value: number, minorSymbol: string): string {
  return `${formatTwoDecimals(value)}${minorSymbol}/kWh`
}
