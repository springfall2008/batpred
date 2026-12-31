import { useState } from 'react'

import { comparePayback, pence, pounds, type AnnualRun } from '../utils/annual'
import ConfirmDialog from './ConfirmDialog'

const quantity = (value: number | null | undefined, unit: string) => typeof value === 'number' ? `${Number(value.toFixed(2))} ${unit}` : '—'

type AnnualCompareProps = { runs: AnnualRun[], selected: string, onSelect: (run: string) => void, onDelete: (run: string) => void }

/** Every stored run side by side, newest first. */
export default function AnnualCompare({ runs, selected, onSelect, onDelete }: AnnualCompareProps) {
  const [deleting, setDeleting] = useState<AnnualRun | null>(null)
  if (!runs.length) return <p className="annual-card">No runs are stored yet. Run some simulations to compare them here.</p>
  return (
    <section className="annual-card">
      <div className="annual-scroll" tabIndex={0} role="region" aria-label="Plan comparison"><table className="annual-compare">
        <thead><tr>{['Run', 'Solar', 'Battery', 'System cost', 'Baseline', 'Import', 'Export', 'Cost with Predbat', 'Saving against no system', 'PV only pays back in', 'PV + battery pays back in', 'With Predbat pays back in'].map((heading) => <th scope="col" key={heading}>{heading}</th>)}<td /></tr></thead>
        <tbody>{runs.map((run) => {
          const { summary, tariffs } = run
          return (
            <tr key={run.id} className={run.id === selected ? 'is-selected' : ''}>
              <th scope="row"><button type="button" className="annual-link" onClick={() => onSelect(run.id)}>{run.label}</button><small>{run.id}</small></th>
              <td>{quantity(summary.total_kwp, 'kWp')}</td>
              <td>{quantity(summary.battery_kwh, 'kWh')}</td>
              <td>{typeof summary.total_gbp === 'number' ? pounds(summary.total_gbp) : '—'}{summary.quoted && <small title="From a quote you entered, not the cost model">quoted</small>}</td>
              {(['baseline', 'import', 'export'] as const).map((side) => <td key={side} title={tariffs[side]?.title || undefined}>{tariffs[side]?.name ?? '—'}</td>)}
              <td>{pence(summary.cost_with_predbat_p)}</td>
              <td>{pence(summary.saving_vs_none_p)}</td>
              {(['pv_only', 'pv_battery', 'pv_battery_predbat'] as const).map((key) => { const { text, title } = comparePayback(summary, key); return <td key={key} title={title || undefined}>{text}{title && <span className="visually-hidden">{title}</span>}</td> })}
              <td><button type="button" className="button" aria-label={`Delete ${run.label} (${run.id})`} onClick={() => setDeleting(run)}>Delete</button></td>
            </tr>
          )
        })}</tbody>
      </table></div>
      {deleting && <ConfirmDialog title="Delete run" confirmLabel="Delete" onConfirm={() => onDelete(deleting.id)} onClose={() => setDeleting(null)}><p>Delete {deleting.label}? It can’t be recovered, so you would have to run the simulation again.</p></ConfirmDialog>}
    </section>
  )
}
