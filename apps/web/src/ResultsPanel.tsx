import { useId, useState, type ReactNode } from 'react'
import { Icon } from './EditorShell'
import { fieldQuantities, type FieldQuantity, type FieldScale } from './fieldApi'
import { fieldHeights, fieldResults, heightName } from './fieldPicture'
import { LayerRow } from './LayerPanel'
import { isCopper, type LayerState } from './layoutView'
import { availableQuantities, type FieldDisplay, type FieldView } from './useFieldView'
import type { LayoutView } from './useLayoutView'
import './ResultsPanel.css'

type Tab = 'PCB' | '3D'

function Group({ id, label, check, children }: { id: string; label: string; check?: ReactNode; children: ReactNode }) {
  const [open, setOpen] = useState(true)
  return <div data-layer-group={id} className="layer-group">
    <div className="layer-group-header">
      <button className="layer-disclosure" aria-expanded={open} onClick={() => setOpen(!open)}>
        <span className="layer-chevron" data-open={open}><Icon name="Chevron" /></span><span>{label}</span>
      </button>
      {check}
    </div>
    {open && children}
  </div>
}

function ResultRow({ field, quantity, isAvailable, onChoose }: { field: FieldView; quantity: FieldQuantity; isAvailable: boolean; onChoose: () => void }) {
  const reason = useId()
  const { name, unit } = fieldResults[quantity]
  return <label className="result-row" data-field-layer={quantity}>
    <input type="radio" name="field-result" checked={field.quantity === quantity} disabled={!isAvailable} aria-describedby={isAvailable ? undefined : reason} onChange={onChoose} />
    <span>{name}{!isAvailable && <small id={reason}>Not in this result.</small>}</span>
    <span className="result-unit">{unit}</span>
  </label>
}

const MARKS = [['flow', 'Current flow'], ['places', 'Places'], ['probes', 'Probes']] as const

/** The six results and what is drawn with them. They are no KiCad layers, so presets and focus leave them alone. */
export function ResultRows({ field, tab }: { field: FieldView; tab: Tab }) {
  const { display } = field
  const data = field.shown?.data
  const available = data ? availableQuantities(data) : fieldQuantities
  const isShown = field.shownIn(tab)
  function choose(quantity: FieldQuantity) {
    field.setQuantity(quantity)
    field.setShownIn(tab, true)
  }
  return <Group id="results" label="Results" check={<label className="layer-group-check">
    <input type="checkbox" aria-label="Show Results layers" checked={isShown} onChange={event => field.setShownIn(tab, event.target.checked)} />
  </label>}>
    <div role="radiogroup" aria-label="Result">
      {fieldQuantities.map(quantity => <ResultRow key={quantity} field={field} quantity={quantity} isAvailable={available.includes(quantity)} onChoose={() => choose(quantity)} />)}
    </div>
    {MARKS.map(([key, label]) => <label key={key} className="result-row" data-field-layer={key}>
      <input type="checkbox" aria-label={`Show ${label}`} checked={display[key]} disabled={!isShown} onChange={event => field.setDisplay({ [key]: event.target.checked })} /><span>{label}</span>
    </label>)}
  </Group>
}

const percent = (share: number) => Math.round(share * 100)
const SCALES: readonly FieldScale[] = ['auto', 'linear', 'log']
const SCALE_NAMES: Record<FieldScale, string> = { auto: 'Auto', linear: 'Linear', log: 'Log' }
const FIELD_PICTURES: readonly FieldQuantity[] = ['magnetic-field', 'electric-stress']

/** How strong KiCad's own picture stays under a result, the scale, and the height of a field picture. */
export function ResultSettings({ field, tab, hasKicad }: { field: FieldView; tab: Tab; hasKicad: boolean }) {
  const { display, quantity, sliceMm, scale } = field
  const data = field.shown?.data
  const key: keyof FieldDisplay = tab === 'PCB' ? 'kicadOpacity' : 'modelOpacity'
  const isFlipped = tab === 'PCB' && sliceMm < 0
  const heights = data ? fieldHeights(data, quantity).filter(height => tab === '3D' || (isFlipped ? height < 0 : height >= 0)) : []
  const slice = heights.reduce((best, height, index) => Math.abs(height - sliceMm) < Math.abs(heights[best] - sliceMm) ? index : best, 0)
  return <div className="result-settings">
    {hasKicad && <label><span>{tab === 'PCB' ? 'KiCad layers' : 'KiCad model'}</span>
      <input id="field-opacity" type="range" min={0} max={100} step={5} value={percent(display[key])} aria-valuetext={`${percent(display[key])} %`} onChange={event => field.setDisplay({ [key]: Number(event.target.value) / 100 })} />
      <output className="num">{percent(display[key])}&nbsp;%</output></label>}
    {FIELD_PICTURES.includes(quantity) && heights.length > 1 && <label><span>Slice height</span>
      <input id="field-slice" type="range" min={0} max={heights.length - 1} step={1} value={slice} aria-valuetext={heightName(heights[slice])} onChange={event => field.setSliceMm(heights[Number(event.target.value)])} />
      <output className="num">{heightName(heights[slice])}</output></label>}
    {quantity !== 'impedance' && <div className="result-scale"><span id="field-scale-name">Scale</span>
      <div id="field-scale" className="segmented" role="group" aria-labelledby="field-scale-name">{SCALES.map(item =>
        <button key={item} type="button" aria-pressed={scale === item} onClick={() => field.setScale(item)}>{SCALE_NAMES[item]}</button>)}</div>
    </div>}
  </div>
}

const MODEL_PARTS = [['board', 'Board'], ['components', 'Components']] as const

/** The View drawer while there are results but no KiCad layers to list with them. In 3D View the copper rows share visibility and focus with Layout. */
export function ResultsPanel({ field, tab, view, states, onRetry }: { field: FieldView; tab: Tab; view: LayoutView; states: Record<string, LayerState>; onRetry: (name: string) => void }) {
  const isShown = field.shownIn(tab)
  const copper = { ...view, fillLayers: [] }
  return <div id="layer-panel" className="layer-panel">
    <div id="layer-list">
      <ResultRows field={field} tab={tab} />
      {isShown && tab === '3D' && <>
        <Group id="copper" label="Copper">{view.layers.filter(layer => isCopper(layer.name)).map(layer =>
          <LayerRow key={layer.name} layer={layer} view={copper} state={states[layer.name]} onRetry={onRetry} />)}</Group>
        <Group id="model" label="KiCad model">{MODEL_PARTS.map(([key, label]) => <label key={key} className="result-row" data-model-layer={key}>
          <input type="checkbox" aria-label={`Show ${label}`} checked={field.display[key]} onChange={event => field.setDisplay({ [key]: event.target.checked })} /><span>{label}</span></label>)}</Group>
      </>}
    </div>
    {isShown && <ResultSettings field={field} tab={tab} hasKicad={tab === '3D'} />}
  </div>
}
