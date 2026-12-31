import { Icon } from './EditorShell'
import { fieldQuantities } from './fieldApi'
import { fieldResults } from './fieldPicture'
import { showsSimulation, showsVisualization } from './inspectorSections'
import { LayerGroupDisclosure, LayerPanel, LayerRow } from './LayerPanel'
import { isCopper, type LayerState } from './layoutView'
import { availableQuantities, type FieldQuantity, type FieldView } from './useFieldView'
import type { LayoutView } from './useLayoutView'
import { FIELD_MARKS } from './Visualization'
import './CanvasLayers.css'

export interface CanvasLayersProps {
  tab: 'Schematic' | 'PCB' | '3D'
  field?: FieldView
  canRun: boolean
  layout: LayoutView
  layerStates: Record<string, LayerState>
  latest: boolean
  layered: boolean
  fallback: boolean
  hasGlb: boolean
  modelFailed: boolean
  isOlder: boolean
  olderRevisionLabel?: string
  showNets: boolean
  showRefs: boolean
  showSelection: boolean
  onShowNets: (shown: boolean) => void
  onShowRefs: (shown: boolean) => void
  onShowSelection: (shown: boolean) => void
  onRetryLayer: (name: string) => void
  onOpenResults?: () => void
  onOpenLab?: () => void
  onOpenSimulation?: () => void
  onClose: () => void
}

const MODEL_PARTS = [['board', 'Board'], ['components', 'Components']] as const

function SimulationOverlay({ field, tab, canRun, onOpenResults, onOpenLab, onOpenSimulation }: {
  field: FieldView; tab: 'PCB' | '3D'; canRun: boolean
  onOpenResults?: () => void; onOpenLab?: () => void; onOpenSimulation?: () => void
}) {
  const canVisualize = showsVisualization(field, canRun)
  const shown = field.shownIn(tab)
  const data = field.shown?.data
  const available = data ? availableQuantities(data) : fieldQuantities
  const omitted = field.shown?.summary?.limits.availability?.electric_field
  return <section className="canvas-layers-section" aria-label="Simulation overlay">
    {canVisualize ? <>
      <label className="canvas-layers-check"><input id="layers-simulation-shown" type="checkbox" checked={shown} onChange={event => field.setShownIn(tab, event.target.checked)} /> Simulation overlay</label>
      <select id="layers-quantity" className="field-control canvas-layers-select" aria-label="Simulation quantity" value={field.quantity}
        onChange={event => { field.setQuantity(event.target.value as FieldQuantity); field.setShownIn(tab, true) }}>
        {fieldQuantities.map(quantity => {
          const missing = !available.includes(quantity)
          const reason = quantity === 'electric-stress' && omitted?.state === 'omitted' && omitted.reason === 'memory' ? 'Not calculated: not enough memory.' : 'Not in this result.'
          return <option key={quantity} value={quantity} disabled={missing}>{fieldResults[quantity].name}{missing ? ` — ${reason}` : ''}</option>
        })}
      </select>
      {(field.state === 'waiting' || field.state === 'recording' || field.state === 'calculating') && <p className="canvas-layers-note">Calculating copper fields…</p>}
      {shown && <div className="canvas-layers-marks">{FIELD_MARKS.map(([name, label]) => <label key={name} className="canvas-layers-check" data-canvas-layer-mark={name}>
        <input type="checkbox" checked={field.display[name]} onChange={event => field.setDisplay({ [name]: event.target.checked })} /> {label}
      </label>)}</div>}
      {onOpenResults && <button id="view-open-visualization" type="button" className="btn" data-variant="link" onClick={onOpenResults}>Visualization settings in Inspect</button>}
    </> : <>
      <h3>Simulation overlay</h3>
      <p className="canvas-layers-note">{!field.result && field.runs.length === 0 ? 'No simulation results for this revision.' : 'This run has no copper results.'}</p>
      {showsSimulation(field)
        ? onOpenSimulation && <button id="layers-open-simulation" type="button" className="btn" data-variant="link" onClick={onOpenSimulation}>Open Simulation in Inspect</button>
        : onOpenLab && <button id="layers-open-lab" type="button" className="btn" data-variant="link" onClick={onOpenLab}>Open Lab</button>}
    </>}
  </section>
}

export function CanvasLayers(props: CanvasLayersProps) {
  const { tab, field, canRun, layout, layerStates, latest, layered, fallback, hasGlb, modelFailed, isOlder, olderRevisionLabel,
    showNets, showRefs, showSelection, onShowNets, onShowRefs, onShowSelection, onRetryLayer, onClose } = props
  const canVisualize = !!field && showsVisualization(field, canRun)
  const copper = layout.layers.filter(layer => isCopper(layer.name))
  const shown = !!field && field.shownIn('3D')
  return <section id="canvas-layers" className="canvas-layers" aria-label="Layers">
    <div className="pane-header"><h2>Layers</h2><button type="button" className="icon-btn" aria-label="Close Layers" onClick={onClose}><Icon name="Close" /></button></div>
    <div className="canvas-layers-body">
      {field && tab !== 'Schematic' && <SimulationOverlay field={field} tab={tab} canRun={canRun} onOpenResults={props.onOpenResults} onOpenLab={props.onOpenLab} onOpenSimulation={props.onOpenSimulation} />}
      {tab === '3D' && <section className="canvas-layers-section" aria-label="3D layers">
        <LayerGroupDisclosure id="model" label="KiCad model">
          {!hasGlb || modelFailed ? <p className="canvas-layers-note">The 3D model could not be loaded.</p> : <>
            {MODEL_PARTS.map(([key, label]) => <label key={key} className="model-row" data-model-layer={key}>
              <input type="checkbox" aria-label={`Show ${label}`} checked={field?.display[key] ?? false} disabled={isOlder || !field} onChange={event => field?.setDisplay({ [key]: event.target.checked })} /><span>{label}</span>
            </label>)}
            {isOlder && <p className="canvas-layers-note">Hidden because this result is from {olderRevisionLabel ?? 'an earlier revision'}.</p>}
          </>}
        </LayerGroupDisclosure>
        {field && canVisualize && copper.length > 0 && <LayerGroupDisclosure id="copper" label="Copper">
          {shown ? <><p className="canvas-layers-note">Changes copper in results here and on Layout.</p>{copper.map(layer =>
            <LayerRow key={layer.name} layer={layer} view={{ ...layout, fillLayers: [] }} state={layerStates[layer.name]} onRetry={onRetryLayer} />)}</> :
            <p className="canvas-layers-note">Turn on the simulation overlay to show copper layers.</p>}
        </LayerGroupDisclosure>}
      </section>}
      {tab === 'PCB' && layered && <section className="canvas-layers-section" aria-label="Layout layers">
        <LayerPanel key={layout.layers.map(layer => layer.name).join('|')} view={layout} states={layerStates} latest={latest} onRetry={onRetryLayer} />
      </section>}
      {(fallback || (tab === 'PCB' && layered)) && <section className="canvas-layers-section" aria-label="Display options">
        {fallback && <><label className="canvas-layers-check"><input type="checkbox" checked={showNets} onChange={event => onShowNets(event.target.checked)} /> Net lines</label>
          <label className="canvas-layers-check"><input type="checkbox" checked={showRefs} onChange={event => onShowRefs(event.target.checked)} /> Ref labels</label></>}
        <label className="canvas-layers-check"><input type="checkbox" checked={showSelection} onChange={event => onShowSelection(event.target.checked)} /> Selection highlight</label>
      </section>}
    </div>
  </section>
}
