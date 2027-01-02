import HouseEditor from './HouseEditor'
import { useOverviewOptions } from '../hooks/useOverviewOptions'

function OptionSwitch({ label, description, checked, disabled = false, onChange }: { label: string; description: string; checked: boolean; disabled?: boolean; onChange: (checked: boolean) => void }) {
  return (
    <label className="theme-switch">
      <input type="checkbox" role="switch" className="switch" checked={checked} disabled={disabled} onChange={(event) => onChange(event.target.checked)} />
      <span><strong>{label}</strong><small>{description}</small></span>
    </label>
  )
}

/** Overview options on the Theme & UI page: the switches are per browser, the house images (HouseEditor) are saved server-side. */
export default function OverviewOptions({ hasCar, hasHeatPump }: { hasCar?: boolean; hasHeatPump?: boolean }) {
  const { weatherEffects, detailedWeather, dailyForecast, carWhenPluggedIn, decorations } = useOverviewOptions()
  return (
    <section id="overview-options" className="theme-section overview-options">
      <h2>Overview</h2>
      <p>Choose what the Overview page shows. These switches apply straight away, on this device only. Custom house images below are saved with Predbat and shared by every browser.</p>
      <OptionSwitch label="Weather effects" description="Rain, snow, fog and storm effects over the house." checked={weatherEffects.enabled} onChange={weatherEffects.set} />
      <OptionSwitch label="Detailed weather forecast" description="Turns the Solar card into Solar & Weather, with an hourly forecast, and adds the weather to the Solar Forecast page." checked={detailedWeather.enabled} onChange={detailedWeather.set} />
      <div className="theme-switch-nested">
        <OptionSwitch label="Daily forecast" description="Show the next four days under the hourly forecast." checked={dailyForecast.enabled} disabled={!detailedWeather.enabled} onChange={dailyForecast.set} />
      </div>
      {hasCar !== false && <OptionSwitch label="Only display car when plugged in" description="Show the house without the car while your charger reports it unplugged." checked={carWhenPluggedIn.enabled} onChange={carWhenPluggedIn.set} />}
      <OptionSwitch label="Decorations" description="Decorate the house for the season: pumpkins, bats and a witch from 27 to 31 October, a bonfire on 5 November, and fairy lights, a tree and a wreath throughout December. Fireworks go off on the nights of 31 October, 5 November and 31 December. Other decorations appear when appropriate. Custom house images are left as they are." checked={decorations.enabled} onChange={decorations.set} />
      {/* With 'Only display car when plugged in' on, Overview can show both the car and no-car images, so offer both */}
      <HouseEditor hasCar={hasCar && carWhenPluggedIn.enabled ? undefined : hasCar} hasHeatPump={hasHeatPump} />
    </section>
  )
}
