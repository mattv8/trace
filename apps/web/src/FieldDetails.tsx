import { FieldConnections } from './FieldConnections'
import { FieldImpedance } from './FieldImpedance'
import { FieldPlaces } from './FieldPlaces'
import { FieldValidityBody, validityValue } from './FieldValidity'
import { CountMark, InspectorSection } from './InspectorSection'
import { showsSimulation, showsVisualization, type InspectorFolds, type ResultTab } from './inspectorSections'
import { SimulationRuns, SimulationValue } from './SimulationRuns'
import type { FieldView } from './useFieldView'
import { Visualization, visualizationValue } from './Visualization'
import './FieldDetails.css'

export interface FieldDetailsProps {
  field: FieldView
  /** Layout or 3D View, whose inspector shows these sections. */
  tab: ResultTab
  /** The revision on view. Runs of another revision are listed apart. */
  revision: string
  canRun: boolean
  /** Whether the board has KiCad pictures to show with the fields. */
  hasKicad: boolean
  selectedNet: string
  folds: InspectorFolds
  /** Selects the net of a chosen place. */
  onPlaceNet: (net: string) => void
  onOpenLab: () => void
  /** Opens the time limit in Lab. */
  onChangeLimit: () => void
}

/** The sections of the field results, in the order of the inspector. Each stands only where its rule says. */
export function FieldDetails({ field, tab, revision, canRun, hasKicad, selectedNet, folds, onPlaceNet, onOpenLab, onChangeLimit }: FieldDetailsProps) {
  const isShown = field.shownIn(tab)
  const hasPicture = showsVisualization(field, canRun)
  const places = field.shown?.data?.header.places ?? field.shown?.summary?.places
  const connections = field.shown?.data?.header.connections ?? field.shown?.summary?.connections
  const summary = field.shown?.summary
  // Expired pictures keep their places: the summary is all that is left, and it still names them.
  const keepsPlaces = hasPicture || (field.state === 'evicted' && !!summary)
  const showsImpedance = isShown && field.quantity === 'impedance' && !!field.shown && !!selectedNet
  return <>
    {showsSimulation(field) && <InspectorSection id="inspector-simulation" name="simulation" folds={folds} title="Simulation" value={<SimulationValue field={field} />}>
      <SimulationRuns field={field} revision={revision} tab={tab} canRun={canRun} onOpenLab={onOpenLab} />
    </InspectorSection>}
    {hasPicture && <InspectorSection id="inspector-visualization" name="visualization" folds={folds} title="Visualization" value={visualizationValue(field, tab)}>
      <Visualization field={field} tab={tab} hasKicad={hasKicad} />
    </InspectorSection>}
    {keepsPlaces && isShown && <InspectorSection id="inspector-places" name="places" folds={folds} title="Places" mark={places && <CountMark count={places.length} />}>
      {places ? <FieldPlaces field={field} selectedNet={selectedNet} onNet={onPlaceNet} withHeading={false} /> : <p className="muted">They appear when the fields are calculated.</p>}
    </InspectorSection>}
    {showsImpedance && <InspectorSection id="inspector-impedance" name="impedance" folds={folds} title={<>Impedance of <span className="mono">{selectedNet}</span></>}>
      {folds.isOpen('impedance') && <FieldImpedance field={field} net={selectedNet} canRun={canRun} />}
    </InspectorSection>}
    {isShown && !!connections?.length && <InspectorSection id="inspector-connections" name="connections" folds={folds} title="Connections" mark={<CountMark count={connections.length} />}>
      <FieldConnections field={field} canRun={canRun} />
    </InspectorSection>}
    {isShown && summary && <InspectorSection id="field-validity" name="validity" folds={folds} title="Validity and stack" value={validityValue(summary)}>
      <FieldValidityBody field={field} canRun={canRun} changeLabel="Change in Lab" onChangeLimit={onChangeLimit} />
    </InspectorSection>}
  </>
}
