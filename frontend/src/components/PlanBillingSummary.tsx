import type { BillingSummary, Plan } from '../types/plan'
import { formatMajorCurrency, resolveCurrencySymbols } from '../utils/currency'
import { formatPlanTime } from '../utils/planTime'

import './PlanBillingSummary.css'

type PlanBillingSummaryProps = {
  plan: Plan
}

const plural = (count: number, word: string) => `${count} ${word}${count === 1 ? '' : 's'}`

// "Predbat vs billed" kWh, with ? when Predbat has no figure of its own
function kwhPair(pair: BillingSummary['import_kwh'] | undefined) {
  if (!pair || pair[1] === null) return '—'
  return `${pair[0] ?? '?'} vs ${pair[1]}`
}

/** The strip above a History view's table: the day's Predbat cost against what the supplier billed, as the classic page shows it. */
export default function PlanBillingSummary({ plan }: PlanBillingSummaryProps) {
  const summary = plan.billing_summary
  if (!summary) return null

  const { major } = resolveCurrencySymbols(plan.currency_symbols)
  const money = (value: number | null | undefined) => typeof value === 'number' ? formatMajorCurrency(value, major, plan.currency_code) : '—'
  // Sign and colour from the whole minor unit shown, so a difference that rounds to 0.00 is neither + nor coloured
  const diffMinor = Math.round((summary.diff ?? 0) * 100)
  const diffTone = diffMinor > 0 ? 'is-more' : diffMinor < 0 ? 'is-less' : ''
  const supplier = summary.supplier ? summary.supplier.charAt(0).toUpperCase() + summary.supplier.slice(1) : 'supplier'
  const hasCredits = summary.credits > 0 || summary.credits_pending > 0

  let complete = ''
  const until = summary.billed_until ? new Date(summary.billed_until) : null
  if (until && !Number.isNaN(until.getTime())) {
    complete = `billed to ${formatPlanTime(until, plan.timezone, { weekday: 'short', hour: '2-digit', minute: '2-digit' })}`
    if (summary.missing_slots > 0) complete += ` (${plural(summary.missing_slots, 'slot')} before that not billed yet, shown as —)`
  }

  const worth = (value: number | null | undefined) => value === null || value === undefined ? '' : `, about ${money(value)}`
  let awarded = ''
  if (summary.saving_awarded !== null && summary.saving_awarded !== undefined) {
    awarded = ` (${summary.saving_awarded} awarded${worth(summary.saving_awarded_value)}${summary.saving_awarded_pending > 0 ? ', more to come' : ''})`
  } else if (summary.saving_awarded_pending > 0) {
    awarded = ' (not awarded yet)'
  }

  const tiles: [string, string, string?][] = [
    ['Predbat cost', money(summary.predbat_cost)],
    [`Billed (${supplier})`, money(summary.billed_cost)],
    ...(hasCredits ? [['Credits*', summary.credits > 0 ? money(-summary.credits) : 'pending'] as [string, string]] : []),
    ...(summary.axle_slots > 0 ? [['Axle (est.)†', money(-summary.axle)] as [string, string]] : []),
    ...(summary.saving_slots > 0 ? [['Saving session (est.)§', `${summary.saving_points} pts${worth(summary.saving_points_valued ? summary.saving_value : null)}${awarded}`] as [string, string]] : []),
    ['Difference', `${diffMinor > 0 ? '+' : ''}${money(summary.diff)}`, diffTone],
    ['Import kWh', kwhPair(summary.import_kwh)],
    ['Export kWh', kwhPair(summary.export_kwh)],
    ['Standing charge‡', `${money(summary.standing_predbat)} vs ${money(summary.standing_billed)}`]
  ]

  const notes = [
    complete,
    summary.export_pending_slots > 0 ? `${plural(summary.export_pending_slots, 'slot')} billed for import only (export not billed yet), left out of these totals` : '',
    hasCredits ? `* Weekend Happy Hour import is billed at the full rate and refunded as a credit${summary.credits_pending > 0 ? ` (${summary.credits_pending} not posted yet)` : ''}; the Difference is after credits` : '',
    summary.axle_slots > 0 ? '† Axle VPP event slots: Predbat priced in the event price, which Axle pays separately and isn’t on the bill (on import during an export event it is only a planning cost); estimated from Predbat’s recorded kWh, and the Diff and Difference are after it' : '',
    summary.saving_slots > 0 ? `§ Octopus saving session slots: rewarded in Octopoints, not money, so the price Predbat gave the session (${money(summary.saving_value)} here) is left out of the Predbat cost, Diff and Difference; the points are estimated from Predbat’s recorded kWh at the session’s rate, while Octopus awards them for the import cut against its own baseline, so what it awards can differ` : '',
    '‡ Cost includes the day’s standing charge in the midnight slot, as on the other plan views, while the bill spreads it over every half hour; the Predbat cost, Billed, Diff and Difference leave it out and it is compared here instead',
    summary.import_only ? 'import only: no export billing is read, so the bill is compared with Predbat’s import cost' : '',
    'slots not yet billed are left out'
  ].filter(Boolean)

  return (
    <section className="plan-billing-summary" aria-label="Billing">
      <dl className="plan-billing-tiles">
        {tiles.map(([label, value, tone]) => (
          <div className="plan-billing-tile" key={label}>
            <dt>{label}</dt>
            <dd className={tone || undefined}>{value}</dd>
          </div>
        ))}
      </dl>
      <p className="plan-billing-notes">{notes.join(' · ')}</p>
    </section>
  )
}
