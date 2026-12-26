import { FieldConnections } from './FieldConnections'
import { FieldImpedance } from './FieldImpedance'
import { FieldPlaces } from './FieldPlaces'
import { FieldStatus } from './FieldStatus'
import { FieldValidity } from './FieldValidity'
import { endedAtLimit } from './fieldTexts'
import type { FieldView } from './useFieldView'
import './FieldDetails.css'

export interface FieldDetailsProps {
  field: FieldView
  canRun: boolean
  selectedNet: string
  /** Selects the net of a chosen place. */
  onPlaceNet: (net: string) => void
  onOpenLab: () => void
  /** Opens the time limit in Lab. */
  onChangeLimit: () => void
}

export function FieldDetails({ field, canRun, selectedNet, onPlaceNet, onOpenLab, onChangeLimit }: FieldDetailsProps) {
  if (!field.result) return null
  return <section id="field-details" aria-labelledby="field-details-title">
    <div className="details-heading"><h2 id="field-details-title">Fields</h2></div>
    <div className="details-body field-details">
      <div className="field-details-result">
        <span>{field.result.label}</span>
        <button id="field-show-lab" type="button" className="btn" data-variant="link" onClick={onOpenLab}>Show in Lab</button>
      </div>
      <ShownFieldsNote field={field} canRun={canRun} />
      <FieldPlaces field={field} selectedNet={selectedNet} onNet={onPlaceNet} />
      {field.quantity === 'impedance' && field.shown && selectedNet && <FieldImpedance field={field} net={selectedNet} canRun={canRun} />}
      <FieldConnections field={field} canRun={canRun} />
      <FieldValidity field={field} canRun={canRun} changeLabel="Change in Lab" onChangeLimit={onChangeLimit} />
    </div>
  </section>
}

/** The strip shows the picture in place of its status line. So what is wrong with the fields in it, or became of a later calculation, stands here. */
function ShownFieldsNote({ field, canRun }: Pick<FieldDetailsProps, 'field' | 'canRun'>) {
  if (field.state !== 'ready' || field.shown?.isEarlier) return null
  const isLimited = !!endedAtLimit(field.shown?.summary ?? null)
  if (!isLimited && !field.code) return null
  return <div id={isLimited ? 'field-limited' : 'field-last-calculation'}><FieldStatus field={field} canRun={canRun} heir="field-name" /></div>
}
