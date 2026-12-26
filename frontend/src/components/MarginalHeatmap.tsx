import type { MarginalCostsChartData } from '../types/charts'
import { formatTwoDecimals } from '../utils/currency'
import { heatColour } from '../utils/marginalHeatmap'

import './MarginalHeatmap.css'

/** The forecast windows as a coloured table, to show when extra energy will be cheapest. */
export default function MarginalHeatmap({ data }: { data: MarginalCostsChartData }) {
  const { windows, currency_unit: unit, levels } = data
  if (!windows?.times.length) return null

  const groups = [
    { label: 'Marginal energy cost', rows: levels.map(level => ({ label: `+${level.kwh} kWh`, values: level.forecast ?? [] })) },
    { label: 'Grid rates', rows: [{ label: 'Import', values: windows.grid_import }, { label: 'Export', values: windows.grid_export }] }
  ]

  return (
    <div className="marginal-heatmap">
      <h3 id="marginal-heatmap-heading">When extra energy is cheapest</h3>
      <p>{unit}/kWh in the hour from each time. Green is the lowest rate and red the highest.</p>
      <div className="marginal-heatmap-scroll" tabIndex={0} role="region" aria-labelledby="marginal-heatmap-heading">
        <table>
          <thead>
            <tr>
              <td />
              {windows.times.map(time => <th scope="col" key={time}>{time}</th>)}
            </tr>
          </thead>
          {groups.map(group => (
            <tbody key={group.label}>
              <tr>
                <th className="marginal-heatmap-group" scope="rowgroup" colSpan={windows.times.length + 1}><span>{group.label}</span></th>
              </tr>
              {group.rows.map(row => (
                <tr key={row.label}>
                  <th scope="row">{row.label}</th>
                  {windows.times.map((time, index) => {
                    const value = row.values[index]
                    return value == null
                      ? <td key={time}>—</td>
                      : <td key={time} className="is-rated" style={{ background: heatColour(value, windows.range_min, windows.range_max) }}>{formatTwoDecimals(value)}</td>
                  })}
                </tr>
              ))}
            </tbody>
          ))}
        </table>
      </div>
    </div>
  )
}
