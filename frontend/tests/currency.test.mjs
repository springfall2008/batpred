import assert from 'node:assert/strict'
import fs from 'node:fs'
import { test } from 'node:test'
import { fileURLToPath } from 'node:url'

import { runTs } from './load-ts.mjs'

const utilityPath = fileURLToPath(new URL('../src/utils/currency.ts', import.meta.url))

function loadCurrencyUtilities() {
  const source = fs.readFileSync(utilityPath, 'utf8')
  return runTs(source)
}

test('currency symbols support configured arrays and legacy strings', () => {
  const { resolveCurrencySymbols } = loadCurrencyUtilities()

  assert.deepEqual({ ...resolveCurrencySymbols(['€', 'c']) }, { major: '€', minor: 'c' })
  assert.deepEqual({ ...resolveCurrencySymbols('$c') }, { major: '$', minor: 'c' })
  assert.deepEqual({ ...resolveCurrencySymbols(undefined) }, { major: '£', minor: 'p' })
})

test('currency values and rates use their configured symbols', () => {
  const { formatMajorCurrency, formatRate } = loadCurrencyUtilities()

  assert.equal(formatMajorCurrency(1.25, '€'), '€1.25')
  assert.equal(formatMajorCurrency(-0.5, '$'), '-$0.50')
  assert.equal(formatMajorCurrency(-0.004, '£'), '£0.00')
  assert.equal(formatRate(12.345, 'c'), '12.35c/kWh')
})

// The test machine's own locale, with the implementation's options, so the tests pass whatever locale they run in
function localCurrency(code) {
  const formatter = new Intl.NumberFormat(undefined, { style: 'currency', currency: code, currencyDisplay: 'narrowSymbol', minimumFractionDigits: 2, maximumFractionDigits: 2 })
  return { symbol: formatter.formatToParts(0).find((part) => part.type === 'currency').value, format: (value) => formatter.format(value) }
}

test('an ISO currency code formats money in the browser locale', () => {
  const { formatMajorCurrency } = loadCurrencyUtilities()
  const sek = localCurrency('SEK')

  assert.equal(formatMajorCurrency(1234.5, sek.symbol, 'SEK'), sek.format(1234.5))
  assert.equal(formatMajorCurrency(-2, sek.symbol, 'SEK'), sek.format(-2))
  assert.equal(formatMajorCurrency(-0.004, sek.symbol, 'SEK'), sek.format(0))
})

test('an unknown currency code falls back to the configured symbol', () => {
  const { formatMajorCurrency } = loadCurrencyUtilities()

  assert.equal(formatMajorCurrency(1.25, '€', 'NOT-A-CODE'), '€1.25')
  assert.equal(formatMajorCurrency(1.25, '€', null), '€1.25')
})

test('a currency code keeps two decimals as Predbat works in hundredths', () => {
  const { formatMajorCurrency } = loadCurrencyUtilities()

  for (const code of ['JPY', 'KWD']) {
    const local = localCurrency(code)
    assert.equal(formatMajorCurrency(1.5, local.symbol, code), local.format(1.5))
  }
})

test('a currency code whose symbol is not the configured one is ignored', () => {
  const { formatMajorCurrency } = loadCurrencyUtilities()

  // Home Assistant left at its default EUR on a £ install
  assert.equal(formatMajorCurrency(1.25, '£', 'EUR'), '£1.25')
  assert.equal(formatMajorCurrency(-0.5, '£', 'EUR'), '-£0.50')
})

test('small amounts show in the minor unit so they keep their precision', () => {
  const { formatSmallMoney } = loadCurrencyUtilities()
  const symbols = { major: '£', minor: 'p' }

  assert.equal(formatSmallMoney(0.88, symbols), '88.0p')
  assert.equal(formatSmallMoney(-0.103, symbols), '-10.3p')
  assert.equal(formatSmallMoney(1.234, symbols), '£1.23')
})

test('small amounts of 1 or more follow a matching currency code', () => {
  const { formatSmallMoney } = loadCurrencyUtilities()
  const sek = localCurrency('SEK')
  const symbols = { major: sek.symbol, minor: 'öre' }

  assert.equal(formatSmallMoney(12.5, symbols, 'SEK'), sek.format(12.5))
  assert.equal(formatSmallMoney(0.88, symbols, 'SEK'), '88.0öre')
  assert.equal(formatSmallMoney(1.234, { major: '£', minor: 'p' }, 'EUR'), '£1.23')
})

test('a negative value that rounds to zero has no minus sign', () => {
  const { formatRate, formatSmallMoney, formatTwoDecimals } = loadCurrencyUtilities()

  assert.equal(formatTwoDecimals(-0.001), '0.00')
  assert.equal(formatTwoDecimals(-0.01), '-0.01')
  assert.equal(formatTwoDecimals(-10), '-10.00')
  assert.equal(formatRate(-0.004, 'p'), '0.00p/kWh')
  assert.equal(formatSmallMoney(-0.0001, { major: '£', minor: 'p' }), '0.0p')
})

test('a number without its symbol keeps the separators it has with one', () => {
  class German extends Intl.NumberFormat { constructor(_locale, options) { super('de-DE', options) } }
  const { formatMajorNumber } = runTs(fs.readFileSync(utilityPath, 'utf8'), { Intl: { NumberFormat: German } })

  assert.equal(formatMajorNumber(1234.56, '€', 'EUR'), '1.234,56')
  assert.equal(formatMajorNumber(-1.5, '€', 'EUR'), '-1,50')
  // No code, or one that isn't the configured symbol, has no locale format to follow
  assert.equal(formatMajorNumber(1234.56, '€'), '1234.56')
  assert.equal(formatMajorNumber(-1.5, '£', 'EUR'), '-1.50')
})
