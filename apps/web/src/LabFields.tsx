import { useId } from 'react'
import type { LabField, LabInfo, LabNetField, LabNumberField, LabSelectField, LabSettings } from './lab'
import { generalError, netError, numberError, selectError, visibleFields } from './labFields'
import './LabFields.css'

type Props = { info: LabInfo; settings: LabSettings; nets: string[]; onChange: (settings: LabSettings) => void }

export function LabFields({ info, settings, nets, onChange }: Props) {
  const id = useId()
  const update = (key: string, value: string) => onChange({ ...settings, [key]: value })
  const select = (field: LabSelectField) => {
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
  const number = (field: LabNumberField) => {
    const error = numberError(field, settings[field.key])
    return <label key={field.key} data-lab-field={field.key}>
      <span>{field.label} <span className="lab-field-unit">({field.unit})</span></span>
      <input type="number" min={field.min} max={field.max} step={field.step} value={settings[field.key] ?? ''} onChange={event => update(field.key, event.target.value)} aria-invalid={!!error} aria-describedby={error ? `${id}-${field.key}-error` : undefined} />
      {error && <span className="lab-field-error" id={`${id}-${field.key}-error`}>{error}</span>}
    </label>
  }
  const net = (field: LabNetField) => {
    const error = netError(settings[field.key], nets, field.key)
    return <label key={field.key} data-lab-field={field.key}>
      <span>{field.label}</span>
      <input list={`${id}-nets`} value={settings[field.key] ?? ''} onChange={event => update(field.key, event.target.value)} aria-invalid={!!error} aria-describedby={error ? `${id}-${field.key}-error` : undefined} />
      {error && <span className="lab-field-error" id={`${id}-${field.key}-error`}>{error}</span>}
    </label>
  }
  const row = (field: LabField) => {
    if (field.kind === 'select') return select(field)
    if (field.kind === 'number') return number(field)
    if (field.kind === 'net') return net(field)
    return null
  }
  const benches = info.benches ?? []
  const bench = benches.find(item => item.id === settings.bench)
  const benchFields = () => {
    const errors = generalError(info, settings)
    const benchDescription = [errors.bench && `${id}-bench-error`, bench?.purpose === 'diagnostic' && 'lab-bench-purpose'].filter(Boolean).join(' ') || undefined
    const options = (items: typeof benches) => items.map(item => <option key={item.id} value={item.id}>{item.id}</option>)
    const cornerOptions = bench?.corners ?? []
    const changeBench = (value: string) => {
      const next = benches.find(item => item.id === value)
      const corner = next?.corners.includes(String(settings.corner)) ? settings.corner : next?.corners[0] ?? ''
      onChange({ ...settings, bench: value, corner })
    }
    return <>
      <label data-lab-field="bench">
        <span>Testbench</span>
        <select value={settings.bench ?? ''} onChange={event => changeBench(event.target.value)} aria-invalid={!!errors.bench} aria-describedby={benchDescription}>
          {errors.bench && <option value="">Choose a testbench</option>}
          {benches.some(item => item.purpose === 'diagnostic') ? <>
            <optgroup label="Release">{options(benches.filter(item => (item.purpose ?? 'release') === 'release'))}</optgroup>
            <optgroup label="Diagnostic">{options(benches.filter(item => item.purpose === 'diagnostic'))}</optgroup>
          </> : options(benches)}
        </select>
        {errors.bench && <span className="lab-field-error" id={`${id}-bench-error`}>{errors.bench}</span>}
      </label>
      {bench?.purpose === 'diagnostic' && <p id="lab-bench-purpose" data-bench-purpose="diagnostic" className="lab-bench-purpose muted"><span className="badge" data-status="neutral" data-variant="tag">Diagnostic</span> Companion diagnostic suite. Does not gate manufacturing sign-off.</p>}
      <label data-lab-field="corner">
        <span>Corner</span>
        <select value={settings.corner ?? ''} onChange={event => update('corner', event.target.value)} aria-invalid={!!errors.corner} aria-describedby={errors.corner ? `${id}-corner-error` : undefined}>
          {errors.corner && <option value="">Choose a corner</option>}
          {cornerOptions.map(value => <option key={value} value={value}>{value}</option>)}
        </select>
        {errors.corner && <span className="lab-field-error" id={`${id}-corner-error`}>{errors.corner}</span>}
      </label>
      {bench && <p className="lab-field-unit">{bench.corners.length} {bench.corners.length === 1 ? 'corner' : 'corners'} in this bench</p>}
    </>
  }
  if (info.profile === 'unsupported') return null
  const rows = visibleFields(info.fields, settings, nets)
  return <div className="lab-fields" data-lab-fields={info.profile}>
    {rows.map(row)}
    {rows.some(field => field.kind === 'net') && <datalist id={`${id}-nets`}>{nets.map(value => <option key={value} value={value} />)}</datalist>}
    {info.profile === 'general' && (info.benches?.length ?? 0) > 0 && benchFields()}
  </div>
}
