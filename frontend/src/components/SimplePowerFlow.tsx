import { FontAwesomeIcon } from '@fortawesome/react-fontawesome'
import { faSolarPanel, faHouse, faBatteryEmpty, faBatteryQuarter, faBatteryHalf, faBatteryThreeQuarters, faBatteryFull, faCar, faFan, faBolt } from '@fortawesome/free-solid-svg-icons'
import type { IconDefinition } from '@fortawesome/fontawesome-svg-core'
import type { ReactNode } from 'react'
import GridIcon from './GridIcon'
import Popup from './Popup'
import type { PowerFlowData } from '../types/powerFlow'
import { useStoredState } from '../hooks/useStoredState'
import { getFlowDuration, resolvePowerFlow } from '../utils/powerFlow'
import './SimplePowerFlow.css'
import './StatusCard.css'

/** Format a measured power value in watts or kilowatts. */
function formatPower(power: number) {
  const value = Math.abs(power)
  return value >= 1000 ? `${(value / 1000).toFixed(1)} kW` : `${value.toFixed(0)} W`
}

/** Choose the existing battery icon for the current charge level. */
function getBatteryIcon(soc: number) {
  return soc >= 88 ? faBatteryFull : soc >= 63 ? faBatteryThreeQuarters : soc >= 38 ? faBatteryHalf : soc >= 13 ? faBatteryQuarter : faBatteryEmpty
}

/** Render one coloured route with a power-dependent moving dot. */
function FlowLine({ path, power, tone, reverse = false, threshold = 10 }: { path: string; power: number; tone: string; reverse?: boolean; threshold?: number }) {
  const active = power >= threshold
  return <g className={tone}>
    <path d={path} className={`simple-flow-base ${active ? 'is-active' : 'is-idle'}`} />
    {active && <circle r="4" className="simple-flow-dot">
      <animateMotion dur={getFlowDuration(power)} repeatCount="indefinite" path={path} keyPoints={reverse ? '1;0' : '0;1'} keyTimes="0;1" calcMode="linear" />
    </circle>}
  </g>
}

/** Keep the icon, power and state within a labelled circular node. */
function FlowNode({ x, y, label, value, tone, icon, soc, socTone, direction, caption, badge }: {
  x: number; y: number; label: string; value: string; tone: string; icon: IconDefinition | ReactNode; soc?: number; socTone?: string; direction?: 'Importing' | 'Exporting'; caption?: string; badge?: IconDefinition
}) {
  return <g transform={`translate(${x} ${y})`} className={`simple-node ${tone}`} role="group" aria-label={`${label}: ${direction ?? caption ?? ''} ${value}${soc === undefined ? '' : `, ${soc}% full`}`}>
    <circle r="43" className="simple-node-circle" />
    {soc !== undefined && <text y="-24" className="simple-node-soc">{soc.toFixed(0)}%</text>}
    {/* Safari misplaces positioned or transformed HTML inside foreignObject, so the badge gets its own and shifts happen on the <g> */}
    <g className={soc === undefined ? undefined : 'simple-node-soc-icon'}>
      <foreignObject x="-16" y={soc === undefined ? -23 : -18.5} width="32" height="26" aria-hidden="true">
        <div className={`simple-node-icon ${socTone ?? ''}`}>{icon && typeof icon === 'object' && 'iconName' in icon ? <FontAwesomeIcon icon={icon as IconDefinition} /> : icon as ReactNode}</div>
      </foreignObject>
      {badge && <foreignObject x="2.5" y="-5" width="14" height="14" aria-hidden="true">
        <div className="simple-node-badge"><FontAwesomeIcon icon={badge} /></div>
      </foreignObject>}
    </g>
    <text y="23" className={`simple-node-power ${value === 'Idle' ? 'is-muted' : ''}`}>
      {direction && <tspan aria-hidden="true">{direction === 'Importing' ? '↓ ' : '↑ '}</tspan>}{value}
    </text>
    {label !== 'Home' && <text y={label === 'Grid' ? -60 : label === 'Solar' || label === 'Heat pump' ? -53 : 63} className="simple-node-label">{label}</text>}
    {caption && <text y={80} className="simple-node-caption" aria-hidden="true">{caption}</text>}
  </g>
}

