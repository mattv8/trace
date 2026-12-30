import { useEffect, useLayoutEffect, useRef, type MouseEvent } from 'react'
import { isRepeatedPress, shownProgress, statusLine, type StatusAction } from './fieldTexts'
import type { FieldView } from './useFieldView'
import './FieldStatus.css'

export interface FieldStatusProps {
  field: FieldView
  canRun: boolean
  /** The first moment after a run of this page. */
  isStarting?: boolean
  /** The id of what gets the focus when the focused button goes. Without one it is the line itself. */
  heir?: string
}

export function FieldStatus({ field, canRun, isStarting, heir }: FieldStatusProps) {
  const line = useRef<HTMLParagraphElement>(null)
  const { pieces, action, isBusy, isWarning, isRetained } = statusLine(field, { canRun, isStarting })
  const progress = shownProgress(field)
  const button = useButtonFocus(!!action, () => heir ? document.getElementById(heir) : line.current)
  return <p ref={line} className="field-status" tabIndex={-1} data-field-retained={isRetained ? 'summary' : undefined}>
    <span key="text" className={isWarning ? 'badge' : undefined} data-status={isWarning ? 'warning' : undefined}>{pieces.map(({ text, isExtra }, position) => <span key={position} className={isExtra && 'field-status-extra'}>{text}</span>)}</span>
    {isBusy && progress === null && <span key="spinner" className="spinner" aria-hidden="true" />}
    {(progress !== null || action) && <span key="end" className="field-status-end">
      {progress !== null && <progress key="bar" className="progress" aria-label="Progress of the field calculation" max={1} value={progress} />}
      {progress !== null && <span key="percent" className="field-status-percent">{Math.floor(progress * 100)}{'\u00a0'}%</span>}
      {action && <ActionButton key="action" action={action} field={field} {...button} />}
    </span>}
  </p>
}

/** One button for all actions, so that the focus stays on it when Stop becomes another one. */
function ActionButton({ action, field, ...focus }: { action: StatusAction; field: FieldView; onFocus: () => void; onBlur: () => void }) {
  const lastPress = useRef(-Infinity)
  const isPressed = action.does === 'stop' && action.isPressed
  function press({ detail: clicks, timeStamp }: MouseEvent) {
    const isRepeated = isRepeatedPress({ clicks, sinceLastMs: timeStamp - lastPress.current })
    lastPress.current = timeStamp
    if (!isRepeated && !isPressed) act(action, field)
  }
  return <button type="button" className="btn" data-variant="link" data-field-action={action.does} aria-disabled={isPressed || undefined} onClick={press} {...focus}>{action.label}</button>
}

function act(action: StatusAction, field: FieldView) {
  switch (action.does) {
    case 'load': return field.retryData()
    case 'calculate': return field.calculate()
    case 'stop': return field.stop()
    case 'raise': return field.recalculateWith(action.limitS)
  }
}

/** Hands the focus on when the button goes while it has it, alone or with the whole line. */
function useButtonFocus(hasButton: boolean, heir: () => HTMLElement | null) {
  const isFocused = useRef(false)
  const latestHeir = useRef(heir)
  latestHeir.current = heir
  // React hears no blur from an element that it removes itself.
  const handOn = () => {
    if (!isFocused.current) return
    isFocused.current = false
    latestHeir.current()?.focus({ preventScroll: true })
  }
  useLayoutEffect(() => { if (!hasButton) handOn() }, [hasButton])
  useEffect(() => handOn, [])
  return { onFocus: () => { isFocused.current = true }, onBlur: () => { isFocused.current = false } }
}
