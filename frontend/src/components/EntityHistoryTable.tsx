import { Fragment, useState } from 'react'
import { FontAwesomeIcon } from '@fortawesome/react-fontawesome'
import { faChevronDown, faChevronRight, faDownload } from '@fortawesome/free-solid-svg-icons'

import { columnName, type EntityHistoryData, type HistoryCell } from '../utils/entityHistory'
import { formatPlanTime } from '../utils/planTime'

/** How many rows to show at first, and how many more each time: 90 days can have over 4,000. */
const PAGE_ROWS = 100

const cellNotes = { changed: 'Changed', reverted: 'Changed and changed back' }

function Cells({ cells }: { cells: HistoryCell[] }) {
  return cells.map(([value, kind], index) => <td key={index}>{kind ? <mark className={`is-${kind}`} title={cellNotes[kind]}>{value}</mark> : value}</td>)
}

/** The value at each half hour, newest first. A row opens to show its 5-minute slots. */
export default function EntityHistoryTable({ data, onDownload }: { data: EntityHistoryData, onDownload: () => void }) {
  const [open, setOpen] = useState<ReadonlySet<string>>(new Set())
  const [shown, setShown] = useState(PAGE_ROWS)
  const time = (value: string) => formatPlanTime(value, data.timezone, { weekday: 'short', day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' })

  function toggle(row: string) {
    setOpen((current) => {
      const next = new Set(current)
      if (!next.delete(row)) next.add(row)
      return next
    })
  }

  return (
    <section className="entity-history-card" aria-labelledby="entity-history-table-heading">
      <header><h2 id="entity-history-table-heading">Values</h2><button type="button" className="button" onClick={onDownload}><FontAwesomeIcon icon={faDownload} /> Download CSV</button></header>
      <p>Each row shows the value at its time. <mark className="is-changed">Changed</mark> during the half hour up to it, or <mark className="is-reverted">changed and changed back</mark>. Open a row to see its 5-minute slots.</p>
      <div className="entity-history-table-wrap">
        <table>
          <thead><tr><th scope="col">Time</th>{data.columns.map((column) => <th scope="col" key={`${column.entity_id} ${column.attribute}`}>{columnName(column, data.entities)}</th>)}</tr></thead>
          <tbody>
            {data.rows.slice(0, shown).map((row) => (
              <Fragment key={row.time}>
                {row.hidden > 0 && <tr className="entity-history-gap"><td colSpan={data.columns.length + 1}>{row.hidden} unchanged {row.hidden === 1 ? 'row' : 'rows'} hidden</td></tr>}
                <tr>
                  <th scope="row">
                    {row.details.length > 0
                      ? <button type="button" aria-expanded={open.has(row.time)} onClick={() => toggle(row.time)}><FontAwesomeIcon icon={open.has(row.time) ? faChevronDown : faChevronRight} /> {time(row.time)}</button>
                      : time(row.time)}
                  </th>
                  <Cells cells={row.cells} />
                </tr>
                {open.has(row.time) && row.details.map((detail) => <tr className="entity-history-detail" key={detail.time}><th scope="row">{time(detail.time)}</th><Cells cells={detail.cells} /></tr>)}
              </Fragment>
            ))}
          </tbody>
        </table>
      </div>
      {data.rows.length > shown && <button type="button" className="button entity-history-more" onClick={() => setShown(shown + PAGE_ROWS)}>Show more ({data.rows.length - shown} left)</button>}
    </section>
  )
}
