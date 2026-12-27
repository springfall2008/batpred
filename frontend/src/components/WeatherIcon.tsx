import { FontAwesomeIcon } from '@fortawesome/react-fontawesome'

import { formatWeatherStatus } from '../utils/overview'
import { conditionIcon } from './weatherIcons'

/** A weather condition's icon, named on hover and to screen readers, or a dash without one. */
export default function WeatherIcon({ condition }: { condition: string | null }) {
  if (!condition) return '–'
  const name = formatWeatherStatus(condition)
  return <span title={name}><FontAwesomeIcon icon={conditionIcon(condition)} aria-hidden="true" /><span className="visually-hidden">{name}</span></span>
}
