import { useId } from 'react'
import type { LabInfo, LabSettings } from './lab'
import { fault, garageNumbers, ledNumbers, mode, netError, netFields, numberError, passiveNumbers, scenario, selectError } from './labFields'
import './LabFields.css'

type Props = { info: LabInfo; settings: LabSettings; nets: string[]; onChange: (settings: LabSettings) => void }

export function LabFields({ info, settings, nets, onChange }: Props) {
  const id = useId()
  const update = (key: string, value: string) => onChange({ ...settings, [key]: value })
  const select = (field: typeof scenario) => {
    const error = selectError(field, settings[field.key])
    return <label key={field.key} data-lab-field={field.key}>
      <span>{field.label}</span>
      <select value={settings[field.key] ?? ''} onChange={event => update(field.key, event.target.value)} aria-invalid={!!error} aria-describedby={error ? `${id}-${field.key}-error` : undefined}>
        {error && <option value="">Choose an option</option>}
        {field.options.map(([value, label]) => <option key={value} value={value}>{label}</option>)}
      </select>
      {error && <span className="lab-field-error" id={`${id}-${field.key}-error`}>{error}</span>}
    </label>
  }
  const number = (field: typeof garageNumbers[number]) => {
    const error = numberError(field, settings[field.key])
    return <label key={field.key} data-lab-field={field.key}>
      <span>{field.label} <span className="lab-field-unit">({field.unit})</span></span>
      <input type="number" min={field.min} max={field.max} step={field.step} value={settings[field.key] ?? ''} onChange={event => update(field.key, event.target.value)} aria-invalid={!!error} aria-describedby={error ? `${id}-${field.key}-error` : undefined} />
      {error && <span className="lab-field-error" id={`${id}-${field.key}-error`}>{error}</span>}
    </label>
  }
  const net = (field: typeof netFields[number]) => {
    const error = netError(settings[field.key], nets, field.key)
    return <label key={field.key} data-lab-field={field.key}>
      <span>{field.label}</span>
      <input list={`${id}-nets`} value={settings[field.key] ?? ''} onChange={event => update(field.key, event.target.value)} aria-invalid={!!error} aria-describedby={error ? `${id}-${field.key}-error` : undefined} />
      {error && <span className="lab-field-error" id={`${id}-${field.key}-error`}>{error}</span>}
    </label>
  }
  if (info.profile === 'unsupported') return null
  return <div className="lab-fields" data-lab-fields={info.profile}>
    {info.profile === 'garage' && <>
      {select(scenario)}
      {garageNumbers.filter(field => {
        if (numberError(field, settings[field.key])) return true
        if (field.key === 'voltage') return settings.scenario !== 'usb'
        if (field.key === 'usb_voltage') return settings.scenario === 'usb' || settings.scenario === 'both'
        return true
      }).map(number)}
      {select(fault)}
    </>}
    {info.profile === 'passive' && <>
      {select(mode)}
      {netFields.map(net)}
      <datalist id={`${id}-nets`}>{nets.map(value => <option key={value} value={value} />)}</datalist>
      {passiveNumbers.filter(field => field.key !== 'duration_s' || settings.mode === 'tran' || numberError(field, settings[field.key])).map(number)}
    </>}
    {info.profile === 'led' && ledNumbers.map(number)}
  </div>
}
