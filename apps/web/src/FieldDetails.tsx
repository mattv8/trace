import { FieldConnections } from './FieldConnections'
import { FieldImpedance } from './FieldImpedance'
import { FieldPlaces } from './FieldPlaces'
import { FieldValidity } from './FieldValidity'
import type { FieldView } from './useFieldView'
import './FieldDetails.css'

export interface FieldDetailsProps {
  field: FieldView
  tab: 'PCB' | '3D'
  canRun: boolean
  selectedNet: string
  /** Selects the net of a chosen place. */
  onPlaceNet: (net: string) => void
  onOpenLab: () => void
}

export function FieldDetails({ field, canRun, selectedNet, onPlaceNet, onOpenLab }: FieldDetailsProps) {
  if (!field.result) return null
  return <section id="field-details" aria-labelledby="field-details-title">
    <div className="details-heading"><h2 id="field-details-title">Fields</h2></div>
    <div className="details-body field-details">
      <div className="field-details-result">
        <span>{field.result.label}</span>
        <button id="field-show-lab" type="button" className="btn" data-variant="link" onClick={onOpenLab}>Show in Lab</button>
      </div>
      <FieldPlaces field={field} selectedNet={selectedNet} onNet={onPlaceNet} />
      {field.quantity === 'impedance' && field.state === 'ready' && selectedNet && <FieldImpedance field={field} net={selectedNet} canRun={canRun} />}
      <FieldConnections field={field} canRun={canRun} />
      <FieldValidity field={field} canRun={canRun} />
    </div>
  </section>
}
