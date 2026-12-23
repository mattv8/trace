import { useId } from 'react'
import type { PowerView } from './labPower'
import './LabPower.css'

type Props = { mcuRef: string; power: PowerView; onPower(action: 'on' | 'off'): void; onRecord(): void }

export function LabPower({ mcuRef, power, onPower, onRecord }: Props) {
  const description = useId()
  const on = power.action === 'off' || power.label === 'Power off'
  return <div className="toolbar lab-power" data-power-for={mcuRef} data-on={String(on)}>
    {power.label && <>
      <button type="button" className="btn" data-variant={power.label === 'Power on' && !power.disabled ? 'primary' : 'secondary'} data-power-button aria-disabled={power.disabled} onClick={() => { if (!power.disabled && power.action) onPower(power.action) }}>{power.label}</button>
      <button type="button" className="btn" data-variant="secondary" data-record-button aria-disabled={!power.canRecord} aria-describedby={power.canRecord ? description : undefined} onClick={() => { if (power.canRecord) onRecord() }}>Record 10 s</button>
    </>}
    {on && <i className="status-dot" data-tone="live" aria-hidden="true" />}
    <span data-power-status aria-live="polite">{power.status}</span>{power.clock && <span className="num" aria-hidden="true">{power.clock}</span>}
    <span className="mono lab-power-ref">{mcuRef}</span>
    {power.canRecord && <span id={description} className="muted lab-power-description">Record 10 s runs the first 10 s of device time quickly, to replay. Not evidence.</span>}
  </div>
}
