import type { FieldView } from './useFieldView'
import { statusLine } from './fieldTexts'
import './FieldStatus.css'

export interface FieldStatusProps {
  field: FieldView
  canRun: boolean
}

export function FieldStatus({ field, canRun }: FieldStatusProps) {
  const { text, action, isBusy } = statusLine(field, canRun)
  const hasProgress = field.state === 'calculating' && field.progress > 0
  return <p className="field-status">
    {isBusy && !hasProgress && <span className="spinner" aria-hidden="true" />}
    <span>{text}</span>
    {hasProgress && <progress aria-label="Progress of the field calculation" max={1} value={field.progress} />}
    {action && <button type="button" className="btn" data-variant="link" data-field-action={action.does}
      onClick={() => action.does === 'load' ? field.retryData() : field.calculate()}>{action.label}</button>}
  </p>
}
