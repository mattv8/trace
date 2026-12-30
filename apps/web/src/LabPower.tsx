import { useLayoutEffect, useRef, type ReactNode } from 'react'
import type { PowerView } from './labPower'
import { minutesText } from './openRunTexts'
import { useRefusalInView } from './useRefusalInView'
import './LabPower.css'

type Props = { mcuRef: string; power: PowerView; namesDevice?: boolean; deviceSummary?: ReactNode
  /** Why the last press failed. */
  problem: string
  /** That was a press on the button here, not on Restart. */
  isOwnPress: boolean
  onPower(action: 'on' | 'off'): void; onAllow(seconds: number): void }

export function LabPower({ mcuRef, power, problem, isOwnPress, onPower, onAllow, namesDevice = true, deviceSummary }: Props) {
  const powerButton = useRef<HTMLButtonElement>(null)
  const allowHadFocus = useRef(false)
  const reason = useRefusalInView(isOwnPress ? problem : '', mcuRef)
  const on = power.action === 'off' || power.label === 'Power off'
  const { allowS } = power
  // The button leaves when there is enough time again, and takes its focus with it.
  useLayoutEffect(() => {
    if (allowS === null && allowHadFocus.current && document.activeElement === document.body) powerButton.current?.focus({ preventScroll: true })
    if (allowS === null) allowHadFocus.current = false
  }, [allowS])
  return <div className="toolbar lab-power" data-power-for={mcuRef} data-on={String(on)}>
    {deviceSummary}
    {power.label && <button ref={powerButton} type="button" className="btn" data-variant={power.label === 'Power on' && !power.disabled ? 'primary' : 'secondary'} data-power-button aria-disabled={power.disabled} onClick={() => { if (!power.disabled && power.action) onPower(power.action) }}>{power.label}</button>}
    {power.clock && <i className="status-dot" data-tone="live" aria-hidden="true" />}
    <span data-power-status aria-live="polite">{power.status}</span>{power.clock && <span className="num" aria-hidden="true">{power.clock}</span>}
    {allowS !== null && <button type="button" className="btn" data-variant="secondary" data-power-allow
      onFocus={() => { allowHadFocus.current = true }} onBlur={({ relatedTarget }) => { if (relatedTarget) allowHadFocus.current = false }} onClick={() => onAllow(allowS)}>Allow {minutesText(allowS)}</button>}
    {namesDevice && <span className="mono lab-power-ref">{mcuRef}</span>}
    {problem && <p ref={reason} role="alert" className="lab-field-error lab-power-problem">{problem}</p>}
  </div>
}
