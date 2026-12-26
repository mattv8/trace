import { useState, type CSSProperties, type InputHTMLAttributes } from 'react'
import { Icon } from './EditorShell'
import { presetLayers, type LayerGroup, type LayerState, type LayoutLayer, type LayoutPreset } from './layoutView'
import type { LayoutView } from './useLayoutView'
import { ResultRows, ResultSettings } from './ResultsPanel'
import type { FieldView } from './useFieldView'
import './LayerPanel.css'

interface LayerPanelProps {
  view: LayoutView
  states: Record<string, LayerState>
  latest: boolean
  onRetry: (name: string) => void
  /** Results of the simulation that can be laid over the board. */
  results?: FieldView
  /** The results belong to another revision, so none of these layers lies under them. */
  isOlder?: boolean
}

function MixedCheckbox({ mixed, ...props }: InputHTMLAttributes<HTMLInputElement> & { mixed: boolean }) {
  return <input {...props} type="checkbox" ref={node => { if (node) node.indeterminate = mixed }} />
}

function EyeIcon() {
  return <svg viewBox="0 0 20 20" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
    <path d="M2 10s3-5 8-5 8 5 8 5-3 5-8 5-8-5-8-5Z" /><circle cx="10" cy="10" r="2.5" />
    <path className="layer-eye-slash" d="M3 3l14 14" />
  </svg>
}

function IconCheckbox({ label, checked, onChange, kind }: { label: string; checked: boolean; onChange: (checked: boolean) => void; kind: 'eye' | 'fill' }) {
  return <label className={`layer-icon-check layer-icon-${kind}`} title={label}>
    <input type="checkbox" aria-label={label} checked={checked} onChange={event => onChange(event.target.checked)} />
    {kind === 'eye' ? <EyeIcon /> : <svg viewBox="0 0 20 20" fill="none" stroke="currentColor" strokeWidth="1.5" aria-hidden="true"><path d="M3 3h14v14H3z M4 14 14 4 M8 17l9-9" /><path className="layer-fill-slash" d="M3 3l14 14" /></svg>}
  </label>
}

export function LayerRow({ layer, view, state, onRetry }: { layer: LayoutLayer; view: LayoutView; state?: LayerState; onRetry: (name: string) => void }) {
  const empty = state?.status === 'empty'
  const failed = state?.status === 'failed'
  const statusId = `layer-status-${layer.name}`
  const style = state?.colour ? { '--layer-color': state.colour } as CSSProperties : undefined
  return <div className="layer-row" data-layer={layer.name} data-focused={view.focus === layer.name || undefined}>
    <span className="layer-swatch" data-known={!!state?.colour} style={style} aria-hidden="true" />
    <button className="layer-name mono" aria-label={`Focus ${layer.name}`} aria-pressed={view.focus === layer.name}
      aria-disabled={empty || undefined} aria-describedby={empty ? statusId : undefined} data-hidden={!view.isVisible(layer.name) || undefined}
      onClick={() => { if (!empty) view.toggleFocus(layer.name) }}>{layer.name}</button>
    {view.fillLayers.includes(layer.name) && <IconCheckbox kind="fill" label={`Show ${layer.name} plane fill`} checked={view.fillShown(layer.name)} onChange={shown => view.setFills([layer.name], shown)} />}
    <span className="layer-loading">{state?.status === 'loading' && <span className="spinner" role="img" aria-label={`Loading ${layer.name}`} />}</span>
    {empty ? <span className="layer-status" id={statusId}>Empty</span> : failed ? <>
      <span className="layer-status">Failed</span>
      <button className="icon-btn layer-retry" aria-label={`Retry ${layer.name}`} title={`Retry ${layer.name}`} onClick={() => onRetry(layer.name)}>
        <svg viewBox="0 0 20 20" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><path d="M16 7a6 6 0 1 0 1 4 M16 3v4h-4" /></svg>
      </button>
    </> : <IconCheckbox kind="eye" label={`Show ${layer.name}`} checked={view.isVisible(layer.name)} onChange={shown => view.setVisible([layer.name], shown)} />}
  </div>
}

function Group({ group, view, states, onRetry }: { group: LayerGroup; view: LayoutView; states: Record<string, LayerState>; onRetry: (name: string) => void }) {
  const [open, setOpen] = useState(() => group.id !== 'inner' || group.layers.length <= 4)
  const names = group.layers.map(layer => layer.name)
  const visible = names.filter(view.isVisible).length
  return <div data-layer-group={group.id} className="layer-group">
    <div className="layer-group-header">
      <button className="layer-disclosure" aria-expanded={open} onClick={() => setOpen(!open)}>
        <span className="layer-chevron" data-open={open}><Icon name="Chevron" /></span>
        <span>{group.label}</span>{group.id === 'inner' && <span className="layer-count">{group.layers.length}</span>}
      </button>
      <label className="layer-group-check"><MixedCheckbox aria-label={`Show ${group.label} layers`} checked={visible === names.length}
        mixed={visible > 0 && visible < names.length} onChange={event => view.setVisible(names, event.target.checked)} /></label>
    </div>
    {open && group.layers.map(layer => <LayerRow key={layer.name} layer={layer} view={view} state={states[layer.name]} onRetry={onRetry} />)}
  </div>
}

const presets: { id: LayoutPreset; label: string }[] = [
  { id: 'all', label: 'All' }, { id: 'copper', label: 'Copper' }, { id: 'top', label: 'Top' }, { id: 'bottom', label: 'Bottom' },
]

export function LayerPanel({ view, states, latest, onRetry, results, isOlder = false }: LayerPanelProps) {
  const shownFills = view.fillLayers.filter(view.fillShown).length
  return <div id="layer-panel" className="layer-panel">
    <div id="layer-presets" className="segmented layer-presets" role="group" aria-label="Layer presets">
      {presets.filter(preset => presetLayers(preset.id, view.layers).length > 0).map(preset =>
        <button key={preset.id} aria-pressed={view.preset === preset.id} onClick={() => view.applyPreset(preset.id)}>{preset.label}</button>)}
    </div>
    <div className="layer-panel-heading"><h3>Layers</h3><button className="btn" data-variant="link" onClick={view.reset}>Reset view</button></div>
    {view.legacy && <p className="layer-legacy">{latest ? 'This render has fewer layers. Update renders to see them all.' : 'Renders for this revision have fewer layers.'}</p>}
    <div id="layer-list">{results && <ResultRows field={results} tab="PCB" />}{view.groups.map(group => <Group key={group.id} group={group} view={view} states={states} onRetry={onRetry} />)}</div>
    {results?.shownIn('PCB') && <ResultSettings field={results} tab="PCB" hasKicad={!isOlder} />}
    <div id="display-options" className="layer-display-options">
      <label><input type="checkbox" checked={view.labels} onChange={event => view.setLabels(event.target.checked)} /> Reference labels</label>
      {view.fillLayers.length > 0 && <label><MixedCheckbox checked={shownFills === view.fillLayers.length}
        mixed={shownFills > 0 && shownFills < view.fillLayers.length} onChange={event => view.setFills(view.fillLayers, event.target.checked)} /> Plane fills</label>}
    </div>
  </div>
}
