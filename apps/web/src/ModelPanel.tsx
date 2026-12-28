import { useState, type ReactNode } from 'react'
import { Icon } from './EditorShell'
import { LayerRow } from './LayerPanel'
import { isCopper, type LayerState } from './layoutView'
import type { FieldView } from './useFieldView'
import type { LayoutView } from './useLayoutView'
import './ModelPanel.css'

type Tab = 'PCB' | '3D'

function Group({ id, label, children }: { id: string; label: string; children: ReactNode }) {
  const [open, setOpen] = useState(true)
  return <div data-layer-group={id} className="layer-group">
    <div className="layer-group-header">
      <button className="layer-disclosure" aria-expanded={open} onClick={() => setOpen(!open)}>
        <span className="layer-chevron" data-open={open}><Icon name="Chevron" /></span><span>{label}</span>
      </button>
    </div>
    {open && children}
  </div>
}

const MODEL_PARTS = [['board', 'Board'], ['components', 'Components']] as const

/** The drawer of 3D View while results are on. Its copper rows share visibility and focus with Layout. */
export function ModelPanel({ field, tab, view, states, onRetry }: { field: FieldView; tab: Tab; view: LayoutView; states: Record<string, LayerState>; onRetry: (name: string) => void }) {
  if (tab !== '3D' || !field.shownIn(tab)) return null
  const copper = { ...view, fillLayers: [] }
  return <div id="layer-panel" className="layer-panel">
    <div id="layer-list">
      <Group id="copper" label="Copper">{view.layers.filter(layer => isCopper(layer.name)).map(layer =>
        <LayerRow key={layer.name} layer={layer} view={copper} state={states[layer.name]} onRetry={onRetry} />)}</Group>
      <Group id="model" label="KiCad model">{MODEL_PARTS.map(([key, label]) => <label key={key} className="model-row" data-model-layer={key}>
        <input type="checkbox" aria-label={`Show ${label}`} checked={field.display[key]} onChange={event => field.setDisplay({ [key]: event.target.checked })} /><span>{label}</span></label>)}</Group>
    </div>
  </div>
}
