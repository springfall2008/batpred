import { FontAwesomeIcon } from '@fortawesome/react-fontawesome'

import { formatWeatherStatus } from '../utils/overview'
import { conditionIcon } from './weatherIcons'

/** A weather condition's icon, named on hover and to screen readers. */
export default function WeatherIcon({ condition }: { condition: string | null }) {
  const name = formatWeatherStatus(condition)
  return <span title={name}><FontAwesomeIcon icon={conditionIcon(condition)} aria-hidden="true" /><span className="visually-hidden">{name}</span></span>
}
