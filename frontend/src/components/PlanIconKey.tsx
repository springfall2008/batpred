import { FontAwesomeIcon, FontAwesomeLayers } from '@fortawesome/react-fontawesome'
import {
  faArrowRight, faArrowDown, faArrowUp, faArrowTrendUp,
  faBatteryThreeQuarters, faBan, faBolt, faCar, faCircleInfo, faClock, faCoins,
  faCloudBolt, faCrosshairs, faGaugeSimpleHigh, faHouse, faPause, faPlay, faSolarPanel,
  faSnowflake, faWater, faFlag, faChevronDown, faCheck, faRotateLeft
} from '@fortawesome/free-solid-svg-icons'
import NordPoolIcon from './NordPoolIcon'
import SnailIcon from './SnailIcon'

const icon = (value: typeof faBolt, colour?: string) => <FontAwesomeIcon icon={value} style={colour ? { color: `var(--color-${colour})` } : undefined} aria-hidden="true" />
const groups = [
  {
    title: 'Columns',
    entries: [
      [icon(faClock), 'Time / uncertain car energy', 'Slot start time; beside car energy, a scheduled amount that is not guaranteed.'],
      [icon(faPlay), 'Action', 'What the battery will do during the slot.'],
      [icon(faArrowDown), 'Import', 'The price of electricity bought from the grid.'],
      [icon(faArrowUp), 'Export rate', 'The price received for electricity sent to the grid.'],
      [icon(faSolarPanel), 'Solar', 'Forecast solar generation.'],
      [icon(faCrosshairs), 'Target', 'The battery charge or export target.'],
      [icon(faBatteryThreeQuarters), 'State of charge', 'The predicted battery charge level.'],
      [icon(faGaugeSimpleHigh), 'Carbon', 'Grid carbon intensity or cumulative emissions.']
    ]
  },
  {
    title: 'Colours',
    entries: [
      [icon(faPlay), 'Action', 'Strong for charging or exporting, pale for a hold or freeze. Demand has no colour.'],
      [icon(faArrowDown), 'Import price', 'Green is cheap, yellow is average and red is expensive. Blue is free or negative.'],
      [icon(faArrowUp), 'Export price', 'Red pays the most, then yellow, then blue. Grey pays the least.'],
      [icon(faSolarPanel), 'Solar', 'Pink is 0.2 kWh or more in the slot, yellow is 0.1 kWh or more.'],
      [icon(faHouse), 'Load', 'Red is 0.5 kWh or more in the slot, yellow is 0.25 kWh or more and green is less.'],
      [icon(faBatteryThreeQuarters), 'State of charge', 'The low, medium and high battery colours from Theme & UI.'],
      [icon(faCoins), 'Cost', 'Green is money back, yellow is a small cost and red is a larger one.'],
      [icon(faGaugeSimpleHigh), 'Carbon intensity', 'From green for the cleanest electricity, through yellow and orange, to red for the most polluting.']
    ]
  },
  {
    title: 'Controls',
    entries: [
      [icon(faChevronDown), 'Override menu', 'Open the available actions for a future slot.'],
      [icon(faCheck), 'Selected', 'The currently selected override.'],
      [icon(faRotateLeft), 'Automatic', 'Clear the override and let Predbat choose.']
    ]
  },
  {
    title: 'Actions',
    entries: [
      [icon(faBolt, 'charge'), 'Charge / hold charge', 'Charge the battery or hold its charge target. Also marks tariff events.'],
      [<FontAwesomeLayers key="export" style={{ color: 'var(--color-export)' }}>{icon(faBolt)}<FontAwesomeIcon icon={faArrowTrendUp} transform="shrink-4 right-6 up-6" aria-hidden="true" /></FontAwesomeLayers>, 'Export', 'Discharge the battery to the grid.'],
      [icon(faSnowflake, 'charge'), 'Freeze charge', 'Freeze battery charging.'],
      [icon(faSnowflake, 'export'), 'Freeze export', 'Freeze battery exporting.'],
      [icon(faPause, 'export'), 'Hold export', 'Hold the export target.'],
      [icon(faCar), 'Car', 'Hold the battery for car charging, or show car charging energy.'],
      [icon(faWater), 'iBoost', 'Hold the battery for hot-water diversion.'],
      [icon(faBan), 'No charge', 'Battery charging is disabled.'],
      [icon(faHouse), 'Demand / load', 'Normal household demand, or forecast household consumption.'],
      [icon(faArrowRight), 'Unknown action', 'The action has no recognised icon.']
    ]
  },
  {
    title: 'Indicators',
    entries: [
      [icon(faCloudBolt), 'Weather alert', 'This slot is inside an active weather alert. Predbat will try to keep the battery at or above the configured level.'],
      [<span key="warning" className="plan-warning-flag">{icon(faFlag)}</span>, 'Warning / error', 'A problem was recorded during this slot. Hover or focus the action for details.'],
      [<span key="curtail" className="plan-saving-session-badge is-curtail">{icon(faSolarPanel)}</span>, 'Curtailment', 'At a negative price: solar off or limited, or export curtailed. The PV value is tinted lilac.'],
      [<NordPoolIcon key="nord-pool" />, 'Predicted rate (italic)', 'Nord Pool data is being used until the tariff publishes its rate.'],
      [<span key="estimated" className="plan-key-rate-estimated">?</span>, 'Estimated rate (italic)', 'Not published yet: estimated from earlier rates, normally the same time the day before, plus the future rate offset if one is set.'],
      [<span key="rate-override" className="plan-key-rate-adjusted">=</span>, 'Rate override', 'Replaced by a rate override from the configuration.'],
      [<span key="rate-increment" className="plan-key-rate-adjusted">±</span>, 'Rate increment', 'The tariff rate plus an increment from a rate override in the configuration.'],
      [<span key="rate-dispatch" className="plan-key-rate-adjusted">D</span>, 'Dispatch rate', 'Cheaper because of a smart-charge dispatch, such as Intelligent Octopus. A planned one can still move or be withdrawn.'],
      [<SnailIcon key="slow" />, 'Slow', 'Exporting at less than full power.'],
      [<span key="manual" className="plan-key-manual-dot" />, 'Manual override', 'A manually set action, rate or target.'],
      [icon(faCircleInfo), 'Help', 'Hover or focus for an explanation of the column.']
    ]
  }
]

/** Explain the symbols used by the detailed plan and its controls. */
export default function PlanIconKey() {
  return (
    <section className="plan-icon-key" aria-labelledby="plan-icon-key-title">
      <h2 id="plan-icon-key-title">Icon key</h2>
      <div className="plan-icon-key-groups">
        {groups.map((group) => (
          <div key={group.title}>
            <h3>{group.title}</h3>
            <dl>
              {group.entries.map(([symbol, label, description]) => (
                <div className="plan-icon-key-entry" key={String(label)}>
                  <dt><span className="plan-icon-key-symbol" aria-hidden="true">{symbol}</span>{label}</dt>
                  <dd>{description}</dd>
                </div>
              ))}
            </dl>
          </div>
        ))}
      </div>
    </section>
  )
}
