import { FontAwesomeIcon, FontAwesomeLayers } from '@fortawesome/react-fontawesome'
import { faArrowRight, faArrowTrendUp, faBan, faBolt, faCar, faHouse, faPause, faSnowflake, faWater } from '@fortawesome/free-solid-svg-icons'

/** Return the icon for a plan action. */
export function getActionIcon(action?: string) {
  switch (action) {
    case 'charge':
    case 'hold-charge':
      return <FontAwesomeIcon icon={faBolt} />
    case 'freeze-charge':
    case 'freeze-export':
      return <FontAwesomeIcon icon={faSnowflake} />
    case 'export':
      return (
        <FontAwesomeLayers>
          <FontAwesomeIcon icon={faBolt} />
          <FontAwesomeIcon icon={faArrowTrendUp} transform="shrink-4 right-6 up-6" />
        </FontAwesomeLayers>
      )
    case 'hold-export':
      return <FontAwesomeIcon icon={faPause} />
    case 'hold-car':
    case 'hold-car-export':
      return <FontAwesomeIcon icon={faCar} />
    case 'hold-iboost':
      return <FontAwesomeIcon icon={faWater} />
    case 'no-charge':
      return <FontAwesomeIcon icon={faBan} />
    case 'demand':
      return <FontAwesomeIcon icon={faHouse} />
    default:
      return <FontAwesomeIcon icon={faArrowRight} />
  }
}