/** Screenshot-inspired live flow diagram, with optional household device subtraction. */
function SimplePowerFlow({ data, socBoundaries }: { data: PowerFlowData; socBoundaries: { low: number; medium: number } }) {
  const [subtract, setSubtract] = useStoredState('predbat-power-flow-subtract-devices', 'off', ['off', 'on'])
  const flow = resolvePowerFlow(data, subtract === 'on')
  const gridTone = data.grid_importing ? 'flow-grid' : 'flow-export'
  const batteryTone = data.battery_charging ? 'flow-charge' : 'flow-battery'
  const batteryState = data.battery_charging ? 'Charging' : data.battery_discharging ? 'Discharging' : 'Idle'
  const socTone = data.soc_percent <= socBoundaries.low ? 'soc-low' : data.soc_percent <= socBoundaries.medium ? 'soc-medium' : 'soc-high'
  const carX = data.car.inside_clamp ? 490 : 110
  return <div className="simple-power-flow">
    <svg viewBox="20 -10 560 430" className="simple-power-flow-diagram" role="group" aria-label="Live energy flow">
      <FlowLine path="M 312 92 C 325 176 350 174 447 174" power={flow.solarHome} tone="flow-solar" />
      <FlowLine path="M 300 97 L 300 283" power={flow.solarBattery} tone="flow-charge" />
      <FlowLine path="M 288 92 C 275 174 250 174 153 174" power={flow.solarGrid} tone="flow-export" />
      <FlowLine path="M 153 190 L 447 190" power={flow.gridHome} tone="flow-grid" />
      <FlowLine path="M 288 287 C 275 206 250 206 153 206" power={flow.gridBattery + flow.batteryGrid} tone={flow.gridBattery > 0 ? 'flow-grid' : 'flow-export'} reverse={flow.gridBattery > 0} />
      <FlowLine path="M 312 287 C 325 206 350 206 447 206" power={flow.batteryHome} tone="flow-battery" />
      {data.ashp && <FlowLine path="M 490 147 L 490 97" power={flow.heatPump} tone="flow-heat-pump" threshold={100} />}
      {data.car.configured && <FlowLine path={`M ${carX} 233 L ${carX} 283`} power={data.car.inside_clamp ? flow.car : flow.gridCar} tone="flow-car" threshold={100} />}
      <FlowNode x={110} y={190} label="Grid" value={formatPower(data.grid_power)} tone={gridTone} icon={<GridIcon />} direction={Math.abs(data.grid_power) >= 10 ? data.grid_importing ? 'Importing' : 'Exporting' : undefined} />
      <FlowNode x={300} y={54} label="Solar" value={formatPower(data.pv_power)} tone="flow-solar" icon={faSolarPanel} />
      <FlowNode x={300} y={326} label="Battery" value={formatPower(data.battery_power)} tone={batteryTone} icon={getBatteryIcon(data.soc_percent)} badge={data.battery_charging ? faBolt : undefined} soc={data.soc_percent} socTone={socTone} caption={batteryState} />
      <FlowNode x={490} y={190} label="Home" value={formatPower(flow.home)} tone="flow-home" icon={faHouse} />
      {data.ashp && <FlowNode x={490} y={54} label="Heat pump" value={data.ashp.power === null ? '—' : flow.heatPump < 100 ? 'Idle' : formatPower(flow.heatPump)} tone="flow-heat-pump" icon={faFan} />}
      {data.car.configured && <FlowNode x={carX} y={326} label="Car" value={flow.car < 100 ? 'Idle' : formatPower(flow.car)} tone="flow-car" icon={faCar} />}
    </svg>
    {/* load_power is optional and reads 0 without a sensor, which would count the whole house as losses */}
    {data.load_power > 0 && flow.losses >= 10 && <p className="simple-flow-losses">
      <span tabIndex={0} role="note">
        Losses: about {formatPower(flow.losses)}
        <Popup>Power in less power out: mostly inverter and battery conversion losses. The readings aren't all taken at the same moment, so it can jump about.</Popup>
      </span>
    </p>}
    {data.ashp && <label className="simple-flow-subtract">
      Subtract heat pump
      <input type="checkbox" role="switch" className="switch" checked={subtract === 'on'} onChange={(event) => setSubtract(event.target.checked ? 'on' : 'off')} />
    </label>}
  </div>
}

export default SimplePowerFlow
